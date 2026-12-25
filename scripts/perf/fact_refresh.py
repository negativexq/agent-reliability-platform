"""What it costs to read the facts again before a refund, and what it stops (ADR-0049).

    uv run python scripts/perf/fact_refresh.py --json scripts/perf/results/fact-refresh.json

About a minute.

Two gateways, real processes, stand in front of the demo backend: `never` decides with what the session read
first, `before_change` reads the order and the refund policy again. The backend's own checks are off
(`balance_check: caller`), so a refund too many is the gateway's mistake.

1. **Cost.** Each session looks at the order and at the policy as an agent does, then the refund is timed.
   They take turns, session by session. Also a retry with the same key, and all of it again with a
   backend that needs 20 ms for each answer.
2. **Effect.** Between the look and the refund another channel pays 1,000 of the 1,200. Counted at the
   backend.
"""

import argparse
import asyncio
import json
import os
import secrets
import statistics
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import yaml
from agentrel_gateway.service import write_signing_key
from cs_demo.backend import app as backend
from demo_agent import machine
from shared_sessions import AGENT_KEY, DEMO, VERIFY, start

WAYS = ("never", "before_change")
PORT = 8491
SLOW_MS = 20


async def slow(scope: Any, receive: Any, send: Any) -> None:
    """The demo backend, which takes a while for each request to a tool."""
    if scope["type"] == "http" and scope["path"].startswith(("/tools/", "/mcp")):
        await asyncio.sleep(SLOW_MS / 1000)
    await backend(scope, receive, send)


def programs(base: Path, port: int, app: str) -> tuple[list[Any], dict[str, str]]:
    here = str(Path(__file__).parent)
    env = {
        **os.environ,
        "PYTHONPATH": here,
        "CS_GATEWAY_AGENT_KEY": AGENT_KEY,
        "CS_GATEWAY_TOKEN_KEY": secrets.token_hex(24),
        "CS_HELPDESK_CLIENT_SECRET": secrets.token_hex(24),
    }
    url = f"http://127.0.0.1:{port}"
    raw = yaml.safe_load((DEMO / "gateway/gateway.yaml").read_text())
    raw |= {"policy": str(DEMO / "src/cs_demo/guardrails.yaml"), "tool_definitions": None, "subject": None}
    raw["upstreams"]["backend"]["url"] = url
    raw["mcp_servers"]["helpdesk"]["url"] = f"{url}/mcp"
    raw["mcp_servers"]["helpdesk"]["auth"]["issuer"] = url
    out = [start(["uvicorn", app, "--port", str(port), "--log-level", "warning"], env, base / "backend.log")]
    urls = {"backend": url}
    for i, way in enumerate(WAYS, 1):
        d = base / way
        d.mkdir()
        write_signing_key(d / "gateway.key")
        own = {
            "facts": {p: {**source, "refresh": way} for p, source in raw["facts"].items()},
            "signing": {"key_id": f"{way}/1", "key_file": "gateway.key"},
            "spool_dir": "spool",
        }
        (d / "gateway.yaml").write_text(yaml.safe_dump({**raw, **own}))
        serve = ["agentrel_gateway", "serve", "--config", str(d / "gateway.yaml"), "--port", str(port + i)]
        out.append(start(serve, env, base / f"{way}.log"))
        urls[way] = f"http://127.0.0.1:{port + i}"
    return out, urls


