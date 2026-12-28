# ruff: noqa: F811 - pytest fixtures imported from the findings and alerts tests
"""Phase 6 (R-INC, ADR-0020): incidents group the findings of one agent, have an owner, a status
and an append-only timeline. Findings come from the real online-evaluation pipeline."""

from datetime import UTC, datetime, timedelta

import pytest
from agentrel_cli.client import ApiError
from sqlalchemy import select, text

from tests.integration.test_alerts import _webhook, receiver, secrets_env  # noqa: F401 - fixtures
from tests.integration.test_online_evaluation import _ingest, _monitor, online  # noqa: F401

pytestmark = pytest.mark.integration


def _bad_traffic(api, online, worker, start_min=9, n=10):
    now = datetime.now(UTC)
    for i in range(n):
        _ingest(
            api,
            online["2.0.0"],
            now - timedelta(minutes=start_min, seconds=-i),
            {"amount": 15000, "approval_id": None},
        )
    worker.drain()


def _incident_with_two_findings(api, online, worker):
    """A baseline of good v1 traffic, then v2 refunds without approval: a critical violation and
    a failure-rate regression of the same agent."""
    _monitor(api)
    now = datetime.now(UTC)
    for i in range(10):
        _ingest(
            api,
            online["1.0.0"],
            now - timedelta(minutes=30, seconds=-i),
            {"amount": 15000, "approval_id": "AP-1"},
        )
    _bad_traffic(api, online, worker)
    (inc,) = api.get("/incidents", params={"status": "live"})["items"]
    return inc


def _expect(status, fn, *a, **kw):
    with pytest.raises(ApiError) as e:
        fn(*a, **kw)
    assert e.value.status == status, e.value
    return e.value


def test_findings_of_an_agent_open_one_incident_and_alert(
    api,
    worker,
    online,
    receiver,
    secrets_env,  # noqa: F811
):
    ch = _webhook(api, receiver)
    api.post(
        "/alert-rules",
        {"slug": "inc", "name": "Incidents", "channel_id": ch["id"], "events": ["incident.opened"]},
    )
    inc = _incident_with_two_findings(api, online, worker)

    assert inc["number"] == 1 and inc["ref"] == "INC-1"
    assert inc["status"] == "open" and inc["severity"] == "critical"
    assert inc["agent"]["slug"] == "customer-service" and inc["owner"] is None
    assert inc["findings_count"] == 2 and inc["live_findings"] == 2

    full = api.get("/incidents/INC-1")
    assert full["id"] == inc["id"] and api.get(f"/incidents/{inc['id']}")["number"] == 1
    assert {f["kind"] for f in full["findings"]} == {"critical_violation", "failure_rate_regression"}
    kinds = [e["kind"] for e in full["events"]]
    assert kinds[0] == "opened" and kinds.count("finding_added") == 1  # the first one opened it
    assert all(e["actor"] == "system" for e in full["events"])

    for f in full["findings"]:
        assert api.get(f"/findings/{f['id']}")["incident"] == {
            "id": inc["id"],
            "number": 1,
            "ref": "INC-1",
            "status": "open",
        }
    listed = api.get("/findings", params={"status": "live"})["items"]
    assert {f["incident"]["ref"] for f in listed} == {"INC-1"}

    (d,) = api.get("/alert-deliveries", params={"resource_id": inc["id"]})["items"]
    assert d["event_type"] == "incident.opened" and d["severity"] == "critical"
    assert d["payload"]["incident"]["ref"] == "INC-1" and d["payload"]["url"].endswith(
        f"/incidents/{inc['id']}"
    )

    # more failures of live findings do not add timeline rows or incidents
    before = len(api.get("/incidents/INC-1")["events"])
    _bad_traffic(api, online, worker, start_min=5, n=2)
    assert len(api.get("/incidents/INC-1")["events"]) == before
    assert len(api.get("/incidents")["items"]) == 1


