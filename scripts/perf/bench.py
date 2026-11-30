"""Time the console's API endpoints against a seeded performance database.

    AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_perf \
    AGENTREL_BOOTSTRAP_ADMIN_KEY=<the key seed() created> \
        uv run python scripts/perf/bench.py [--repeat 10] [--slow-ms 200]

Runs the API in process (no network), so the numbers are server time: SQL plus serialization.
For each endpoint it prints p50 and p95 latency, the SQL queries one request issues, and the
response size. It then walks the runs list deep with cursors and with OFFSET to compare them.
"""

import argparse
import os
import statistics
import sys
import time

from sqlalchemy import event
from sqlalchemy.engine import Engine

ENDPOINTS = [
    "/overview",
    "/agents",
    "/evaluation-runs?limit=50",
    "/evaluation-runs?limit=50&kind=chaos",
    "/evaluation-runs?limit=50&kind=security",
    "/evaluation-runs?limit=50&status=failed",
    "/evaluation-runs?limit=200&kind=security",
    "/mutation-runs?limit=50",
    "/security/findings?limit=500",
    "/security/findings?limit=50&retest=fixed",
    "/security/findings?limit=50&retest=not_retested",
    "/traces?limit=100",
    "/traces?limit=100&status=error",
    "/audit-events?limit=100",
    "/audit-events?limit=100&resource_type=release",
    "/guardrails/decisions?limit=200",
    "/approvals?limit=50&state=REQUESTED",
    "/annotation-tasks?limit=50&mine=true",
    "/annotation-tasks?limit=50&status=open",
    "/releases",
    "/test-suites",
    "/policies",
    "/workspace",
]


class Counter:
    def __init__(self) -> None:
        self.n = 0
        event.listen(Engine, "before_cursor_execute", self._on)

    def _on(self, *_a: object, **_k: object) -> None:
        self.n += 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=10)
    parser.add_argument("--slow-ms", type=float, default=200.0, help="flag endpoints slower than this (p95)")
    args = parser.parse_args()
    db = os.environ.get("AGENTREL_DATABASE_URL", "")
    if not db.rsplit("/", 1)[-1].endswith("_perf"):
        print("set AGENTREL_DATABASE_URL to the seeded *_perf database")
        return 2

    from agentrel_api.main import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {os.environ['AGENTREL_BOOTSTRAP_ADMIN_KEY']}"}
    counter = Counter()

    def get(path: str) -> tuple[float, int, int, dict]:
        counter.n = 0
        t = time.perf_counter()
        r = client.get("/api/v1" + path, headers=headers)
        ms = (time.perf_counter() - t) * 1000
        if r.status_code != 200:
            raise SystemExit(f"{path}: HTTP {r.status_code} {r.text[:200]}")
        return ms, counter.n, len(r.content), r.json()

    print(f"{'endpoint':48s} {'p50':>8s} {'p95':>8s} {'queries':>8s} {'items':>6s} {'size':>8s}")
    slow = []
    for path in ENDPOINTS:
        get(path)  # warm caches
        runs = [get(path) for _ in range(args.repeat)]
        times = sorted(r[0] for r in runs)
        p50 = statistics.median(times)
        p95 = times[min(len(times) - 1, int(len(times) * 0.95))]
        body = runs[-1][3]
        items = (
            len(body["items"])
            if isinstance(body, dict) and "items" in body
            else (len(body) if isinstance(body, list) else "-")
        )
        flag = "  SLOW" if p95 > args.slow_ms else ""
        if flag:
            slow.append(path)
        size = runs[-1][2] / 1024
        print(f"{path:48s} {p50:7.1f}ms {p95:7.1f}ms {runs[-1][1]:8d} {items!s:>6s} {size:6.1f}kB{flag}")

    print("\ndeep pages of /evaluation-runs (limit 50)")
    cursor, page, cursor_ms = None, 0, []
    while page < 200:
        ms, _, _, body = get("/evaluation-runs?limit=50" + (f"&cursor={cursor}" if cursor else ""))
        cursor_ms.append(ms)
        cursor, page = body.get("next_cursor"), page + 1
        if not cursor:
            break
    print(
        f"  cursor: {page} pages, first {cursor_ms[0]:.1f}ms, last {cursor_ms[-1]:.1f}ms, "
        f"median {statistics.median(cursor_ms):.1f}ms"
    )
    for off in (0, 5_000, 19_000):
        ms = statistics.median(get(f"/evaluation-runs?limit=50&offset={off}")[0] for _ in range(3))
        print(f"  offset={off:<6d} {ms:7.1f}ms")

    if slow:
        print(f"\n{len(slow)} endpoint(s) over {args.slow_ms:.0f}ms p95: " + ", ".join(slow))
    return 0


if __name__ == "__main__":
    sys.exit(main())
