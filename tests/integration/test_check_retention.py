# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""Results of online checks are kept as long as the workspace says, except those that something still
needs: comparing failure rates, and an open finding."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.models import OnlineEvaluation
from agentrel_api.modules.monitoring import retention, service
from agentrel_api.modules.monitoring.models import Finding, Monitor
from agentrel_api.workers.runner import schedule_periodic
from agentrel_cli.client import ApiError
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_online_evaluation import _monitor, online  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
def monitor(api, online):
    from uuid import UUID

    return UUID(_monitor(api)["id"])


def store(monitor_id, version_id, ages, *, status="passed", monitor_version=None):
    """One result for each age in days, as if its trace had been checked that long ago."""
    with session_scope() as db:
        m = db.get(Monitor, monitor_id)
        rows = [
            OnlineEvaluation(
                workspace_id=m.workspace_id,
                monitor_id=m.id,
                monitor_version=monitor_version or m.version,
                trace_id=secrets.token_hex(16),
                agent_version_id=version_id,
                trace_started_at=utcnow() - timedelta(days=age),
                created_at=utcnow() - timedelta(days=age),
                status=status,
                checks=[],
            )
            for age in ages
        ]
        db.add_all(rows)
        return [r.trace_id for r in rows]


def stored():
    with session_scope() as db:
        return set(db.scalars(select(OnlineEvaluation.trace_id)))


def audited(api):
    return [e["data"] for e in api.get("/audit-events?action=checks.")["items"]]


def test_the_period_is_an_admins_choice_and_changes_nothing_else(api, reviewer_api):
    api.put("/workspace/retention", {"trace_retention_days": 90})
    for bad in ({"check_retention_days": 29}, {"check_retention_days": 3651}, {}):
        with pytest.raises(ApiError, match="422"):
            api.put("/workspace/retention", bad)
    with pytest.raises(ApiError, match="403"):
        reviewer_api.put("/workspace/retention", {"check_retention_days": 90})
    both = {"trace_retention_days": 90, "check_retention_days": 180}
    assert api.put("/workspace/retention", {"check_retention_days": 180}) == both
    assert api.put("/workspace/retention", {"check_retention_days": None})["trace_retention_days"] == 90


def test_old_results_go_and_what_a_comparison_needs_stays(api, worker, online, monitor, monkeypatch):
    """The monitor compares 10 results with the 10 before them, so 20 of each version stay."""
    monkeypatch.setattr(retention, "BATCH", 7)  # several transactions
    v1, v2 = online["1.0.0"], online["2.0.0"]
    replaced = store(monitor, v1, range(200, 230))  # long ago, 30 results: the 20 newest stay
    seldom = store(monitor, v2, range(100, 112))  # fewer than a comparison needs: all stay
    recent = store(monitor, v2, [1, 2, 89])
    unclear = store(monitor, v1, [205, 300], status="inconclusive")  # no comparison counts these
    before = store(monitor, v1, [100, 101], monitor_version=99)  # nor those of an earlier definition
    nameless = store(monitor, None, [120])
    everything = stored()

    now = datetime.now(UTC)
    schedule_periodic(now=now)
    worker.drain()
    assert stored() == everything and not audited(api)  # for good, until somebody says otherwise

    api.put("/workspace/retention", {"check_retention_days": 90})
    with session_scope() as db:
        m = db.get(Monitor, monitor)
        compared = {v: service._decided(db, m, v, 20) for v in (v1, v2)}
    schedule_periodic(now=now + timedelta(hours=1))
    worker.drain()
    assert stored() == {*replaced[:20], *seldom, *recent}
    assert not stored() & {*unclear, *before, *nameless}
    with session_scope() as db:
        m = db.get(Monitor, monitor)
        assert {v: service._decided(db, m, v, 20) for v in (v1, v2)} == compared
    (data,) = audited(api)
    assert data.items() >= {"check_retention_days": 90, "results": 15}.items()


def test_what_an_open_finding_points_at_stays_until_it_is_resolved(api, worker, online, monitor):
    named, other = store(monitor, online["1.0.0"], [100, 100], status="inconclusive")
    with session_scope() as db:
        m = db.get(Monitor, monitor)
        db.add(
            Finding(
                workspace_id=m.workspace_id,
                monitor_id=m.id,
                agent_id=m.agent_id,
                kind="critical_failure",
                key="approval_bypass",
                title="A refund without an approval",
                severity="critical",
                first_seen_at=utcnow(),
                last_seen_at=utcnow(),
                trace_ids=[named],
            )
        )
    assert retention.expire(monitor, 90) == 1 and stored() == {named}
    finding = api.get("/findings")["items"][0]["id"]
    api.post(f"/findings/{finding}/resolve", {"note": "The approval check is back."})
    assert retention.expire(monitor, 90) == 1 and stored() == set()


def test_nobody_changes_a_result_or_deletes_a_young_one(online, monitor):
    store(monitor, online["1.0.0"], [29, 31])
    with pytest.raises(DBAPIError, match="immutable"), session_scope() as db:
        db.execute(text("UPDATE online_evaluations SET status = 'passed'"))
    with pytest.raises(DBAPIError, match="immutable"), session_scope() as db:
        db.execute(text("DELETE FROM online_evaluations"))
    with session_scope() as db:
        old = "DELETE FROM online_evaluations WHERE created_at < now() - interval '30 days'"
        assert db.execute(text(old)).rowcount == 1
