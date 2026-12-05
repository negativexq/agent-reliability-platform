# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""Incident and finding transactions lock in one order: the workspace's incident lock, then the
incident, then its findings. Two of them at once wait for each other instead of deadlocking."""

import threading
import time
from datetime import UTC, datetime

import pytest

from tests.integration.test_online_evaluation import APPROVAL_CHECK, _ingest, _monitor, online  # noqa: F401

pytestmark = pytest.mark.integration


def test_resolving_an_incident_while_the_worker_opens_a_finding_does_not_deadlock(
    api, worker, online, monkeypatch
):
    """The worker updates the critical finding (locking it) and, in the same transaction, opens a
    regression finding, which joins the agent's live incident (locking that). A person resolves
    the incident at the same moment: the incident, then its findings. Opposite orders deadlock."""
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.monitoring import incidents, service
    from agentrel_api.modules.monitoring.models import Finding, Monitor

    m = _monitor(api, assertions=[APPROVAL_CHECK])
    _ingest(api, online["2.0.0"], datetime.now(UTC), {"amount": 15000, "approval_id": None})
    worker.drain()
    (inc,) = api.get("/incidents", params={"status": "live"})["items"]

    worker_has_finding, person_has_incident = threading.Event(), threading.Event()
    real_locked = incidents._locked

    def locked(db, i):
        worker_has_finding.wait(5)
        i = real_locked(db, i)
        person_has_incident.set()
        time.sleep(0.5)  # the worker reaches for the incident while the person holds it
        return i

    monkeypatch.setattr(incidents, "_locked", locked)
    errors: list[tuple[str, BaseException]] = []

    def person():
        try:
            api.post(
                f"/incidents/{inc['ref']}/resolve", {"note": "approval check fixed", "resolve_findings": True}
            )
        except BaseException as e:  # noqa: BLE001 - reported by the assertion below
            errors.append(("person", e))

    def worker_tx():
        try:
            with session_scope() as db:
                mon = db.get(Monitor, m["id"])
                trace = "e" * 32
                service.open_finding(
                    db, mon, "critical_violation", "approval_bypass", "x", "critical", {}, [trace]
                )
                worker_has_finding.set()
                person_has_incident.wait(3)  # with one lock order the person cannot get it yet
                service.open_finding(
                    db, mon, "failure_rate_regression", "failure_rate", "rate rose", "high", {}, []
                )
        except BaseException as e:  # noqa: BLE001
            errors.append(("worker", e))

    threads = [threading.Thread(target=person), threading.Thread(target=worker_tx)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []

    done = api.get(f"/incidents/{inc['ref']}")
    assert done["status"] == "resolved"
    with session_scope() as db:
        kinds = {f.kind: (f.status, f.incident_id is not None) for f in db.query(Finding).all()}
    # the regression finding committed first, joined the live incident and was resolved with it
    assert kinds == {"critical_violation": ("resolved", True), "failure_rate_regression": ("resolved", True)}
