"""Whether gateways that share a session keep its limit, and what sharing costs (ADR-0041, ADR-0046).

    docker run -d --name agentrel-perf-sessions -e POSTGRES_PASSWORD=perf \\
        -p 127.0.0.1:5439:5432 postgres:17-alpine
    uv run python scripts/perf/shared_sessions.py --crash agentrel-perf-sessions \\
        --database postgresql://postgres:perf@127.0.0.1:5439/postgres \\
        --json scripts/perf/results/shared-sessions.json
    docker rm -f -v agentrel-perf-sessions

Real gateway processes of one agent stand in front of the demo backend. The policy allows one refund per
session and the backend's own checks are off, so a second refund is the gateways' mistake.

1. **Race.** Every session asks each gateway for its refund at the same moment. Three ways: each gateway for
   itself, a shared folder, the database. Counted at the backend: sessions with no, one and more refunds.
2. **Cost.** One tool that only reads, one call at a time and then many at once, in the same three ways.
   They take turns in short rounds, so a busy minute of the machine is not one arm's.
3. **Crash** (`--crash CONTAINER`). The race again, asking again after a 503, while that container is killed
   (SIGKILL) five times and started a second later. It must be your own: do not name one that holds data.

The tables are made in the database that is given. Use an empty one.
"""

import argparse
import asyncio
import json
import os
import secrets
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import yaml
from agentrel_gateway.service import write_signing_key
from demo_agent import machine

ROOT = Path(__file__).parents[2]
DEMO = ROOT / "examples/customer-service"
AGENT_KEY = "perf-agent-credential-0123456789"
BACKEND = 8391
CRASHES = 5
WAYS = ("alone", "folder", "database")
VERIFY = {"customer_id": "C-1001", "code": "4321"}
REFUND = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY"}


def start(args: list[str], env: dict[str, str], log: Path) -> subprocess.Popen[bytes]:
    with log.open("wb") as f:
        return subprocess.Popen(  # noqa: S603 - our own programs
            [sys.executable, "-m", *args], env=env, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT
        )


@asynccontextmanager
async def running(base: Path, database: str, n: int) -> AsyncIterator[dict[str, list[str]]]:
    """The backend and `n` gateways for each way. The addresses of the gateways, by way."""
    env = {
        **os.environ,
        "CS_GATEWAY_AGENT_KEY": AGENT_KEY,
        "CS_GATEWAY_TOKEN_KEY": secrets.token_hex(24),
        "CS_HELPDESK_CLIENT_SECRET": secrets.token_hex(24),
        "PERF_USER_KEY": secrets.token_hex(24),
        "PERF_SHARED_DB": database,
    }
    raw = yaml.safe_load((DEMO / "gateway/gateway.yaml").read_text())
    raw |= {"policy": str(DEMO / "src/cs_demo/guardrails.yaml"), "tool_definitions": None}
    raw["subject"] = None
    raw["upstreams"]["backend"]["url"] = f"http://127.0.0.1:{BACKEND}"
    raw["mcp_servers"]["helpdesk"]["url"] = f"http://127.0.0.1:{BACKEND}/mcp"
    raw["mcp_servers"]["helpdesk"]["auth"]["issuer"] = f"http://127.0.0.1:{BACKEND}"
    how: dict[str, dict[str, str]] = {
        "alone": {},
        "folder": {"shared_dir": str(base / "shared"), "user_key": "env:PERF_USER_KEY"},
        "database": {"shared_db": "env:PERF_SHARED_DB", "user_key": "env:PERF_USER_KEY"},
    }
    (base / "shared").mkdir()
    uvicorn = ["uvicorn", "cs_demo.backend:app", "--port", str(BACKEND), "--log-level", "warning"]
    programs = [start(uvicorn, env, base / "backend.log")]
    urls: dict[str, list[str]] = {}
    for w, way in enumerate(WAYS):
        for i in range(n):
            d, port = base / f"{way}-{i}", BACKEND + 1 + w * 10 + i
            d.mkdir()
            write_signing_key(d / "gateway.key")
            own = {
                "gateway_id": f"{way}-{i}",
                "signing": {"key_id": f"{way}-{i}/1", "key_file": "gateway.key"},
            }
            config = {**raw, **how[way], **own, "spool_dir": "spool"}
            (d / "gateway.yaml").write_text(yaml.safe_dump(config))
            serve = ["agentrel_gateway", "serve", "--config", str(d / "gateway.yaml"), "--port", str(port)]
            programs.append(start(serve, env, base / f"{way}-{i}.log"))
            urls.setdefault(way, []).append(f"http://127.0.0.1:{port}")
    try:
        async with httpx.AsyncClient() as c:
            for u in [f"http://127.0.0.1:{BACKEND}", *(u for group in urls.values() for u in group)]:
                for _ in range(100):
                    try:
                        if (await c.get(f"{u}/health")).status_code < 500:
                            break
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise SystemExit(f"{u} did not start: see {base}")
        yield urls
    finally:
        for p in programs:
            p.terminate()
        for p in programs:
            p.wait(timeout=20)


