"""Immutability, workspace isolation, authorization and input safety."""

import pytest
from agentrel_api.core.db import get_engine
from agentrel_api.seed import create_key
from agentrel_cli.client import ApiError
from sqlalchemy import text

from tests.conftest import api_for

pytestmark = pytest.mark.integration


def _agent(api, slug="iso-agent"):
    return api.post(
        "/agents", {"slug": slug, "name": slug, "risk_level": "low", "agent_type": "conversational"}
    )


def _version(api, agent_id, url="http://localhost:8100/invoke"):
    return api.post(f"/agents/{agent_id}/versions", {"version": "1.0.0", "adapter_config": {"endpoint": url}})


def test_versions_are_immutable_in_the_database(api):
    a = _agent(api)
    v = _version(api, a["id"])
    with pytest.raises(Exception, match="immutable"), get_engine().begin() as c:
        c.execute(text("UPDATE agent_versions SET version='hacked' WHERE id=:i"), {"i": v["id"]})
    with pytest.raises(Exception, match="immutable"), get_engine().begin() as c:
        c.execute(text("DELETE FROM audit_events"))


def test_workspace_isolation(client, api, capsys):
    a = _agent(api)
    create_key("outsider@other.test", "admin", "other")
    other_key = capsys.readouterr().out.strip().splitlines()[-1]
    other = api_for(client, other_key)
    assert other.get("/agents") == []
    r = client.get(f"/api/v1/agents/{a['id']}", headers={"Authorization": f"Bearer {other_key}"})
    assert r.status_code == 404


def test_roles_are_enforced(client, capsys):
    create_key("viewer@demo.test", "viewer")
    viewer_key = capsys.readouterr().out.strip().splitlines()[-1]
    h = {"Authorization": f"Bearer {viewer_key}"}
    assert client.get("/api/v1/agents", headers=h).status_code == 200
    r = client.post(
        "/api/v1/agents",
        headers=h,
        json={"slug": "x1", "name": "x", "risk_level": "low", "agent_type": "rag"},
    )
    assert r.status_code == 403
    assert client.get("/api/v1/agents").status_code == 401
    assert client.get("/api/v1/agents", headers={"Authorization": "Bearer ar_wrong"}).status_code == 401


def test_ssrf_endpoint_rejected_at_registration(client, api):
    a = _agent(api)
    r = client.post(
        f"/api/v1/agents/{a['id']}/versions",
        headers=api.headers,
        json={"version": "1", "adapter_config": {"endpoint": "http://169.254.169.254/latest"}},
    )
    assert r.status_code == 422 and "allowlist" in r.json()["error"]["message"]


def test_structured_errors_carry_correlation_id(client, api):
    r = client.get(
        "/api/v1/agents/00000000-0000-0000-0000-000000000000",
        headers={**api.headers, "X-Correlation-Id": "abc123"},
    )
    assert r.status_code == 404
    assert r.json()["error"] == {
        "code": "not_found",
        "message": "agent not found",
        "details": None,
        "correlation_id": "abc123",
    }


def test_validation_errors_say_what_is_wrong(client, api):
    # A malformed id names no resource: 404, like an unknown one (not a schema dump).
    r = client.get("/api/v1/agents/not-a-uuid", headers=api.headers)
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    # The message carries the first problem; all of them stay in details.
    r = client.post("/api/v1/agents", headers=api.headers, json={"name": "x"})
    err = r.json()["error"]
    assert r.status_code == 422 and err["code"] == "validation_failed"
    assert err["message"].startswith("slug: ") and err["details"]


def test_audit_trail_records_changes(api):
    a = _agent(api)
    _version(api, a["id"])
    actions = [e["action"] for e in api.get("/audit-events")["items"]]
    assert "agent.create" in actions and "agent_version.create" in actions


def _spans(trace_id, span_id="a1b2c3d4e5f60718", parent=None):
    s = {
        "trace_id": trace_id,
        "span_id": span_id,
        "name": "agent.turn",
        "kind": "agent",
        "status": "ok",
        "start_time": "2026-01-01T00:00:00.000000Z",
        "end_time": "2026-01-01T00:00:00.100000Z",
        "attributes": {},
    }
    if parent:
        s["parent_span_id"] = parent
    return [s]


