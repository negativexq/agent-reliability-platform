"""An agent's headers go to its host, so an agent cannot name a secret that is there for something else."""

import pytest
from agentrel_api.core.config import get_settings
from agentrel_api.modules.integrations.http_adapter import AdapterError, resolve_secret_headers
from agentrel_cli.client import ApiError

pytestmark = pytest.mark.integration


def _version(api, name, version):
    agent = next(iter(api.get("/agents")), None) or api.post(
        "/agents", {"slug": "secrets", "name": "secrets", "risk_level": "low", "agent_type": "rag"}
    )
    headers = {"Authorization": f"secret:{name}"}
    config = {"type": "http", "endpoint": "http://localhost:1/x", "headers": headers}
    return api.post(f"/agents/{agent['id']}/versions", {"version": version, "adapter_config": config})


def _refused(api, name):
    with pytest.raises(ApiError) as exc:
        _version(api, name, "9.0.0")
    assert exc.value.status == 422
    return str(exc.value)


def test_secrets_of_providers_and_channels_are_not_for_agents(api, monkeypatch):
    provider = {"slug": "pp", "name": "p", "base_url": "http://localhost:11434/v1", "default_model": "m"}
    api.post("/model-providers", {**provider, "api_key_ref": "secret:PROVIDER_KEY"})
    config = {"url_ref": "secret:SLACK_OPS"}
    api.post("/alert-channels", {"slug": "ops", "name": "ops", "kind": "slack", "config": config})
    assert "secret:PROVIDER_KEY belongs to" in _refused(api, "PROVIDER_KEY")
    assert "secret:SLACK_OPS belongs to" in _refused(api, "SLACK_OPS")
    _version(api, "AGENT_TOKEN", "1.0.0")

    monkeypatch.setattr(get_settings(), "agent_secrets", "AGENT_TOKEN")
    monkeypatch.setenv("AGENTREL_SECRET_AGENT_TOKEN", "t")
    monkeypatch.setenv("AGENTREL_SECRET_SIGNING", "s")
    _version(api, "AGENT_TOKEN", "1.0.1")
    assert "AGENTREL_AGENT_SECRETS" in _refused(api, "SIGNING")
    assert resolve_secret_headers({"Authorization": "secret:AGENT_TOKEN"}) == {"Authorization": "t"}
    with pytest.raises(AdapterError, match="AGENTREL_AGENT_SECRETS"):  # a version from before the list
        resolve_secret_headers({"Authorization": "secret:SIGNING"})
