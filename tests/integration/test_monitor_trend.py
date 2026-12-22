# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""A monitor's failure rate over time: decided traces per time bucket, with a 95% interval,
the agent versions seen, and the findings opened in the window."""

from datetime import UTC, datetime, timedelta

import pytest
from agentrel_cli.client import ApiError

from tests.integration.test_online_evaluation import _ingest, _monitor, online  # noqa: F401

pytestmark = pytest.mark.integration

GOOD = {"amount": 15000, "approval_id": "AP-1"}
BAD = {"amount": 15000, "approval_id": None}


def test_a_monitor_trend_buckets_its_checked_traces(api, worker, online):
    m = _monitor(api)
    now = datetime.now(UTC)
    # Mid-hour: the traces are seconds apart and must not fall on both sides of a full hour.
    mid = now.replace(minute=30, second=0)
    # three hours ago: 4 good v1 traces; one hour ago: 2 good, 2 bad v2 traces
    for i in range(4):
        _ingest(api, online["1.0.0"], mid - timedelta(hours=3, seconds=-i), GOOD)
    for i, refund in enumerate((GOOD, GOOD, BAD, BAD)):
        _ingest(api, online["2.0.0"], mid - timedelta(hours=1, seconds=-i), refund)
    worker.drain()

    t = api.get(f"/monitors/{m['slug']}/trend")
    assert t["window"] == "24h" and t["bucket_seconds"] == 3600 and len(t["series"]) == 24
    assert t["monitor_version"] == 1
    starts = [datetime.fromisoformat(b["t"]) for b in t["series"]]
    assert starts == sorted(starts)
    assert starts[-1] <= datetime.now(UTC) and now < starts[-1] + timedelta(hours=1)

    filled = [b for b in t["series"] if b["decided"]]
    assert [(b["passed"], b["failed"]) for b in filled] == [(4, 0), (2, 2)]
    early, late = filled
    assert early["failure_rate"] == 0 and early["agent_versions"] == ["1.0.0"]
    assert late["failure_rate"] == 0.5 and late["agent_versions"] == ["2.0.0"]
    assert 0 < late["lower"] < 0.5 < late["upper"] < 1
    empty = next(b for b in t["series"] if not b["decided"])
    assert empty["failure_rate"] is None and empty["lower"] is None and empty["agent_versions"] == []
    assert t["totals"] == {"passed": 6, "failed": 2, "inconclusive": 0, "error": 0, "decided": 8}

    # the critical approval bypass opened a finding in the window
    [f] = t["findings"]
    assert f["kind"] == "critical_violation" and f["severity"] == "critical"
    assert datetime.fromisoformat(f["at"]) >= starts[0]

    week = api.get(f"/monitors/{m['id']}/trend", params={"window": "7d"})
    assert week["bucket_seconds"] == 6 * 3600 and len(week["series"]) == 28
    assert week["totals"]["decided"] == 8
    with pytest.raises(ApiError) as e:
        api.get(f"/monitors/{m['id']}/trend", params={"window": "1y"})
    assert e.value.status == 422


def test_a_new_monitor_version_starts_a_new_trend(api, worker, online):
    m = _monitor(api)
    now = datetime.now(UTC)
    _ingest(api, online["2.0.0"], now - timedelta(minutes=30), BAD)
    worker.drain()
    api.request("PATCH", f"/monitors/{m['id']}", json={"severity": "medium"})
    _ingest(api, online["1.0.0"], now - timedelta(minutes=20), GOOD)
    worker.drain()

    current = api.get(f"/monitors/{m['id']}/trend")
    assert current["monitor_version"] == 2
    assert current["totals"]["passed"] == 1 and current["totals"]["failed"] == 0
    older = api.get(f"/monitors/{m['id']}/trend", params={"version": 1})
    assert older["monitor_version"] == 1 and older["totals"]["failed"] == 1
