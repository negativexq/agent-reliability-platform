"""How long the hourly sweep takes to delete old results of online checks, and what it does to the
checks that go on meanwhile.

    export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_pipeline_perf
    docker compose exec postgres createdb -U agentrel agentrel_pipeline_perf
    uv run alembic upgrade head
    uv run python scripts/perf/check_retention.py --json scripts/perf/results/check-retention.json

It refuses a database whose name does not end in `_perf`. Drop the database afterwards.
"""

import argparse
import json
import threading
import time
import uuid
from pathlib import Path

from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope
from agentrel_api.models import Agent, AgentVersion, Monitor, Workspace
from agentrel_api.modules.monitoring import retention
from sqlalchemy import text
from sqlalchemy.engine import make_url

INSERT = """
INSERT INTO online_evaluations (id, created_at, workspace_id, monitor_id, monitor_version, trace_id,
  agent_version_id, trace_started_at, status, checks, revision, span_count, trace_complete)
SELECT gen_random_uuid(), at, :ws, :m, 1, md5(:run || i::text), (CAST(:versions AS uuid[]))[1 + i * 10 / :n],
  at, CASE WHEN i % 20 = 0 THEN 'failed' ELSE 'passed' END, CAST(:checks AS jsonb), 1, 5, true
FROM (SELECT i, now() - make_interval(secs => :days * 86400.0 * (:n - i) / :n) AS at
      FROM generate_series(0, :n - 1) i) r
"""


def ms(values: list[float], q: float) -> float | None:
    s = sorted(values)
    return round(s[min(len(s) - 1, int(len(s) * q))] * 1000, 1) if s else None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rows", type=int, default=1_000_000)
    ap.add_argument("--days", type=int, default=365, help="how far back the results go")
    ap.add_argument("--keep", type=int, default=90)
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    if not (make_url(get_settings().database_url).database or "").endswith("_perf"):
        raise SystemExit("AGENTREL_DATABASE_URL must name a database that ends in _perf")

    run = uuid.uuid4().hex[:8]
    with session_scope() as db:
        ws = Workspace(slug=f"perf-{run}", name="perf")
        db.add(ws)
        db.flush()
        of = {"workspace_id": ws.id, "risk_level": "high", "agent_type": "conversational"}
        agent = Agent(**of, slug=f"perf-{run}", name="perf")
        db.add(agent)
        db.flush()
        of = {
            "agent_id": agent.id,
            "workspace_id": ws.id,
            "adapter_config": {},
            "artifact_digest": "none",
            "created_by": "perf",
        }
        versions = [AgentVersion(**of, version=f"{i}.0.0") for i in range(10)]
        db.add_all(versions)
        of = {"agent_id": agent.id, "workspace_id": ws.id, "sample_rate": 1, "assertions": []}
        m = Monitor(**of, slug="perf", name="perf")
        db.add(m)
        db.flush()
        ids = {"ws": ws.id, "m": m.id, "versions": [v.id for v in versions]}
    # as large as a result of three checks is
    one = {"evaluator": "tool_not_called", "status": "PASS", "required": True, "severity": "critical"}
    checks = [{**one, "control": f"c{i}", "reason": "the tool was not called " * 4} for i in range(3)]
    args = {**ids, "checks": json.dumps(checks)}
    with session_scope() as db:
        db.execute(text(INSERT), {**args, "run": run, "n": a.rows, "days": a.days})
    with session_scope() as db:
        db.execute(text("ANALYZE online_evaluations"))

    # new results keep coming, 100 a second
    stop, inserts = threading.Event(), {"alone": [], "during": []}
    phase = ["alone"]

    def insert() -> None:
        i = 0
        while not stop.wait(0.01):
            t0 = time.perf_counter()
            with session_scope() as db:
                db.execute(text(INSERT), {**args, "run": f"{run}-{i}-", "n": 1, "days": 0})
            inserts[phase[0]].append(time.perf_counter() - t0)
            i += 1

    t = threading.Thread(target=insert)
    t.start()
    time.sleep(5)
    phase[0] = "during"
    t0 = time.perf_counter()
    deleted = retention.expire(ids["m"], a.keep)
    took = time.perf_counter() - t0
    stop.set()
    t.join()
    t0 = time.perf_counter()
    again = retention.expire(ids["m"], a.keep)
    out = {
        "rows": a.rows,
        "deleted": deleted,
        "seconds": round(took, 1),
        "per_second": round(deleted / took),
        "insert_ms": {k: {"n": len(v), "p50": ms(v, 0.5), "p95": ms(v, 0.95)} for k, v in inserts.items()},
        "next_sweep_ms": round((time.perf_counter() - t0) * 1000, 1),
        "next_sweep_deleted": again,
    }
    print(json.dumps(out, indent=2))
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
