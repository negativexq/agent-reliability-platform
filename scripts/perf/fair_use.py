"""What one busy API key does to the others, without and with the limits per caller (core/fair_use.py).

    export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_pipeline_perf
    export AGENTREL_BOOTSTRAP_ADMIN_KEY=... AGENTREL_BOOTSTRAP_REVIEWER_KEY=...   # local-only test keys
    # create, migrate and seed the database as scripts/perf/README.md says, then
    uv run python scripts/perf/fair_use.py --json scripts/perf/results/fair-use.json

It starts the API itself, one process, once for each setting. A person with one key reads the console's mix of
pages, one after the other. Meanwhile the other key does nothing, or 40 clients read with it without a pause.
Then the busy key sends traces alone, which shows what the limits cost whoever has the API for themselves.
The limit per minute is off throughout: this is about what happens before it is reached.

It refuses a database whose name does not end in `_perf`.
"""

import argparse
import asyncio
import json
import os
import random
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
from load import PATHS, WEIGHTS, pct
from pipeline import free_port, wait_http


def summary(took: list[float], seconds: float) -> dict[str, float]:
    s = sorted(took)
    return {
        "requests_per_s": round(len(s) / seconds, 1),
        "p50": round(pct(s, 0.5)),
        "p95": round(pct(s, 0.95)),
    }


async def ask(client: httpx.AsyncClient, key: str, until: float, took: list[float], body=None) -> None:
    rnd, headers = random.Random(7), {"Authorization": f"Bearer {key}"}  # noqa: S311 - a workload
    while time.perf_counter() < until:
        t0 = time.perf_counter()
        if body:
            r = await client.post("/api/v1/traces/ingest", json=body(), headers=headers)
        else:
            path = rnd.choices(PATHS, WEIGHTS)[0]
            r = await client.get("/api/v1" + path, headers=headers)
        if r.status_code >= 400:
            raise SystemExit(f"HTTP {r.status_code}: {r.text[:200]}")
        took.append((time.perf_counter() - t0) * 1000)


async def measure(url: str, seconds: float, clients: int, version: str) -> dict:
    person, busy = os.environ["AGENTREL_BOOTSTRAP_REVIEWER_KEY"], os.environ["AGENTREL_BOOTSTRAP_ADMIN_KEY"]

    def trace() -> dict:
        t, now = uuid.uuid4().hex, datetime.now(UTC).isoformat()
        ids = [uuid.uuid4().hex[:16] for _ in range(6)]
        span = {"trace_id": t, "name": "step", "kind": "tool", "start_time": now, "end_time": now}
        spans = [{**span, "span_id": s, "parent_span_id": ids[0] if i else None} for i, s in enumerate(ids)]
        return {"agent_version_id": version, "spans": spans}

    out: dict = {}
    limits = httpx.Limits(max_connections=clients + 1)
    async with httpx.AsyncClient(base_url=url, timeout=120, limits=limits) as c:
        await ask(c, person, time.perf_counter() + 2, [])  # warm
        for name, others in (("alone", 0), ("beside_a_busy_key", clients)):
            mine: list[float] = []
            theirs: list[float] = []
            until = time.perf_counter() + seconds
            await asyncio.gather(
                ask(c, person, until, mine), *(ask(c, busy, until, theirs) for _ in range(others))
            )
            out[name] = {"person": summary(mine, seconds)} | (
                {"busy": summary(theirs, seconds)} if others else {}
            )
        sent: list[float] = []
        until = time.perf_counter() + seconds
        await asyncio.gather(*(ask(c, busy, until, sent, trace) for _ in range(clients)))
        out["traces_alone"] = summary(sent, seconds)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=8)
    ap.add_argument("--clients", type=int, default=40)
    ap.add_argument("--at-once", default="0,4,8,16", help="settings to compare; 0 is no limit")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    if not os.environ.get("AGENTREL_DATABASE_URL", "").endswith("_perf"):
        raise SystemExit("AGENTREL_DATABASE_URL must name a database that ends in _perf")
    out = {}
    for n in a.at_once.split(","):
        port = free_port()
        env = {**os.environ, "AGENTREL_API_CONCURRENT_REQUESTS": n, "AGENTREL_API_REQUESTS_PER_MINUTE": "0"}
        cmd = [sys.executable, "-m", "uvicorn", "agentrel_api.main:app", "--port", str(port)]
        api = subprocess.Popen([*cmd, "--log-level", "warning"], env=env)  # noqa: S603 - our own server
        try:
            url = f"http://127.0.0.1:{port}"
            wait_http(url + "/health")
            headers = {"Authorization": f"Bearer {os.environ['AGENTREL_BOOTSTRAP_ADMIN_KEY']}"}
            with httpx.Client(base_url=url + "/api/v1", headers=headers) as c:
                version = c.get("/agents").json()[0]["latest_version_id"]
            out[n] = asyncio.run(measure(url, a.seconds, a.clients, version))
            print(n, json.dumps(out[n]))
        finally:
            api.terminate()
            api.wait(15)
    if a.json:
        what = {"clients": a.clients, "seconds": a.seconds, "milliseconds_by_requests_at_once": out}
        a.json.write_text(json.dumps(what, indent=2) + "\n")


if __name__ == "__main__":
    main()