def test_owner_status_and_an_append_only_timeline(api, reviewer_api, worker, online):
    inc = _incident_with_two_findings(api, online, worker)
    ref = f"/incidents/{inc['id']}"
    me = reviewer_api.get("/me")["email"]

    # the owner must be a member of the workspace
    _expect(422, api.request, "PATCH", ref, json={"owner": "stranger@example.com"})
    _expect(422, api.request, "PATCH", ref, json={"severity": "urgent"})
    _expect(404, api.get, "/incidents/INC-99")

    acked = reviewer_api.post(f"{ref}/acknowledge", {"note": "looking at v2"})
    assert acked["status"] == "acknowledged" and acked["owner"] == me  # the first to act owns it
    _expect(409, reviewer_api.post, f"{ref}/acknowledge", {"note": ""})
    assert reviewer_api.post(f"{ref}/mitigate", {"note": "rolled back to 1.0.0"})["status"] == "mitigated"
    reviewer_api.post(f"{ref}/notes", {"note": "v2 skips the approval step"})
    _expect(422, reviewer_api.post, f"{ref}/notes", {"note": "  "})
    patched = api.request(
        "PATCH", ref, json={"title": "v2 refunds without approval", "summary": "Since 2.0.0."}
    )
    assert patched["title"] == "v2 refunds without approval" and patched["summary"] == "Since 2.0.0."

    # a new finding of the agent while mitigated: the impact is back, the incident reopens
    crit = next(f for f in api.get(ref)["findings"] if f["kind"] == "critical_violation")
    reviewer_api.post(f"/findings/{crit['id']}/resolve", {"note": "covered by the rollback"})
    _bad_traffic(api, online, worker, start_min=4, n=1)
    full = api.get(ref)
    assert full["status"] == "open" and full["findings_count"] == 3
    kinds = [e["kind"] for e in full["events"]]
    for k in ("acknowledged", "mitigated", "note", "title_changed", "summary_changed", "finding_resolved"):
        assert k in kinds, k
    assert kinds[-2:] == ["finding_added", "reopened"]
    note = next(e for e in full["events"] if e["kind"] == "note")
    assert note["actor"] == me and note["data"]["note"] == "v2 skips the approval step"

    # resolving needs a note, and no live findings unless they are resolved with it
    _expect(422, reviewer_api.post, f"{ref}/resolve", {"note": ""})
    err = _expect(409, reviewer_api.post, f"{ref}/resolve", {"note": "fixed in 2.0.1"})
    assert "2 live finding" in str(err)
    done = reviewer_api.post(
        f"{ref}/resolve",
        {"note": "fixed in 2.0.1", "root_cause": "approval check removed", "resolve_findings": True},
    )
    assert done["status"] == "resolved" and done["live_findings"] == 0
    assert (
        done["resolution"]["root_cause"] == "approval check removed"
        and done["resolution"]["resolved_by"] == me
    )
    assert all(f["status"] == "resolved" for f in api.get(ref)["findings"])
    _expect(409, reviewer_api.post, f"{ref}/mitigate", {"note": ""})
    _expect(409, reviewer_api.request, "PATCH", ref, json={"title": "too late"})

    # a recurrence opens a new incident; the resolved one stays as it was
    _bad_traffic(api, online, worker, start_min=2, n=1)
    live = api.get("/incidents", params={"status": "live"})["items"]
    assert [i["ref"] for i in live] == ["INC-2"]
    assert api.get(ref)["status"] == "resolved"

    # the timeline is evidence: rows cannot be changed or deleted
    from agentrel_api.core.db import get_engine

    with pytest.raises(Exception, match="immutable"), get_engine().begin() as c:
        c.execute(text("UPDATE incident_events SET kind = 'note'"))
    actions = {e["action"] for e in api.get("/audit-events", params={"resource_type": "incident"})["items"]}
    assert {"incident.opened", "incident.acknowledged", "incident.mitigated", "incident.resolved"} <= actions


