"""Load the console's API with many concurrent clients and report throughput and tail latency.

Start the API against the seeded performance database first (see scripts/perf/README.md):

    AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_perf \
        uv run uvicorn agentrel_api.main:app --port 8099 --workers 4 --log-level warning

then, in another shell:

    AGENTREL_BOOTSTRAP_ADMIN_KEY=<the perf key> \
        uv run python scripts/perf/load.py --url http://localhost:8099 --users 1,10,50,100 --seconds 20

Each simulated user loops over a weighted mix of the requests the console makes (lists, filters,
the overview) with no think time, so the numbers are the server's ceiling, not a traffic model.
For every concurrency level it prints requests per second, p50/p95/p99 latency, errors, and the
slowest endpoints by p95. Uses only httpx and asyncio, which the API already depends on.
"""

import argparse
import asyncio
import os
import random
import statistics
import sys
import time
from collections import defaultdict

import httpx

# (weight, path): roughly how often a console session hits each endpoint.
MIX: list[tuple[int, str]] = [
    (10, "/overview"),
    (8, "/evaluation-runs?limit=50"),
    (3, "/evaluation-runs?limit=50&kind=chaos"),
    (3, "/evaluation-runs?limit=50&kind=security"),
    (2, "/evaluation-runs?limit=50&status=failed"),
    (6, "/agents"),
    (4, "/security/findings?limit=100"),
    (2, "/security/findings?limit=50&retest=fixed"),
    (1, "/security/findings?limit=50&retest=not_retested"),
    (5, "/traces?limit=100"),
    (2, "/traces?limit=100&status=error"),
    (3, "/audit-events?limit=100"),
    (3, "/guardrails/decisions?limit=200"),
    (3, "/approvals?limit=50&state=REQUESTED"),
    (4, "/annotation-tasks?limit=50&mine=true"),
    (2, "/mutation-runs?limit=50"),
    (2, "/releases"),
    (2, "/test-suites"),
    (2, "/policies"),
    (3, "/workspace"),
]
PATHS = [p for _, p in MIX]
WEIGHTS = [w for w, _ in MIX]


def pct(sorted_ms: list[float], q: float) -> float:
    return sorted_ms[min(len(sorted_ms) - 1, int(len(sorted_ms) * q))] if sorted_ms else 0.0


async def run_level(client: httpx.AsyncClient, users: int, seconds: float) -> dict:
    stop = time.perf_counter() + seconds
    lat: dict[str, list[float]] = defaultdict(list)
    errors: dict[str, int] = defaultdict(int)
    rng = random.Random(users)  # noqa: S311  (picks endpoints, not secrets)

    async def user() -> None:
        while time.perf_counter() < stop:
            path = rng.choices(PATHS, WEIGHTS)[0]
            t = time.perf_counter()
            try:
                r = await client.get("/api/v1" + path)
                ok = r.status_code == 200
                if not ok:
                    errors[f"HTTP {r.status_code}"] += 1
            except httpx.HTTPError as e:
                ok = False
                errors[type(e).__name__] += 1
            if ok:
                lat[path].append((time.perf_counter() - t) * 1000)

    started = time.perf_counter()
    await asyncio.gather(*(user() for _ in range(users)))
    elapsed = time.perf_counter() - started
    every = sorted(ms for v in lat.values() for ms in v)
    return {"elapsed": elapsed, "all": every, "per": lat, "errors": dict(errors)}


async def main_async(args: argparse.Namespace) -> int:
    key = os.environ.get("AGENTREL_BOOTSTRAP_ADMIN_KEY")
    if not key:
        print("set AGENTREL_BOOTSTRAP_ADMIN_KEY to the perf database's admin key")
        return 2
    levels = [int(x) for x in args.users.split(",")]
    limits = httpx.Limits(max_connections=max(levels), max_keepalive_connections=max(levels))
    async with httpx.AsyncClient(
        base_url=args.url, headers={"Authorization": f"Bearer {key}"}, limits=limits, timeout=args.timeout
    ) as client:
        r = await client.get("/api/v1/workspace")
        if r.status_code != 200:
            print(f"server check failed: HTTP {r.status_code} {r.text[:200]}")
            return 2
        await run_level(client, 4, 3)  # warm the server's pools and caches

        print(
            f"{'users':>5s} {'req/s':>8s} {'p50':>8s} {'p95':>8s} {'p99':>8s} "
            f"{'max':>8s} {'ok':>7s} {'errors':>7s}"
        )
        results = []
        for users in levels:
            res = await run_level(client, users, args.seconds)
            ms, n_err = res["all"], sum(res["errors"].values())
            if not ms:
                print(f"{users:5d}  every request failed: {res['errors']}", flush=True)
                continue
            rps = len(ms) / res["elapsed"]
            print(
                f"{users:5d} {rps:8.1f} {statistics.median(ms):7.1f}ms {pct(ms, 0.95):7.1f}ms "
                f"{pct(ms, 0.99):7.1f}ms {ms[-1]:7.1f}ms {len(ms):7d} {n_err:7d}"
                + (f"  {res['errors']}" if n_err else ""),
                flush=True,
            )
            results.append((users, res))

        if not results:
            return 1
        users, res = results[-1]
        print(f"\nslowest endpoints at {users} users (p95)")
        rows = sorted(
            ((pct(sorted(v), 0.95), statistics.median(v), len(v), p) for p, v in res["per"].items()),
            reverse=True,
        )
        for p95, p50, n, path in rows[:8]:
            print(f"  {path:50s} p50 {p50:7.1f}ms  p95 {p95:7.1f}ms  n={n}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--url", default="http://localhost:8099")
    parser.add_argument("--users", default="1,10,50,100", help="comma-separated concurrency levels")
    parser.add_argument("--seconds", type=float, default=20.0, help="duration of each level")
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()
    if "localhost" not in args.url and "127.0.0.1" not in args.url:
        print("refusing to load a non-local server; this script is for the local perf setup")
        return 2
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
