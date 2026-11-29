"""GET /workspace: identity, usage counts and enforced limits of the caller's workspace."""

from agentrel_api.core.config import get_settings


def test_workspace_summary_for_admin(api):
    ws = api.get("/workspace")
    assert ws["id"] == api.get("/me")["workspace_id"]
    assert ws["slug"] and ws["name"]

    usage = ws["usage"]
    assert usage["members"] == len(api.get("/members"))
    active = [k for k in api.get("/api-keys") if k["revoked_at"] is None]
    assert usage["active_api_keys"] == len(active)
    for key in ("agents", "datasets", "test_suites", "evaluation_runs", "releases"):
        assert isinstance(usage[key], int) and usage[key] >= 0

    s = get_settings()
    limits = {lim["key"]: lim for lim in ws["limits"]}
    assert limits["max_executions_per_run"]["value"] == s.max_executions_per_run
    assert limits["max_request_bytes"]["unit"] == "bytes"
    assert all(lim["label"] and lim["description"] for lim in ws["limits"])

    assert ws["allowed_agent_hosts"] == s.allowed_hosts
    assert ws["allowed_model_hosts"] == s.model_hosts


def test_workspace_hides_host_allowlists_from_non_admins(reviewer_api):
    ws = reviewer_api.get("/workspace")
    assert "limits" in ws and "usage" in ws
    assert "allowed_agent_hosts" not in ws
    assert "allowed_model_hosts" not in ws


def test_workspace_counts_new_agents(api):
    before = api.get("/workspace")["usage"]["agents"]
    api.post(
        "/agents",
        {"slug": "ws-count-agent", "name": "Counted", "risk_level": "low", "agent_type": "conversational"},
    )
    assert api.get("/workspace")["usage"]["agents"] == before + 1
