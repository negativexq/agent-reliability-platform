"""Removing agents: delete one that never got a version, archive one that has versions."""

import pytest
from agentrel_cli.client import ApiError

pytestmark = pytest.mark.integration


def _agent(api, slug):
    return api.post(
        "/agents", {"slug": slug, "name": slug, "risk_level": "low", "agent_type": "conversational"}
    )


def test_agent_without_versions_can_be_deleted(api):
    a = _agent(api, "rm-empty-agent")
    assert api.request("DELETE", f"/agents/{a['id']}") == ""
    assert all(x["slug"] != "rm-empty-agent" for x in api.get("/agents"))
    events = api.get("/audit-events?resource_type=agent&limit=50")["items"]
    assert any(e["action"] == "agent.delete" and e["resource_id"] == a["id"] for e in events)


def test_agent_with_versions_is_archived_not_deleted(api, reviewer_api):
    a = _agent(api, "rm-versioned-agent")
    av = api.post(
        f"/agents/{a['id']}/versions",
        {"version": "1.0.0", "adapter_config": {"endpoint": "http://localhost:8100/invoke"}},
    )

    with pytest.raises(ApiError) as exc:
        api.request("DELETE", f"/agents/{a['id']}")
    assert exc.value.status == 409 and "Archive it instead" in str(exc.value.body)

    with pytest.raises(ApiError) as denied:
        reviewer_api.post(f"/agents/{a['id']}/archive")
    assert denied.value.status == 403

    before = api.get("/workspace")["usage"]["agents"]
    assert api.post(f"/agents/{a['id']}/archive")["archived_at"]
    assert all(x["slug"] != "rm-versioned-agent" for x in api.get("/agents"))
    assert [x["slug"] for x in api.get("/agents?archived=true")] == ["rm-versioned-agent"]
    assert api.get(f"/agents/{a['id']}")["version_count"] == 1  # history stays readable
    assert api.get("/workspace")["usage"]["agents"] == before - 1

    # An archived agent takes no new work until it is restored.
    suite = api.post("/test-suites", {"slug": "archived-agent-suite", "name": "s"})
    attempts = [
        (
            f"/agents/{a['id']}/versions",
            {"version": "1.0.1", "adapter_config": {"endpoint": "http://localhost:8100/invoke"}},
        ),
        ("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite["id"]}),
    ]
    for path, body in attempts:
        with pytest.raises(ApiError) as refused:
            api.post(path, body)
        assert refused.value.status == 409 and "restore it" in str(refused.value.body)

    assert api.post(f"/agents/{a['id']}/restore")["archived_at"] is None
    assert any(x["slug"] == "rm-versioned-agent" for x in api.get("/agents"))
    actions = {
        e["action"]
        for e in api.get("/audit-events?resource_type=agent&limit=50")["items"]
        if e["resource_id"] == a["id"]
    }
    assert {"agent.archive", "agent.restore"} <= actions


def test_agent_metadata_edit_is_audited_and_lowering_risk_needs_admin(api, reviewer_api):
    a = _agent(api, "edit-meta-agent")
    path = f"/agents/{a['id']}"
    out = reviewer_api.request("PATCH", path, json={"owner": "ops", "team": "Payments", "risk_level": "high"})
    assert (out["owner"], out["team"], out["risk_level"]) == ("ops", "Payments", "high")

    # The risk level picks the release policy: only an admin may lower it.
    with pytest.raises(ApiError) as exc:
        reviewer_api.request("PATCH", path, json={"risk_level": "low"})
    assert exc.value.status == 403
    assert api.request("PATCH", path, json={"risk_level": "medium"})["risk_level"] == "medium"

    # The slug is fixed (versions, releases and deployments refer to it); unknown fields are refused.
    for body in ({"slug": "renamed"}, {"integration_method": "sdk"}):
        with pytest.raises(ApiError) as exc:
            api.request("PATCH", path, json=body)
        assert exc.value.status == 422

    events = api.get("/audit-events?resource_type=agent&limit=50")["items"]
    updates = [e for e in events if e["action"] == "agent.update" and e["resource_id"] == a["id"]]
    assert len(updates) == 2
