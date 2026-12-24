"""Whether an agent can go around its gateway (ADR-0045), tried and not declared.

A tool is behind the gateway when the agent cannot connect to its upstream, or when the upstream refuses a
call without the gateway's token. The first is only true at the agent's own place, so it is tried there:

    agentrel-gateway probe --gateway http://gateway:8300

runs in the agent's network (its container's namespace, its pod) and holds a token of its own, not the
agent's. It asks the gateway what to try, tries to connect, and says what it reached. The gateway makes sure
that each address does answer, tests the refusals itself, and signs the result into a checkpoint.

Nothing is sent to an address that is tried: a connection is opened and closed.
"""

import asyncio
import contextlib
import ipaddress
import json
import logging
import os
import socket
import sys
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from agentrel_guardrails.receipts import ToolWay
from agentrel_guardrails.tokens import issue

from agentrel_gateway.config import Boundary, RefusalTest, Route
from agentrel_gateway.mcp_client import UpstreamError

if TYPE_CHECKING:
    from agentrel_gateway.service import ToolGateway

log = logging.getLogger("agentrel_gateway")
CONNECT_S = 3.0
OPEN_FOR_S = 300  # a probe answers within this, or asks again
Address = tuple[str, int]


def _connects(address: Address) -> bool:
    try:
        with socket.create_connection(address, timeout=CONNECT_S):
            return True
    except OSError:
        return False


def _resolved(host: str) -> list[str]:
    try:
        return sorted({str(a[4][0]) for a in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})
    except OSError:
        return []


def _split(address: str) -> Address:
    u = urlsplit(address if "://" in address else f"//{address}")
    return u.hostname or "", u.port or {"https": 443, "http": 80}.get(u.scheme, 0)


def _to_try(address: Address) -> list[Address]:
    """The name and what the gateway knows it as: in the agent's network the name may not resolve while its
    address answers. Empty when a failure there would say nothing: the gateway cannot connect either, or
    the address is the gateway's own machine (`localhost` is another machine for the agent)."""
    host, port = address
    ips = _resolved(host)
    if not ips or any(ipaddress.ip_address(ip.partition("%")[0]).is_loopback for ip in ips):
        return []
    return [(h, port) for h in dict.fromkeys([host, *ips])] if _connects(address) else []


class BoundaryCheck:
    """The gateway's side: `targets` for a probe that begins, `conclude` for what it reached."""

    def __init__(self, gw: "ToolGateway", config: Boundary):
        self.gw, self.config = gw, config
        self.begun: dict[str, tuple[float, set[str]]] = {}

    def _addresses(self) -> dict[str, Address]:
        c = self.gw.config
        return {
            **{f"upstream {n}": _split(u.url) for n, u in c.upstreams.items()},
            **{f"server {n}": _split(s.url) for n, s in c.mcp_servers.items()},
            **{a: _split(a) for a in self.config.also},
        }

    async def targets(self) -> dict[str, Any]:
        named = self._addresses()
        found = await asyncio.gather(*(asyncio.to_thread(_to_try, a) for a in named.values()))
        to_try = {name: a for name, a in zip(named, found, strict=True) if a}
        now, check = time.monotonic(), uuid4().hex
        self.begun = {k: v for k, v in self.begun.items() if now - v[0] < OPEN_FOR_S}
        self.begun[check] = (now, set(to_try))
        return {"check": check, "targets": to_try}

    async def conclude(self, check: str, reached: Mapping[str, bool]) -> dict[str, Any] | None:
        """What a probe reached, with the refusals tested now. None: no such check is open."""
        began, tried = self.begun.pop(check, (0.0, set[str]()))
        if not began or time.monotonic() - began > OPEN_FOR_S:
            return None

        def network(name: str) -> str:
            if name not in tried or name not in reached:
                return "unknown"
            return "open" if reached[name] else "closed"

        c = self.gw.config
        where = {t: f"upstream {r.upstream}" for t, r in c.tools.items()}
        where |= {t: f"server {n}" for n, s in c.mcp_servers.items() for t in s.tools}
        tools = {}
        for tool, name in sorted(where.items()):
            test = self.config.refusals.get(tool)
            token = await self._refusal(tool, test) if test is not None else "unknown"
            tools[tool] = {"network": network(name), "token": token}
        return {"tools": tools, "addresses": {a: network(a) for a in self.config.also}}

    async def _refusal(self, tool: str, test: RefusalTest) -> str:
        """Without a token the upstream has to refuse, and with one it must not: one that refuses everybody
        has shown nothing."""
        if (without := await self._refused(tool, test, None)) is not True:
            return "unknown" if without is None else "not_refused"
        assert self.gw.token_key is not None  # the config asks for one
        token = issue(self.gw.token_key, tool=tool, args=test.arguments, session=test.session)
        return "refused" if await self._refused(tool, test, token) is False else "unknown"

    async def _refused(self, tool: str, test: RefusalTest, token: str | None) -> bool | None:
        headers = {k.lower(): v for k, v in test.headers.items()}
        route: Route | None = self.gw.config.tools.get(tool)
        try:
            if route is not None:
                r = await self.gw.upstream(route, test.arguments, headers, token)
                return None if r.status_code >= 500 else r.status_code in (401, 403)
            server, _ = self.gw.mcp_tools[tool]
            meta = {"agentrel/token": token} if token else {}
            return bool((await server.call(tool, test.arguments, meta, headers)).is_error)
        except UpstreamError as exc:
            return True if exc.kind == "protocol" else None
        except (httpx.HTTPError, KeyError) as exc:
            log.warning("not known whether %s refuses a call without a token: %s", tool, type(exc).__name__)
            return None