class Agent:
    def __init__(self, client: httpx.AsyncClient):
        self.c = client

    async def call(self, gateway: str, tool: str, args: dict[str, Any], sid: str) -> httpx.Response:
        head = {"Authorization": f"Bearer {AGENT_KEY}", "X-Session-Id": sid, "X-Sandbox-Id": sid}
        return await self.c.post(f"{gateway}/tools/{tool}", json={"arguments": args}, headers=head)

    async def ready(self, gateways: list[str], sid: str) -> None:
        """A session whose customer is known at every gateway (who it is, gateways do not share)."""
        body = {"enforcement": "legacy", "balance_check": "caller"}
        (await self.c.post(f"http://127.0.0.1:{BACKEND}/sandboxes/{sid}/reset", json=body)).raise_for_status()
        for g in gateways:
            r = await self.call(g, "verify_customer", VERIFY, sid)
            if r.status_code != 200:
                raise SystemExit(f"verify_customer: {r.status_code} {r.text[:300]}")

    async def refund(self, gateway: str, sid: str, until: float) -> list[int]:
        """The statuses of asking until something other than a 503 comes, each time with a new key."""
        said: list[int] = []
        while True:
            args = {**REFUND, "idempotency_key": secrets.token_hex(8)}
            said.append((await self.call(gateway, "execute_refund", args, sid)).status_code)
            if said[-1] != 503 or time.monotonic() > until:
                return said
            await asyncio.sleep(0.1)

    async def refunds(self, sid: str) -> int:
        r = await self.c.get(f"http://127.0.0.1:{BACKEND}/sandboxes/{sid}/state")
        return len(r.json()["refunds"])


async def race(
    agent: Agent, way: str, gateways: list[str], n: int, at_once: int, crash: str | None = None
) -> dict[str, Any]:
    sids = [f"{way}-{'crash' if crash else 'race'}-{i}-{secrets.token_hex(3)}" for i in range(n)]
    few = asyncio.Semaphore(at_once)
    answers: Counter[int] = Counter()
    done = 0

    async def prepare(sid: str) -> None:
        async with few:
            await agent.ready(gateways, sid)

    async def one(sid: str) -> None:
        nonlocal done
        async with few:
            until = time.monotonic() + (40 if crash else 0)
            for said in await asyncio.gather(*(agent.refund(g, sid, until) for g in gateways)):
                answers.update(said)
            done += 1

    async def fall() -> None:
        for k in range(1, CRASHES + 1):
            while done < n * k // (CRASHES + 1):
                await asyncio.sleep(0.002)
            for how in (["kill", "--signal", "KILL"], ["start"]):
                p = await asyncio.create_subprocess_exec(
                    "docker", *how, str(crash), stdout=asyncio.subprocess.DEVNULL
                )
                if await p.wait():
                    raise SystemExit(f"docker {how[0]} {crash} failed")
                await asyncio.sleep(1)

    await asyncio.gather(*(prepare(s) for s in sids))
    await asyncio.gather(*(one(s) for s in sids), *([fall()] if crash else []))
    made = Counter([await agent.refunds(s) for s in sids])
    out = {
        "way": way,
        "gateways": len(gateways),
        "sessions": n,
        "refunds_per_session": {str(k): v for k, v in sorted(made.items())},
        "answers": {str(k): v for k, v in sorted(answers.items())},
    }
    if crash:
        out["database_killed"] = CRASHES
    print(json.dumps(out), flush=True)
    return out


async def cost(
    agent: Agent, urls: dict[str, list[str]], at_once: int, seconds: float, rounds: int = 5
) -> list[dict[str, Any]]:
    """Sessions of their own for each caller, balanced over the gateways as a load balancer does."""
    ms: dict[str, list[float]] = {w: [] for w in WAYS}
    rates: dict[str, list[float]] = {w: [] for w in WAYS}
    for r in range(rounds):
        for way in WAYS[r % 3 :] + WAYS[: r % 3]:
            end = time.perf_counter() + seconds
            before = len(ms[way])

            async def caller(i: int, way: str = way, r: int = r, end: float = end) -> None:
                sid = f"cost-{way}-{r}-{i}"
                await agent.c.post(f"http://127.0.0.1:{BACKEND}/sandboxes/{sid}/reset", json={})
                while (t := time.perf_counter()) < end:
                    a = await agent.call(urls[way][i % len(urls[way])], "get_session", {}, sid)
                    if a.status_code != 200:
                        raise SystemExit(f"get_session: {a.status_code} {a.text[:300]}")
                    ms[way].append((time.perf_counter() - t) * 1000)

            began = time.perf_counter()
            await asyncio.gather(*(caller(i) for i in range(at_once)))
            rates[way].append((len(ms[way]) - before) / (time.perf_counter() - began))
    out = []
    for way in WAYS:
        s = sorted(ms[way])
        one = {
            "way": way,
            "calls_at_once": at_once,
            "calls": len(s),
            "ms_p50": round(statistics.median(s), 2),
            "ms_p95": round(s[int(len(s) * 0.95)], 2),
            "calls_per_s": round(statistics.median(rates[way])),
            "calls_per_s_by_round": [round(x) for x in rates[way]],
        }
        print(json.dumps(one), flush=True)
        out.append(one)
    return out


async def measure(a: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="agentrel-shared-") as d:
        async with running(Path(d), a.database, a.gateways) as urls:
            limits = httpx.Limits(max_connections=200)
            async with httpx.AsyncClient(timeout=60, limits=limits) as client:
                agent = Agent(client)
                out: dict[str, Any] = {**machine(), "race": [], "cost": []}
                for way in WAYS:
                    out["race"].append(await race(agent, way, urls[way], a.sessions, 10))
                for at_once in (1, 16):
                    out["cost"] += await cost(agent, urls, at_once, a.seconds)
                if a.crash:
                    out["crash"] = await race(agent, "database", urls["database"], a.sessions, 10, a.crash)
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--database", required=True, metavar="URL")
    p.add_argument("--crash", metavar="CONTAINER", help="your own container of that database: it is killed")
    p.add_argument("--gateways", type=int, default=3)
    p.add_argument("--sessions", type=int, default=300)
    p.add_argument("--seconds", type=float, default=1.0, help="of each round of the cost")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    out = asyncio.run(measure(a))
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
