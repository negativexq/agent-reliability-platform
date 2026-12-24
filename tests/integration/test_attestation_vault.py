"""ADR-0042: release decisions and the audit log signed with a key that stays in a vault."""

import pytest
from agentrel_api.core.config import get_settings
from agentrel_guardrails import vault as v
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.integration.test_release_withdrawal import _verify, _withdraw, go_live
from tests.integration.test_test_approval import _refused, deploy_env, shop  # noqa: F401 - fixtures
from tests.support.vault import FakeVault
from tests.unit.test_vault_signer import own_ca

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def vault(monkeypatch):
    fake = FakeVault()
    s = get_settings()
    monkeypatch.setattr(v.time, "sleep", lambda _: None)
    for name, value in {
        "attestation_key": None,
        "attestation_key_id": "vault-key",
        "attestation_vault_url": fake.url,
        "attestation_vault_key": "gw",
        "attestation_vault_token": fake.token,
    }.items():
        monkeypatch.setattr(s, name, value)
    yield fake
    fake.stop()


@pytest.fixture
def live(api, worker, shop, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "attestation_key", None)  # `shop` signs with one of its own
    return go_live(api, worker, shop)


def test_a_decision_signed_in_the_vault_verifies_with_the_public_key(api, live, tmp_path):
    code, output = _verify(tmp_path, api, live["envelope"])
    assert code == 0, output
    assert live["envelope"]["signatures"][0]["keyid"] == "vault-key"


def test_taking_a_release_back_does_not_wait_for_the_vault(
    api,
    reviewer_api,
    live,
    vault,
    tmp_path,
):
    vault.fail = [503] * 3
    out = _withdraw(reviewer_api, live["release"])
    assert out["decision"]["decision"] == "BLOCK" and out["decision"]["attestation"] is None
    vault.fail = [503] * 3
    assert "cannot be reached" in _refused(503, api.get, "/attestation-withdrawals")
    # the vault is back: the signed list takes the signed decision outside back
    code, output = _verify(tmp_path, api, live["envelope"])
    assert code == 1 and "withdrawn" in output, output


def test_the_audit_log_is_readable_without_the_vault_and_signed_with_it(api, vault):
    api.post("/agents", {"slug": "shop", "name": "shop", "risk_level": "low", "agent_type": "rag"})
    vault.fail = [403]
    assert api.get("/audit-chain")["signing"] is True
    assert "cannot be reached" in _refused(503, api.post, "/audit-chain/checkpoints")
    signed = api.post("/audit-chain/checkpoints")
    assert signed["signatures"][0]["keyid"] == "vault-key"
    assert api.get("/audit-chain/verify")["status"] == "intact"


def test_a_vault_with_a_certificate_of_ones_own_ca(api, monkeypatch, tmp_path):
    ca, server = own_ca(tmp_path)
    fake = FakeVault(tls=server)
    monkeypatch.setattr(get_settings(), "attestation_vault_url", fake.url)
    monkeypatch.setattr(get_settings(), "attestation_vault_token", fake.token)
    try:
        _refused(503, api.get, "/attestation-keys")
        monkeypatch.setattr(get_settings(), "attestation_vault_ca_file", str(ca))
        assert "vault-key" in str(api.get("/attestation-keys"))
    finally:
        fake.stop()


def test_a_setup_that_cannot_be_right_says_so(api, monkeypatch, vault):
    vault.meta = {"exportable": True}
    assert "can give this key out" in _refused(422, api.get, "/attestation-keys")
    vault.meta = {}
    vault.keys[1] = Ed25519PrivateKey.generate()
    monkeypatch.setattr(get_settings(), "attestation_key", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")
    assert "not both" in _refused(422, api.get, "/attestation-keys")
