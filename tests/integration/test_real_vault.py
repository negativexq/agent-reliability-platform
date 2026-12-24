"""ADR-0042 against a real OpenBao (or Vault): what the stand-in in tests/support/vault.py can only claim.

Runs when AGENTREL_TEST_VAULT_URL and AGENTREL_TEST_VAULT_TOKEN are set, as in CI. Here:

    docker run --rm -p 127.0.0.1:8200:8200 -e BAO_DEV_ROOT_TOKEN_ID=only-here openbao/openbao:2.7.4
"""

import asyncio
import json
import os
import urllib.request
import uuid

import pytest
from agentrel_api.core.config import get_settings
from agentrel_guardrails import receipts as rc
from agentrel_guardrails.vault import SignerUnavailable, VaultSigner

from tests.unit.test_gateway import call, reset, run
from tests.unit.test_gateway_mcp import env, helpdesk, make  # noqa: F401 - fixtures

URL, ROOT = os.environ.get("AGENTREL_TEST_VAULT_URL"), os.environ.get("AGENTREL_TEST_VAULT_TOKEN")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(not (URL and ROOT), reason="no vault to ask")]


def ask(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{URL}/v1/{path}", data, {"X-Vault-Token": ROOT or ""}, method=method)
    with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - the address of the test's own vault
        return json.loads(r.read() or b"{}")


class Key:
    """A key of its own for each test, and a token that may do what the guide says and nothing else."""

    def __init__(self, **options) -> None:
        self.mount = f"t-{uuid.uuid4().hex[:12]}"
        ask("POST", f"sys/mounts/{self.mount}", {"type": "transit"})
        ask("POST", f"{self.mount}/keys/gw", {"type": "ed25519", **options})
        rules = (("keys", "read"), ("sign", "update"))
        policy = "\n".join(f'path "{self.mount}/{p}/gw" {{ capabilities = ["{c}"] }}' for p, c in rules)
        ask("PUT", f"sys/policies/acl/{self.mount}", {"policy": policy})
        made = ask("POST", "auth/token/create", {"policies": [self.mount], "no_default_policy": True})
        self.token = made["auth"]["client_token"]

    def signer(self, **kw) -> VaultSigner:
        return VaultSigner(str(URL), "gw", token=self.token, mount=self.mount, allow_http=True, **kw)

    def set(self, **options) -> None:
        ask("POST", f"{self.mount}/keys/gw/config", options)


@pytest.fixture
def key():
    made = []

    def make_key(**options) -> Key:
        made.append(Key(**options))
        return made[-1]

    yield make_key
    for k in made:
        ask("DELETE", f"sys/mounts/{k.mount}")
        ask("DELETE", f"sys/policies/acl/{k.mount}")


def test_it_signs_with_the_rights_the_guide_names(key):
    s = key().signer()
    for data in (b"", b"receipt", b"x" * 200_000):
        s.public_key().verify(s.sign(data), data)


@pytest.mark.parametrize(
    ("options", "said"),
    [
        ({"type": "aes256-gcm96"}, "need ed25519"),
        ({"type": "ecdsa-p256"}, "need ed25519"),
        ({"exportable": True}, "can give this key out"),
        ({"allow_plaintext_backup": True}, "can give this key out"),
        ({"derived": True}, "no single public key"),
    ],
)
def test_a_key_that_cannot_be_the_one_is_refused(key, options, said):
    with pytest.raises(ValueError, match=said):
        key(**options).signer()


def test_a_rotated_key_signs_with_its_old_version_until_that_is_retired(key):
    k = key()
    s = k.signer()
    ask("POST", f"{k.mount}/keys/gw/rotate", {})
    s.public_key().verify(s.sign(b"receipt"), b"receipt")
    assert rc.public_key_b64(k.signer(key_version=2)) != rc.public_key_b64(s)
    with pytest.raises(ValueError, match="no version 3"):
        k.signer(key_version=3)
    for limit, none in (("min_encryption_version", 0), ("min_decryption_version", 1)):
        k.set(**{limit: 2})
        with pytest.raises(SignerUnavailable):
            s.sign(b"receipt")
        with pytest.raises(ValueError, match="version 1 of the vault's key is retired"):
            k.signer()
        k.set(**{limit: none})
    s.sign(b"receipt")


def test_a_token_taken_back_signs_no_more(key):
    k = key()
    s = k.signer()
    ask("POST", "auth/token/revoke", {"token": k.token})
    with pytest.raises(SignerUnavailable, match="refused .403."):
        s.sign(b"receipt")


@run
async def test_a_gateway_signs_its_receipts_there(env, key, monkeypatch):  # noqa: F811
    k = key()
    monkeypatch.setenv("VAULT_TOKEN", k.token)
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-end-users")
    at = {"url": URL, "key": "gw", "mount": k.mount, "token": "env:VAULT_TOKEN", "allow_http": True}
    signing = {"key_id": "cs-gateway/1", "custody": "kms", "vault": at}
    gw = make(env, signing=signing, user_key="env:CS_USER_KEY")[0]
    await reset("real-1")
    got = await asyncio.gather(*(call(gw, "real-1", "get_session") for _ in range(12)))
    assert [a.status for a in got] == [200] * 12
    public = {"cs-gateway/1": k.signer().public_key()}
    calls = [rc.open_envelope(r.envelope, public).payload for r in gw.spool.pending(1000)[0]]
    assert [p["seq"] for p in calls if "tool" in p] == list(range(1, 13))


def test_the_platform_signs_the_audit_log_there(api, key, monkeypatch):
    k = key()
    for name, value in {
        "attestation_key": None,
        "attestation_key_id": "real-vault",
        "attestation_vault_url": URL,
        "attestation_vault_key": "gw",
        "attestation_vault_mount": k.mount,
        "attestation_vault_token": k.token,
    }.items():
        monkeypatch.setattr(get_settings(), name, value)
    api.post("/agents", {"slug": "shop", "name": "shop", "risk_level": "low", "agent_type": "rag"})
    assert api.post("/audit-chain/checkpoints")["signatures"][0]["keyid"] == "real-vault"
    assert api.get("/audit-chain/verify")["status"] == "intact"
