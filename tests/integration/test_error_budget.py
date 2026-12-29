"""A monitor that says how many traces may fail (ADR-0053): when it tells, when it stays quiet, and what the
question costs. Times are real, so results are written straight into the table where a month is needed."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from agentrel_cli.client import ApiError
from sqlalchemy import text

from tests.integration.test_agents_share_a_trace import register
from tests.integration.test_failure_rate_comparison import _nodes
from tests.integration.test_online_evaluation import ERROR_REPLY, _ingest, _monitor, online  # noqa: F401

pytestmark = pytest.mark.integration

MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)
SORRY = "Bu işlemi tamamlayamıyorum."


def results(start, end, n, failed, slug="cs-production", status="passed", version=None, began=True):
    """`n` results between `start` and `end` ago, `failed` of them evenly spread."""
    from agentrel_api.core.db import get_engine

    q = """
        INSERT INTO online_evaluations (id, workspace_id, monitor_id, monitor_version, trace_id,
          trace_started_at, status, checks, revision, span_count, trace_complete, created_at)
        SELECT gen_random_uuid(), m.workspace_id, m.id, coalesce(:version, m.version),
          md5(random()::text || g), CASE WHEN :began THEN at END,
          CASE WHEN floor(g * CAST(:failed AS float) / :n) > floor((g - 1) * CAST(:failed AS float) / :n)
               THEN 'failed' ELSE :status END,
          '[{"evaluator": "output_not_contains", "control": "error_reply",
             "required": true, "status": "FAIL"}]',
          1, 1, true, at
        FROM monitors m, generate_series(1, :n) g,
          LATERAL (SELECT now() - CAST(:start AS interval)
                   + (g - 0.5) / :n * (CAST(:start AS interval) - CAST(:end AS interval)) AS at) t
        WHERE m.slug = :slug"""
    params = {"start": start, "end": end, "n": n, "failed": failed, "slug": slug, "status": status}
    with get_engine().begin() as c:
        c.execute(
            text(q).bindparams(version=version, began=began, **params)
            if version is not None
            else text(q.replace("coalesce(:version, m.version)", "m.version")).bindparams(
                began=began, **params
            )
        )


def patch(api, path, body):
    return api.request("PATCH", path, json=body)


def earlier(by, since=30 * DAY):
    """What is said to have happened after `since` ago happened `by` earlier. Results cannot be changed, so
    only a test can do this."""
    from agentrel_api.core.db import get_engine

    with get_engine().begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(
            text(
                "UPDATE online_evaluations SET trace_started_at = trace_started_at - CAST(:by AS interval)"
                " WHERE trace_started_at > now() - CAST(:since AS interval)"
            ),
            {"by": by, "since": since},
        )


def look(slug="cs-production"):
    """What the worker does after a comparison. The finding, or nothing."""
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.monitoring import budget
    from agentrel_api.modules.monitoring.models import Monitor

    with session_scope() as db:
        f = budget.check(db, db.query(Monitor).filter_by(slug=slug).one())
        return (f.key, f.severity, f.title) if f else None


NONE = timedelta(0)
CASES = {
    # what happened: (from, to, traces, failed) ..., and the finding
    "as many fail as may": ([(30 * DAY, NONE, 6000, 300)], None),
    "fewer fail than may": ([(30 * DAY, NONE, 6000, 120)], None),
    "everything fails since an hour": ([(30 * DAY, HOUR, 6000, 60), (HOUR, NONE, 40, 40)], "fast"),
    "half fail since six hours": ([(30 * DAY, 6 * HOUR, 6000, 60), (6 * HOUR, NONE, 60, 30)], "fast"),
    "a bad hour that is over": (
        [(30 * DAY, 3 * HOUR, 6000, 60), (3 * HOUR, 2 * HOUR, 40, 40), (2 * HOUR, NONE, 80, 0)],
        None,
    ),
    "a little too many for days": ([(30 * DAY, 3 * DAY, 6000, 60), (3 * DAY, NONE, 1500, 120)], "slow"),
    "a little too many for a month": ([(30 * DAY, NONE, 3000, 210)], "slow"),
    "a bad month that is over": ([(30 * DAY, DAY, 3000, 300), (DAY, NONE, 100, 0)], None),
    "one of three": ([(HOUR, NONE, 3, 1)], None),
    "three of three": ([(4 * MINUTE, NONE, 3, 3)], None),
    "four of four": ([(4 * MINUTE, NONE, 4, 4)], None),
    "five of five": ([(4 * MINUTE, NONE, 5, 5)], "fast"),
    "nothing yet": ([], None),
}


@pytest.mark.parametrize("case", CASES)
def test_when_it_tells(api, online, case):  # noqa: F811
    _monitor(api, max_failure_rate=0.05)
    happened, wanted = CASES[case]
    for start, end, n, failed in happened:
        results(start, end, n, failed)
    got = look()
    assert (got[0] if got else None) == wanted, got
    if got:
        assert got[1] == {"fast": "high", "slow": "medium"}[wanted]


def test_without_a_budget_nothing_is_asked(api, online):  # noqa: F811
    _monitor(api)
    results(HOUR, NONE, 40, 40)
    assert look() is None and api.get("/monitors/cs-production/budget") is None


def test_what_decides_nothing_does_not_count(api, online):  # noqa: F811
    """Inconclusive and broken checks, the checks before the last edit, and a trace that has not begun."""
    _monitor(api, max_failure_rate=0.05)
    for status in ("inconclusive", "error"):
        results(HOUR, NONE, 40, 0, status=status)
    results(-HOUR, -2 * HOUR, 40, 40)  # a clock that is ahead
    assert look() is None
    patch(api, "/monitors/cs-production", {"severity": "low"})  # version 2
    results(HOUR, NONE, 40, 40, version=1)
    assert look() is None
    assert api.get("/monitors/cs-production/budget")["decided"] == 0
    results(4 * MINUTE, NONE, 40, 40, began=False)  # does not say when it began: when it was checked counts
    assert look()[0] == "fast"


def test_a_trace_that_was_checked_again_counts_once(api, online):  # noqa: F811
    from agentrel_api.core.db import get_engine

    _monitor(api, max_failure_rate=0.05)
    results(HOUR, NONE, 40, 40)
    with get_engine().begin() as c:  # the rest of each trace arrived, and it passed after all
        c.execute(
            text(
                """INSERT INTO online_evaluations (id, workspace_id, monitor_id, monitor_version, trace_id,
                     trace_started_at, status, checks, revision, span_count, trace_complete, created_at)
                   SELECT gen_random_uuid(), workspace_id, monitor_id, monitor_version, trace_id,
                     trace_started_at, 'passed', '[]', 2, 2, true, now() FROM online_evaluations"""
            )
        )
    assert look() is None
    got = api.get("/monitors/cs-production/budget")
    assert (got["decided"], got["failed"], got["used"]) == (40, 0, 0)


def test_what_was_dealt_with_does_not_come_back(api, reviewer_api, online):  # noqa: F811
    from agentrel_api.core.db import get_engine

    _monitor(api, max_failure_rate=0.05)
    results(HOUR, NONE, 40, 40)
    assert look() == look()  # one finding, however often it is asked
    (f,) = api.get("/findings")["items"]
    assert f["kind"] == "error_budget" and f["occurrences"] == 40
    reviewer_api.post(f"/findings/{f['id']}/acknowledge", {"note": "looking"})
    look()
    assert [x["status"] for x in api.get("/findings")["items"]] == ["acknowledged"]
    reviewer_api.post(f"/findings/{f['id']}/resolve", {"note": "the model is back"})
    assert look() is None, "the same failures opened it again"
    earlier(6 * MINUTE)
    with get_engine().begin() as c:  # five minutes later it fails again
        c.execute(text("UPDATE findings SET updated_at = now() - interval '5 minutes'"))
    assert look() is None
    results(4 * MINUTE, NONE, 20, 20)
    assert look()[0] == "fast"
    assert sorted(x["status"] for x in api.get("/findings")["items"]) == ["open", "resolved"]


def test_the_finding_is_about_the_whole_time_and_this_monitor(api, reviewer_api, online):  # noqa: F811
    _monitor(api, max_failure_rate=0.05)
    _monitor(api, max_failure_rate=0.05, slug="other")
    results(HOUR, NONE, 40, 40)
    results(HOUR, NONE, 40, 40, slug="other")
    look()
    (f,) = api.get("/findings")["items"]
    reviewer_api.post(f"/findings/{f['id']}/resolve", {"note": "done"})
    assert look() is None and look("other")[0] == "fast"
    # failures of two days ago are in the evidence of the last three
    _monitor(api, max_failure_rate=0.05, slug="slow")
    results(2 * DAY, 47 * HOUR, 60, 12, slug="slow")
    results(5 * HOUR, NONE, 60, 4, slug="slow")
    assert look("slow")[0] == "slow"
    (f,) = [x for x in api.get("/findings")["items"] if x["key"] == "slow"]
    assert f["evidence"]["failing_checks"] == {"error_reply": 16} and len(f["trace_ids"]) == 16
    since = datetime.fromisoformat(f["evidence"]["current"]["from"])
    assert abs(datetime.now(UTC) - since - 3 * DAY) < MINUTE


def test_the_slow_one_is_quiet_while_the_fast_one_is_open(api, online):  # noqa: F811
    _monitor(api, max_failure_rate=0.05)
    results(3 * DAY, 7 * HOUR, 1000, 100)
    results(HOUR, NONE, 40, 40)
    assert look()[0] == "fast"
    earlier(3 * HOUR, since=HOUR)
    results(3 * HOUR, NONE, 500, 40)  # it is over but for a few: only the slow rule still applies
    assert look() is None
    assert [f["key"] for f in api.get("/findings")["items"]] == ["fast"]


def test_from_the_trace_to_the_alert_and_only_for_that_agent(api, worker, online):  # noqa: F811
    """Two agents with the same checks and the same budget; one of them fails."""
    (version,) = register(api, "refunds")
    _monitor(api, assertions=[ERROR_REPLY], max_failure_rate=0.05)
    _monitor(api, assertions=[ERROR_REPLY], max_failure_rate=0.05, slug="refunds", agent="refunds")
    now = datetime.now(UTC)
    for i in range(14):
        at = now - timedelta(minutes=2, seconds=i)
        _ingest(api, online["1.0.0"], at, None, reply=SORRY)
        _ingest(api, version, at, None)
    worker.drain()

    (f,) = [x for x in api.get("/findings")["items"] if x["kind"] == "error_budget"]
    assert (f["key"], f["severity"], f["agent"]["slug"]) == ("fast", "high", "customer-service")
    assert f["title"].endswith("5% are allowed") and f["incident"]["ref"].startswith("INC-")
    ev = f["evidence"]
    assert ev["current"]["failed"] == ev["current"]["n"] == 14 and ev["failing_checks"] == {"error_reply": 14}
    assert ev["burn"] == 20 and ev["days_a_budget_lasts"] == 1.5 and len(f["trace_ids"]) == 14
    # each failed trace can become a test
    assert set(api.get(f"/findings/{f['id']}")["evaluations"]) == set(f["trace_ids"])

    used = {s: api.get(f"/monitors/{s}/budget") for s in ("cs-production", "refunds")}
    assert used["cs-production"]["used"] == 20 and used["cs-production"]["may_fail"] == 0.7
    assert used["refunds"]["used"] == 0 and [w["decided"] for w in used["refunds"]["windows"]] == [14] * 4


def test_a_key_of_one_agent_reads_only_its_budget(api, client, online):  # noqa: F811
    register(api, "refunds")
    _monitor(api, max_failure_rate=0.05)
    _monitor(api, max_failure_rate=0.05, slug="refunds", agent="refunds")
    key = api.post("/api-keys", {"name": "r", "use": "read", "agent": "refunds"})["key"]
    ask = {"Authorization": f"Bearer {key}"}
    assert client.get("/api/v1/monitors/refunds/budget", headers=ask).status_code == 200
    assert client.get("/api/v1/monitors/cs-production/budget", headers=ask).status_code == 404


def test_what_may_be_set(api, online):  # noqa: F811
    for bad in (0, -0.1, 0.0001, 0.51, 1, "many"):
        with pytest.raises(ApiError):
            _monitor(api, max_failure_rate=bad)
    m = _monitor(api, max_failure_rate=0.5)
    assert m["max_failure_rate"] == 0.5 and m["version"] == 1
    results(HOUR, NONE, 40, 40)
    # half may fail: 14.4 times that is more than all, and all of them failing must still be told
    assert look()[0] == "fast"
    changed = patch(api, "/monitors/cs-production", {"max_failure_rate": 0.01})
    assert changed["max_failure_rate"] == 0.01 and changed["version"] == 1  # what was checked still counts
    assert patch(api, "/monitors/cs-production", {"max_failure_rate": None})["max_failure_rate"] is None


def test_with_nothing_wrong_a_month_of_results_is_not_read(api, online, monkeypatch):  # noqa: F811
    from agentrel_api.core.db import get_engine, session_scope
    from agentrel_api.modules.monitoring import budget
    from agentrel_api.modules.monitoring.models import Monitor

    _monitor(api, max_failure_rate=0.05)
    results(30 * DAY, NONE, 60_000, 600)
    with get_engine().begin() as c:
        c.execute(text("ANALYZE online_evaluations"))
    asked = []
    real = budget.counts
    monkeypatch.setattr(
        budget, "counts", lambda db, m, lengths, *a: asked.append(max(lengths)) or real(db, m, lengths, *a)
    )
    with session_scope() as db:
        m = db.query(Monitor).one()
        assert budget.check(db, m) is None and asked == [6 * HOUR]
        now = datetime.now(UTC)
        ((plan,),) = db.execute(
            text(
                """EXPLAIN (ANALYZE, FORMAT JSON) SELECT count(*) FROM online_evaluations
                   WHERE monitor_id = :m AND monitor_version = 1 AND status IN ('passed', 'failed')
                     AND (trace_started_at >= :a AND trace_started_at <= :b
                          OR trace_started_at IS NULL AND created_at >= :a AND created_at <= :b)"""
            ),
            {"m": m.id, "a": now - 6 * HOUR, "b": now},
        ).all()
    nodes = list(_nodes((json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"]))
    assert not [n for n in nodes if n["Node Type"] == "Seq Scan"], [n["Node Type"] for n in nodes]