def test_medium_findings_join_but_do_not_open_and_people_regroup(api, reviewer_api, worker, online):
    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.monitoring import incidents
    from agentrel_api.modules.monitoring.models import Finding, Monitor

    m = _monitor(api)

    def medium(key):
        with session_scope() as db:
            mon = db.get(Monitor, m["id"])
            now = utcnow()
            f = Finding(
                workspace_id=mon.workspace_id,
                monitor_id=mon.id,
                agent_id=mon.agent_id,
                kind="critical_violation",
                key=key,
                title=f"Medium: {key}",
                severity="medium",
                status="open",
                first_seen_at=now,
                last_seen_at=now,
                occurrences=1,
                trace_ids=[],
                evidence={},
                updated_at=now,
            )
            db.add(f)
            db.flush()
            incidents.finding_opened(db, f)
            return str(f.id)

    lone = medium("tone")
    assert api.get("/incidents")["items"] == []
    assert api.get(f"/findings/{lone}")["incident"] is None

    # people open one by hand from findings; severity comes from the worst finding
    _expect(422, reviewer_api.post, "/incidents", {"title": "", "finding_ids": [lone]})
    made = reviewer_api.post("/incidents", {"title": "Odd tone", "finding_ids": [lone]})
    assert made["ref"] == "INC-1" and made["severity"] == "medium" and made["findings_count"] == 1
    _expect(409, reviewer_api.post, "/incidents", {"title": "Again", "finding_ids": [lone]})

    # a medium finding joins the agent's live incident
    joined = medium("greeting")
    assert api.get(f"/findings/{joined}")["incident"]["ref"] == "INC-1"

    # a finding of another agent cannot be added
    other = api.post(
        "/agents", {"slug": "billing", "name": "Billing", "risk_level": "low", "agent_type": "rag"}
    )
    api.post(
        "/monitors",
        {
            "slug": "billing-prod",
            "name": "Billing",
            "agent": "billing",
            "assertions": [{"type": "output_not_contains", "any_of": ["x"]}],
        },
    )
    with session_scope() as db:
        bm = db.scalar(select(Monitor).where(Monitor.slug == "billing-prod"))
        now = utcnow()
        bf = Finding(
            workspace_id=bm.workspace_id,
            monitor_id=bm.id,
            agent_id=bm.agent_id,
            kind="critical_violation",
            key="x",
            title="Billing",
            severity="low",
            status="open",
            first_seen_at=now,
            last_seen_at=now,
            occurrences=1,
            trace_ids=[],
            evidence={},
            updated_at=now,
        )
        db.add(bf)
        db.flush()
        billing_finding = str(bf.id)
    assert other["slug"] == "billing"
    _expect(422, reviewer_api.post, f"/incidents/{made['id']}/findings", {"finding_ids": [billing_finding]})

    # moving a finding: remove it from one incident, add it to another
    second = reviewer_api.post(
        "/incidents", {"title": "Greeting", "agent": "customer-service", "severity": "low"}
    )
    assert second["ref"] == "INC-2" and second["findings_count"] == 0
    _expect(409, reviewer_api.post, f"/incidents/{second['id']}/findings", {"finding_ids": [joined]})
    reviewer_api.request("DELETE", f"/incidents/{made['id']}/findings/{joined}")
    moved = reviewer_api.post(f"/incidents/{second['id']}/findings", {"finding_ids": [joined]})
    assert moved["findings_count"] == 1 and moved["severity"] == "medium"  # raised by the finding
    kinds = [e["kind"] for e in api.get(f"/incidents/{second['id']}")["events"]]
    assert kinds == ["opened", "finding_added", "severity_changed"]
    assert "finding_removed" in [e["kind"] for e in api.get(f"/incidents/{made['id']}")["events"]]
    assert api.get("/incidents", params={"agent": "customer-service"})["items"][0]["ref"] == "INC-2"