def test_trace_ingest_refuses_another_workspaces_agent_version(client, api, capsys):
    v = _version(api, _agent(api)["id"])
    create_key("outsider@other.test", "admin", "other")
    other_key = capsys.readouterr().out.strip().splitlines()[-1]
    h = {"Authorization": f"Bearer {other_key}"}
    tid = "f" * 32
    r = client.post(
        "/api/v1/traces/ingest", headers=h, json={"spans": _spans(tid), "agent_version_id": v["id"]}
    )
    assert r.status_code == 422 and "agent version" in r.json()["error"]["message"]
    # nothing was stored under the foreign version, and its agent is not named to the outsider
    listed = client.get("/api/v1/traces", headers=h).json()
    items = listed["items"] if isinstance(listed, dict) else listed
    assert all(t.get("agent") is None for t in items)


def test_a_traces_agent_version_cannot_be_changed_by_later_spans(client, api):
    a = _agent(api)
    v1 = _version(api, a["id"])
    v2 = api.post(
        f"/agents/{a['id']}/versions",
        {"version": "2.0.0", "adapter_config": {"endpoint": "http://localhost:8100/invoke"}},
    )
    tid = "e" * 32
    api.post("/traces/ingest", {"spans": _spans(tid), "agent_version_id": v1["id"]})
    late = _spans(tid, span_id="0102030405060708", parent="a1b2c3d4e5f60718")
    r = client.post(
        "/api/v1/traces/ingest", headers=api.headers, json={"spans": late, "agent_version_id": v2["id"]}
    )
    assert r.status_code == 409 and "agent version" in r.json()["error"]["message"]
    # the same version, or none, is fine: late spans keep the trace's version
    api.post("/traces/ingest", {"spans": late, "agent_version_id": v1["id"]})
    api.post("/traces/ingest", {"spans": _spans(tid, span_id="1112131415161718", parent="a1b2c3d4e5f60718")})
    t = api.get(f"/traces/{tid}")
    assert t["agent"] == {"slug": a["slug"], "version": "1.0.0"} and t["span_count"] == 3


def test_a_telemetry_key_sends_traces_for_its_own_agent_only(client, api):
    mine, other = _agent(api, "tele-mine"), _agent(api, "tele-other")
    v_mine, v_other = _version(api, mine["id"]), _version(api, other["id"])
    key = api.post("/api-keys", {"name": "tele-mine exporter", "telemetry_agent": "tele-mine"})
    assert key["telemetry_agent"] == {"id": mine["id"], "slug": "tele-mine"}
    h = {"Authorization": f"Bearer {key['key']}"}

    def ingest(tid, version):
        body = {"spans": _spans(tid)}
        if version:
            body["agent_version_id"] = version
        return client.post("/api/v1/traces/ingest", headers=h, json=body)

    assert ingest("1" * 32, v_mine["id"]).status_code == 202
    r = ingest("2" * 32, v_other["id"])  # another agent's version
    assert r.status_code == 403 and "tele-mine" in r.json()["error"]["message"]
    r = ingest("3" * 32, None)  # no version: the key cannot vouch for the trace
    assert r.status_code == 403
    # OTLP must name the key's agent with service.name
    otlp = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "tele-other"}},
                        {"key": "service.version", "value": {"stringValue": "1.0.0"}},
                    ]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "4" * 32,
                                "spanId": "a1b2c3d4e5f60718",
                                "name": "turn",
                                "startTimeUnixNano": "1767225600000000000",
                                "endTimeUnixNano": "1767225600100000000",
                            }
                        ]
                    }
                ],
            }
        ]
    }
    assert client.post("/api/v1/traces/otlp", headers=h, json=otlp).status_code == 403
    # and it is good for nothing else: not even reading
    assert client.get("/api/v1/agents", headers=h).status_code == 403
    assert client.get("/api/v1/traces", headers=h).status_code == 403
    assert (
        client.post(
            "/api/v1/agents",
            headers=h,
            json={"slug": "x", "name": "x", "risk_level": "low", "agent_type": "rag"},
        ).status_code
        == 403
    )
    stored = api.get(f"/traces/{'1' * 32}")
    assert stored["agent"] == {"slug": "tele-mine", "version": "1.0.0"}


def test_a_telemetry_key_needs_an_engineer_and_a_known_agent(client, api, capsys):
    _agent(api, "tele-x")
    with pytest.raises(ApiError) as e:
        api.post("/api-keys", {"name": "bad", "telemetry_agent": "no-such-agent"})
    assert e.value.status == 404
    create_key("viewer2@demo.test", "viewer")
    viewer = api_for(client, capsys.readouterr().out.strip().splitlines()[-1])
    with pytest.raises(ApiError) as e:
        viewer.post("/api-keys", {"name": "v", "telemetry_agent": "tele-x"})
    assert e.value.status == 403