def closed(result: Mapping[str, Any]) -> bool:
    """No tool can be called around the gateway, and nothing was reached that should not be."""
    return all(ToolWay(**w).closed for w in result["tools"].values()) and (
        "open" not in result["addresses"].values()
    )


def probe(gateway: str, transport: httpx.BaseTransport | None = None) -> int:
    """At the agent's place. Prints the result as JSON. 0: closed, 1: open or not known, 2: no result."""
    if not (token := os.environ.get("AGENTREL_PROBE_TOKEN")):
        print("cannot check: AGENTREL_PROBE_TOKEN is not set", file=sys.stderr)
        return 2
    auth = {"Authorization": f"Bearer {token}"}
    try:
        # no proxy of the environment: what is tried is this network
        with httpx.Client(
            base_url=gateway, headers=auth, timeout=60, trust_env=False, transport=transport
        ) as c:
            begun = c.get("/boundary").raise_for_status().json()
            tries = [(name, (str(h), int(p))) for name, at in begun["targets"].items() for h, p in at]
            with ThreadPoolExecutor(32) as pool:
                did = list(pool.map(_connects, [a for _, a in tries]))
            reached = dict.fromkeys(begun["targets"], False)
            for (name, address), yes in zip(tries, did, strict=True):
                if yes:
                    reached[name] = True
                    print(f"reached {name} at {address[0]}:{address[1]}", file=sys.stderr)
            r = c.post("/boundary", json={"check": begun["check"], "reached": reached})
            result = r.raise_for_status().json()
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        print(f"cannot check with {gateway}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    for tool, way in result["tools"].items():
        if not ToolWay(**way).closed:
            print(f"{tool}: network {way['network']}, without a token {way['token']}", file=sys.stderr)
    return 0 if closed(result) else 1


# ------------------------------------------------------------------ the port of an isolated agent


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()


async def forward(host: str, port: int, to: Address) -> asyncio.Server:
    """Passes each connection on to `to` and nowhere else. A container on an internal network cannot
    publish a port, so this one, which is on both, does it."""

    async def one(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up: asyncio.StreamWriter | None = None
        try:
            answers, asks = await asyncio.wait_for(asyncio.open_connection(*to), 10)
            up = asks
            await asyncio.gather(_pipe(reader, asks), _pipe(answers, writer))
        except (OSError, TimeoutError) as exc:
            log.warning("no connection to %s:%s: %s", *to, type(exc).__name__)
        finally:
            for w in (writer, up):
                if w is not None:
                    w.close()

    return await asyncio.start_server(one, host, port)