def test_the_same_finding_again_shows_the_incident_it_was_in_before(api, reviewer_api, worker, online):
    """The page of the new incident says what was done the last time, that of the old one that it came
    back, and the alert names it. Another check of the monitor, or another agent, is not the same."""
    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.alerts.senders import lines
    from agentrel_api.modules.monitoring import incidents
    from agentrel_api.modules.monitoring.models import Finding, Incident, Monitor

    monitors = {"customer-service": _monitor(api)["id"]}
    api.post("/agents", {"slug": "billing", "name": "B", "risk_level": "low", "agent_type": "rag"})
    checks = [{"type": "output_not_contains", "any_of": ["x"]}]
    for slug, agent in (("billing-prod", "billing"), ("second", "customer-service")):
        body = {"slug": slug, "name": slug, "agent": agent, "assertions": checks}
        monitors[slug] = api.post("/monitors", body)["id"]

    def incident(key, monitor="customer-service", solved="", cause="", kind="critical_violation"):
        with session_scope() as db:
            m, now = db.get(Monitor, monitors[monitor]), utcnow()
            f = Finding(
                workspace_id=m.workspace_id,
                monitor_id=m.id,
                agent_id=m.agent_id,
                kind=kind,
                key=key,
                title=f"{key} failed",
                severity="high",
                first_seen_at=now,
                last_seen_at=now,
                updated_at=now,
            )
            db.add(f)
            db.flush()
            ref = incidents.ref(incidents.finding_opened(db, f))
        if solved:
            done = {"note": solved, "root_cause": cause, "resolve_findings": True}
            reviewer_api.post(f"/incidents/{ref}/resolve", done)
        return ref

    def related(ref):
        r = api.get(f"/incidents/{ref}")["related"]
        return [[o["ref"] for o in r[side]["items"]] for side in ("before", "after")]

    first = incident("approval_bypass", solved="rolled back", cause="v2 skips the approval")
    assert related(first) == [[], []]
    others = [
        incident("tone", solved="ok"),
        incident("approval_bypass", "second", solved="ok"),
        incident("approval_bypass", kind="failure_rate_regression", solved="ok"),
        incident("approval_bypass", "billing-prod", solved="ok"),
    ]
    again = incident("approval_bypass", solved="fixed for good")
    assert related(again) == [[first], []] and related(first) == [[], [again]]
    assert all(related(o) == [[], []] for o in others)
    (was,) = api.get(f"/incidents/{again}")["related"]["before"]["items"]
    assert was["root_cause"] == "v2 skips the approval" and was["note"] == "rolled back"

    # an assistant that reads it over MCP gets the same
    from agentrel_api.modules.mcp.tools import _same_finding

    (told,) = _same_finding(api.get(f"/incidents/{again}")["related"])
    assert (told["when"], told["ref"], told["root_cause"]) == ("before", first, "v2 skips the approval")
    assert _same_finding(api.get(f"/incidents/{others[0]}")["related"]) == []

    # it keeps coming back: the nearest first, no more than five, and how many there are
    more = [incident("approval_bypass", solved="again") for _ in range(5)]
    live = incident("approval_bypass")
    r = api.get(f"/incidents/{live}")["related"]
    assert [o["ref"] for o in r["before"]["items"]] == more[::-1] and r["before"]["count"] == 7
    assert related(first)[1] == [again, *more[:4]]

    # the alert says so when the incident opens, and only then
    with session_scope() as db:
        i = db.scalar(select(Incident).where(Incident.number == int(live[4:])))
        sent = incidents.payload(db, i)
    told = "Happened before: " + ", ".join(more[::-1]) + " and 2 more"
    assert told in lines({**sent, "event": "incident.opened"})
    assert told not in lines({**sent, "event": "incident.resolved"})

    # a finding that a person takes out of an incident no longer links it
    (f,) = api.get(f"/incidents/{first}")["findings"]
    with session_scope() as db:
        db.get(Finding, f["id"]).incident_id = None
    assert related(first) == [[], []] and api.get(f"/incidents/{live}")["related"]["before"]["count"] == 6
