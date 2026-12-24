"""When a monitor compares failure rates, and what that costs: once per period and not once per
check, in a job whose failure loses no check, reading the newest results and not all of them."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from tests.integration.test_online_evaluation import ERROR_REPLY, _ingest, _monitor, online  # noqa: F401

pytestmark = pytest.mark.integration


def _jobs(kind="online_evaluation.compare"):
    from agentrel_api.core.db import get_engine

    with get_engine().connect() as c:
        return c.execute(
            text("SELECT status, run_after, dedupe_key, payload FROM jobs WHERE kind = :k"),
            {"k": kind},
        ).all()


def test_many_checks_of_a_version_queue_one_comparison(api, worker, online, monkeypatch):  # noqa: F811
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "online_eval_compare_s", 3600)
    _monitor(api, assertions=[ERROR_REPLY])
    before = datetime.now(UTC)
    for i in range(6):
        for v in online.values():
            _ingest(api, v, before - timedelta(minutes=5, seconds=i), None)
    worker.drain()

    jobs = _jobs()
    periods = {j.dedupe_key.rsplit(":", 1)[1] for j in jobs}
    assert len(jobs) == 2 * len(periods) and len(periods) <= 2  # two versions; the hour may turn meanwhile
    assert {j.payload["agent_version_id"] for j in jobs} == set(online.values())
    for j in jobs:  # after the period: every check that fell in it is stored by then
        end = (int(j.dedupe_key.rsplit(":", 1)[1]) + 1) * 3600
        assert j.status == "queued" and 0.9 < j.run_after.timestamp() - end < 5


def test_a_comparison_that_fails_loses_no_check(api, worker, online, monkeypatch):  # noqa: F811
    from agentrel_api.modules.monitoring import service

    def broken(*_):
        raise RuntimeError("no space left on device")

    monkeypatch.setattr(service, "detect_regression", broken)
    _monitor(api, assertions=[ERROR_REPLY])
    now = datetime.now(UTC)
    for i in range(5):
        _ingest(api, online["1.0.0"], now - timedelta(minutes=5, seconds=i), None)
    worker.drain()

    items = api.get("/monitors/cs-production/evaluations")["items"]
    assert [e["status"] for e in items] == ["passed"] * 5
    assert {j.status for j in _jobs("online_evaluation.trace")} == {"succeeded"}
    assert _jobs() and all(j.status != "succeeded" for j in _jobs())


def _nodes(plan):
    yield plan
    for p in plan.get("Plans", []):
        yield from _nodes(p)


@pytest.mark.parametrize("version", ["1.0.0", "2.0.0"])
@pytest.mark.parametrize("analyzed", [True, False])
def test_the_newest_results_are_read_without_the_older_ones(api, online, version, analyzed):  # noqa: F811
    """Results are kept for good, so a query that sorts them all gets slower with every check. The
    statistics are current for one version and have never seen the other: what is newest is what
    they know least about. No plan may sort the results or read many more than it returns."""
    from agentrel_api.core.db import get_engine, session_scope
    from agentrel_api.modules.monitoring import service
    from agentrel_api.modules.monitoring.models import Monitor

    _monitor(api, assertions=[ERROR_REPLY])
    fill = text(
        """INSERT INTO online_evaluations (id, workspace_id, monitor_id, monitor_version, trace_id,
             agent_version_id, trace_started_at, status, checks, revision, span_count, trace_complete,
             created_at)
           SELECT gen_random_uuid(), m.workspace_id, m.id, m.version, md5(:v || g), CAST(:v AS uuid),
             CAST(:at AS timestamptz) + g * interval '1 second', 'passed', '[]', 1, 1, true, now()
           FROM monitors m, generate_series(1, :n) g"""
    )
    old, new = online["1.0.0"], online["2.0.0"]
    at = datetime.now(UTC) - timedelta(days=2)
    with get_engine().begin() as c:
        c.execute(fill, {"v": old, "at": at, "n": 6000})
        c.execute(text("ANALYZE online_evaluations"))
        c.execute(fill, {"v": new, "at": at + timedelta(days=1), "n": 3000})
        if analyzed:
            c.execute(text("ANALYZE online_evaluations"))
    with session_scope() as db:
        m = db.query(Monitor).one()
        q = service._decided_query(m, uuid.UUID(online[version]), 250)
        sql = str(q.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        ((plan,),) = db.execute(text("EXPLAIN (ANALYZE, FORMAT JSON) " + sql.replace(":", r"\:"))).all()
    nodes = list(_nodes((json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"]))
    kinds = [n["Node Type"] for n in nodes]
    assert nodes[0]["Actual Rows"] == 250
    assert not [k for k in kinds if "Sort" in k or k == "Seq Scan"], kinds
    read = sum(
        (n["Actual Rows"] + n.get("Rows Removed by Filter", 0)) * n["Actual Loops"]
        for n in nodes
        if "Scan" in n["Node Type"]
    )
    assert read <= 3 * 250, (read, kinds)