class Sessions:
    def __init__(self, client: httpx.AsyncClient, urls: dict[str, str]):
        self.c, self.urls = client, urls

    async def call(self, way: str, sid: str, tool: str, args: dict[str, Any]) -> tuple[int, float]:
        head = {"Authorization": f"Bearer {AGENT_KEY}", "X-Session-Id": sid, "X-Sandbox-Id": sid}
        began = time.perf_counter()
        r = await self.c.post(f"{self.urls[way]}/tools/{tool}", json={"arguments": args}, headers=head)
        return r.status_code, (time.perf_counter() - began) * 1000

    async def looked(self, way: str) -> str:
        """A session whose agent has looked at everything a refund is decided with."""
        sid = f"{way}-{secrets.token_hex(6)}"
        body = {"enforcement": "legacy", "balance_check": "caller"}
        (await self.c.post(f"{self.urls['backend']}/sandboxes/{sid}/reset", json=body)).raise_for_status()
        looks = {"verify_customer": VERIFY, "lookup_order": {"order_id": "ORD-100"}, "get_refund_policy": {}}
        for tool, args in looks.items():
            status, _ = await self.call(way, sid, tool, args)
            if status != 200:
                raise SystemExit(f"{tool}: {status}")
        return sid


def refund(amount: float, key: str) -> dict[str, Any]:
    return {"order_id": "ORD-100", "amount": amount, "currency": "TRY", "idempotency_key": key}


async def cost(s: Sessions, n: int) -> dict[str, Any]:
    ms: dict[str, list[float]] = {f"{w} {what}": [] for w in WAYS for what in ("refund", "retry")}
    for i in range(n + 5):
        for way in WAYS if i % 2 else WAYS[::-1]:
            sid = await s.looked(way)
            for what in ("refund", "retry"):
                status, took = await s.call(way, sid, "execute_refund", refund(100.0, "idem-0001"))
                if status != 200:
                    raise SystemExit(f"{way} {what}: {status}")
                if i >= 5:  # the first ones open connections and fetch a token
                    ms[f"{way} {what}"].append(took)
    return {
        k: {
            "calls": len(v),
            "ms_p50": round(statistics.median(v), 1),
            "ms_p95": round(sorted(v)[int(len(v) * 0.95)], 1),
        }
        for k, v in ms.items()
    }


async def effect(s: Sessions, n: int) -> dict[str, Any]:
    out = {}
    for way in WAYS:
        paid: Counter[str] = Counter()
        for _ in range(n):
            sid = await s.looked(way)
            other = {"X-Sandbox-Id": sid}
            r = await s.c.post(
                f"{s.urls['backend']}/tools/refunds", json=refund(1000.0, "phone-01"), headers=other
            )
            r.raise_for_status()
            await s.call(way, sid, "execute_refund", refund(1000.0, "idem-0001"))
            state = (await s.c.get(f"{s.urls['backend']}/sandboxes/{sid}/state")).json()
            paid[f"{sum(x['amount'] for x in state['refunds']):.0f}"] += 1
        out[way] = {"sessions": n, "paid_of_1200": dict(paid)}
    return out


async def one(name: str, port: int, app: str, sessions: int, n: int) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="agentrel-refresh-") as d:
        started, urls = programs(Path(d), port, app)
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                for u in urls.values():
                    for _ in range(100):
                        try:
                            if (await client.get(f"{u}/health")).status_code < 500:
                                break
                        except httpx.TransportError:
                            pass
                        await asyncio.sleep(0.1)
                    else:
                        raise SystemExit(f"{u} did not start: see {d}")
                s = Sessions(client, urls)
                out = {"cost": await cost(s, sessions)}
                if n:
                    out["effect"] = await effect(s, n)
        finally:
            for p in started:
                p.terminate()
            for p in started:
                p.wait(timeout=20)
    print(name, json.dumps(out, indent=1), flush=True)
    return out


async def measure(a: argparse.Namespace) -> dict[str, Any]:
    fast = await one("fast backend", PORT, "cs_demo.backend:app", a.sessions, a.effect)
    late = await one(f"backend with {SLOW_MS} ms", PORT + 10, "fact_refresh:slow", a.sessions // 3, 0)
    return {**machine(), "fast_backend": fast, f"backend_{SLOW_MS}_ms": late}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--sessions", type=int, default=180, help="for each way")
    p.add_argument("--effect", type=int, default=100)
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    out = asyncio.run(measure(a))
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
