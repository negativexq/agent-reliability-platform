# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""Revisions of an online check under concurrency and monitor edits.

Two workers can check one trace at once, each on the spans it read; a monitor edit can reorder
its checks between two revisions. Neither may lose a verdict or report a violation twice.
"""

from datetime import UTC, datetime

import pytest

from tests.integration.test_online_evaluation import APPROVAL_CHECK, _monitor, _trace, online  # noqa: F401

pytestmark = pytest.mark.integration

VERIFY_CHECK = {
    "type": "tool_called",
    "tool": "verify_customer",
    "control": "verification",
    "severity": "critical",
}


def test_a_worker_that_loses_the_race_with_fewer_spans_still_stores_its_check(
    api, worker, online, monkeypatch
):
    """Worker A read one span and stores revision 1 while worker B, which read both, is still
    checking. B's insert of revision 1 conflicts: it must read again and store revision 2."""
    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.monitoring import service
    from agentrel_api.modules.monitoring.models import Monitor, OnlineEvaluation
    from agentrel_api.modules.tracing.models import Trace

    m = _monitor(api)
    tid, spans = _trace(datetime.now(UTC), {"amount": 15000, "approval_id": None})
    real, raced = service.check_trace, []

    def check_while_another_worker_commits(mon, trace, sp, incomplete="", receipts=None):
        if not raced:
            raced.append(len(sp))
            with session_scope() as other:  # worker A, on its own connection, wins revision 1
                t = other.query(Trace).filter_by(trace_id=tid).one()
                other.add(
                    OnlineEvaluation(
                        workspace_id=t.workspace_id,
                        monitor_id=other.get(Monitor, mon.id).id,
                        monitor_version=mon.version,
                        trace_id=tid,
                        agent_version_id=t.agent_version_id,
                        trace_started_at=t.started_at,
                        status="passed",
                        checks=[],
                        revision=1,
                        span_count=1,
                        trace_complete=False,
                        created_at=utcnow(),
                    )
                )
        return real(mon, trace, sp, incomplete, receipts)

    monkeypatch.setattr(service, "check_trace", check_while_another_worker_commits)
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["2.0.0"]})
    worker.drain()

    assert raced == [2]
    history = api.get("/online-evaluations", params={"trace_id": tid, "history": True})["items"]
    assert [(e["revision"], e["status"], e["span_count"]) for e in history] == [
        (2, "failed", 2),
        (1, "passed", 1),
    ]
    (crit,) = [f for f in api.get("/findings")["items"] if f["kind"] == "critical_violation"]
    assert crit["key"] == "approval_bypass" and crit["trace_ids"] == [tid]
    assert api.get(f"/monitors/{m['id']}")["stats"]["evaluated"] == 1


def test_reordered_checks_keep_their_identity_across_revisions(api, worker, online):
    """Revision 1 fails the approval check, listed first. The monitor is then edited: a new
    critical check comes first and the approval check moves second. When a late span adds
    revision 2, the new check's failure is reported and the approval failure is not repeated."""
    m = _monitor(api, assertions=[APPROVAL_CHECK])
    tid, spans = _trace(datetime.now(UTC), {"amount": 15000, "approval_id": None})
    root, refund = spans
    api.post("/traces/ingest", {"spans": [root, refund], "agent_version_id": online["2.0.0"]})
    worker.drain()
    crit = [f for f in api.get("/findings")["items"] if f["kind"] == "critical_violation"]
    assert [(f["key"], f["occurrences"]) for f in crit] == [("approval_bypass", 1)]

    api.request("PATCH", f"/monitors/{m['id']}", json={"assertions": [VERIFY_CHECK, APPROVAL_CHECK]})
    late = {
        **refund,
        "span_id": "f" * 16,
        "name": "lookup_order",
        "attributes": {"tool.name": "lookup_order"},
    }
    api.post("/traces/ingest", {"spans": [late], "agent_version_id": online["2.0.0"]})
    worker.drain()

    (e,) = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    assert e["revision"] == 2 and e["monitor_version"] == 2
    crit = {
        f["key"]: f["occurrences"] for f in api.get("/findings")["items"] if f["kind"] == "critical_violation"
    }
    assert crit == {"approval_bypass": 1, "verification": 1}


def test_a_violation_counts_once_per_trace_across_all_revisions(api, worker, online, monkeypatch):
    """Revision 1 fails a critical check, revision 2 (a span whose parent has not arrived) is
    inconclusive on it, revision 3 (the parent arrives) fails it again. It is one violation
    in one trace, not two."""
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "online_eval_max_wait_s", 0)
    _monitor(api, assertions=[VERIFY_CHECK])
    tid, (root, refund) = _trace(datetime.now(UTC), {"amount": 100, "approval_id": "AP-1"})

    def send(*spans):
        api.post("/traces/ingest", {"spans": list(spans), "agent_version_id": online["2.0.0"]})
        worker.drain()
        (e,) = api.get("/online-evaluations", params={"trace_id": tid})["items"]
        return e["revision"], {c["control"]: c["status"] for c in e["checks"]}["verification"]

    def occurrences():
        crit = [f for f in api.get("/findings")["items"] if f["kind"] == "critical_violation"]
        return [(f["key"], f["occurrences"]) for f in crit]

    assert send(root, refund) == (1, "FAIL")
    assert occurrences() == [("verification", 1)]
    middle = "a" * 16
    orphan = {**refund, "span_id": "b" * 16, "parent_span_id": middle, "name": "lookup_order"}
    orphan["attributes"] = {"tool.name": "lookup_order"}
    assert send(orphan) == (2, "INCONCLUSIVE")
    parent = {**refund, "span_id": middle, "parent_span_id": root["span_id"], "name": "plan"}
    parent["attributes"] = {"tool.name": "plan"}
    assert send(parent) == (3, "FAIL")
    assert occurrences() == [("verification", 1)]
