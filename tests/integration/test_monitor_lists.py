# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""What the console reads of a monitor and of the traces, with many of them stored: the numbers are
those a plain count gives, also for traces checked twice, and a list reads its page and not the table."""

import json
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, event, text

from tests.integration.test_online_evaluation import ERROR_REPLY, _monitor, online  # noqa: F401

pytestmark = pytest.mark.integration

N = 6000
FILL = """INSERT INTO online_evaluations (id, workspace_id, monitor_id, monitor_version, trace_id,
            agent_version_id, trace_started_at, status, checks, revision, span_count, trace_complete,
            created_at)
          SELECT gen_random_uuid(), m.workspace_id, m.id, m.version, md5('t' || g), CAST(:v AS uuid),
            CASE WHEN g % 7 > 0 THEN now() - g * interval '1 minute' END,
            CASE WHEN g % 500 = 0 THEN 'error' WHEN g % 300 = 1 THEN 'failed' ELSE 'passed' END,
            '[]', 1, 1, true, now() - g * interval '1 minute' + interval '20 seconds'
          FROM monitors m, generate_series(1, :n) g"""
AGAIN = """INSERT INTO online_evaluations (id, workspace_id, monitor_id, monitor_version, trace_id,
             agent_version_id, trace_started_at, status, checks, revision, span_count, trace_complete,
             created_at)
           SELECT gen_random_uuid(), workspace_id, monitor_id, monitor_version, trace_id,
             agent_version_id, trace_started_at, 'failed', '[]', revision + 1, 2, true,
             created_at + interval '10 seconds'
           FROM online_evaluations WHERE revision = :r AND hashtext(trace_id) % :k = 0"""
TRACES = """INSERT INTO traces (id, workspace_id, trace_id, source, agent_version_id, root_name, status,
              started_at, span_count, attributes, models, revision, created_at)
            SELECT gen_random_uuid(), m.workspace_id, md5('t' || g), 'ingest', CAST(:v AS uuid), 'turn', 'ok',
              now() - g * interval '1 minute', 1, '{}', '[]', 1, now() - g * interval '1 minute'
            FROM monitors m, generate_series(1, :n) g"""


@pytest.fixture
def many(api, online):
    """6,000 checked traces, one a minute; some checked twice or three times; some with no start time."""
    from agentrel_api.core.db import get_engine

    m = _monitor(api, assertions=[ERROR_REPLY])
    with get_engine().begin() as c:
        c.execute(text(TRACES), {"v": online["1.0.0"], "n": N})
        c.execute(text(FILL), {"v": online["1.0.0"], "n": N})
        c.execute(text(AGAIN), {"r": 1, "k": 40})
        c.execute(text(AGAIN), {"r": 2, "k": 120})
        c.execute(text("ANALYZE online_evaluations"))
        c.execute(text("ANALYZE traces"))
        rows = c.execute(
            text("SELECT trace_id, revision, status, trace_started_at, created_at FROM online_evaluations")
        ).all()
    assert Counter(r.revision for r in rows)[3] > 5
    return m, rows


def _current(rows):
    newest = {}
    for r in rows:
        if r.trace_id not in newest or r.revision > newest[r.trace_id].revision:
            newest[r.trace_id] = r
    return list(newest.values())


def test_the_numbers_count_a_trace_checked_again_once(api, many):
    m, rows = many
    current = _current(rows)
    assert len(rows) > len(current) == N

    asked = datetime.now(UTC)
    stats = api.get(f"/monitors/{m['id']}")["stats"]
    assert api.get("/monitors")["items"][0]["stats"]["evaluated"] == stats["evaluated"] == N
    assert datetime.fromisoformat(stats["last_evaluated_at"]) == max(r.created_at for r in rows)
    day = Counter(r.status for r in current if r.created_at >= asked - timedelta(days=1))
    assert {k: stats["last_24h"][k] for k in day} == dict(day) and day["failed"] > 5

    for window in ("24h", "7d"):
        t = api.get(f"/monitors/{m['id']}/trend", params={"window": window})
        start, end = (datetime.fromisoformat(t[k]) for k in ("start", "end"))
        seen = [(r.trace_started_at or r.created_at, r.status) for r in current]
        want = Counter(s for at, s in seen if start <= at < end)
        assert {k: v for k, v in t["totals"].items() if k != "decided" and v} == dict(want)
        step = timedelta(seconds=t["bucket_seconds"])
        for b in t["series"]:
            at = datetime.fromisoformat(b["t"])
            one = Counter(s for x, s in seen if at <= x < min(at + step, end))
            assert (b["passed"], b["failed"], b["error"]) == (one["passed"], one["failed"], one["error"])


@pytest.mark.parametrize("status", [None, "failed", "error", "inconclusive", "passed"])
def test_the_pages_of_a_list_are_all_of_it_newest_first(api, many, status):
    m, rows = many
    want = [r for r in _current(rows) if status in (None, r.status)]
    got, params = [], {"limit": 500} | ({"status": status} if status else {})
    while True:
        p = api.get(f"/monitors/{m['id']}/evaluations", params=params)
        got += [(e["trace_id"], e["revision"]) for e in p["items"]]
        if not p["next_cursor"]:
            break
        params["cursor"] = p["next_cursor"]
    assert got == [(r.trace_id, r.revision) for r in sorted(want, key=lambda r: r.created_at, reverse=True)]


def _nodes(plan):
    yield plan
    for p in plan.get("Plans", []):
        yield from _nodes(p)


@pytest.mark.parametrize(
    "path",
    [
        "/monitors/cs-production/evaluations?limit=50",
        "/monitors/cs-production/evaluations?limit=50&status=failed",
        "/monitors/cs-production/evaluations?limit=50&status=inconclusive",
        "/monitors/cs-production/evaluations?limit=50&status=passed",
        "/traces?limit=50",
    ],
)
def test_a_list_reads_its_page_and_not_the_table(api, many, path):
    """The plan and not the time: results are kept for good, so what reads them all gets slower for good."""
    from agentrel_api.core.db import get_engine

    ran = []

    def listen(conn, cursor, statement, parameters, context, executemany):
        if "ORDER BY" in statement and " LIMIT " in statement and "created_at DESC" in statement:
            ran.append((statement, parameters))

    event.listen(Engine, "before_cursor_execute", listen)
    try:
        api.get(path)
    finally:
        event.remove(Engine, "before_cursor_execute", listen)
    ((sql, params),) = ran
    with get_engine().connect() as c:
        ((plan,),) = c.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + sql, params).all()
    nodes = list(_nodes((json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"]))
    kinds = [n["Node Type"] for n in nodes]
    assert not [k for k in kinds if "Sort" in k or k == "Seq Scan"], kinds
    read = sum(
        (n["Actual Rows"] + n.get("Rows Removed by Filter", 0)) * n["Actual Loops"]
        for n in nodes
        if "Scan" in n["Node Type"]
    )
    assert read <= 400, (read, kinds)  # a page of 51, and the rechecks, which are few
