"""Capability tokens the gateway signs (ADR-0045): a backend with the public key checks them and cannot make
one, and `GatewayTokens` is all a backend needs."""

import base64
import json
import threading

import pytest
from agentrel_gateway.config import ConfigError, load_config
from agentrel_gateway.service import write_signing_key
from agentrel_guardrails import receipts as rc
from agentrel_guardrails import tokens
from agentrel_guardrails.tokens import GatewayTokens, TokenError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.support.waits import WAIT_S
from tests.unit.test_gateway import CONFIG, env, make, receipts, reset, run, verify_and_refund  # noqa: F401

ARGS = {"order_id": "ORD-1", "amount": 10}
CALL = {"tool": "execute_refund", "args": ARGS, "session": "s1"}
KEY = Ed25519PrivateKey.generate()
PUBLIC = rc.public_key_b64(KEY)


def refused(backend: GatewayTokens, token, **other) -> str:
    with pytest.raises(TokenError) as exc:
        backend.check(token, **{**CALL, **other})
    return exc.value.code


def test_a_backend_with_the_public_key_takes_a_token_once_and_for_that_call_only():
    now = [1_000.0]
    backend = GatewayTokens([PUBLIC], clock=lambda: now[0])
    t = tokens.issue(KEY, **CALL, approval_id="APR-1", now=now[0])
    assert refused(backend, t, session="s2") == "wrong_scope"
    assert refused(backend, t, tool="cancel_order") == "wrong_scope"
    assert refused(backend, t, args={**ARGS, "amount": 11}) == "args_mismatch"
    assert backend.check(t, **CALL)["approval_id"] == "APR-1"  # the refusals did not use it up
    assert refused(backend, t) == "replayed"
    assert refused(backend, None) == "missing"
    now[0] += 61
    assert refused(backend, t) == "expired"


def test_only_the_gateways_key_makes_a_token():
    backend = GatewayTokens([PUBLIC])
    head, body, sig = tokens.issue(KEY, **CALL).split(".")
    dearer = json.loads(base64.urlsafe_b64decode(body + "=="))
    dearer["args"] = tokens.args_digest({**ARGS, "amount": 9_999})
    changed = base64.urlsafe_b64encode(json.dumps(dearer).encode()).decode().rstrip("=")
    for forged in (
        tokens.issue(Ed25519PrivateKey.generate(), **CALL),
        f"{head}.{changed}.{sig}",
        f"{head}.{body}.not base64 é",
        # what the backend knows, the public key, taken for a shared secret
        tokens.issue(PUBLIC.encode(), **CALL),
        tokens.issue(base64.b64decode(PUBLIC), **CALL),
        tokens.issue(PUBLIC.encode(), **CALL).replace("v1.", "v2."),
        f"v1.{body}.{sig}",
        # the key's signature over the same words, made for something else
        f"{head}.{body}.{base64.urlsafe_b64encode(KEY.sign(f'{head}.{body}'.encode())).decode()}",
    ):
        assert refused(backend, forged) in ("bad_signature", "malformed"), forged


def test_a_key_is_replaced_without_a_gap():
    new = Ed25519PrivateKey.generate()
    both = GatewayTokens([rc.public_key_b64(new), PUBLIC])
    both.check(tokens.issue(KEY, **CALL), **CALL)
    both.check(tokens.issue(new, **CALL), **CALL)
    assert refused(GatewayTokens([rc.public_key_b64(new)]), tokens.issue(KEY, **CALL)) == "bad_signature"
    for none in ([], PUBLIC):
        with pytest.raises(ValueError, match="list"):
            GatewayTokens(none)


def test_threads_with_one_token_get_one_call_and_what_expired_is_forgotten():
    now = [1_000.0]
    backend = GatewayTokens([PUBLIC], clock=lambda: now[0])
    t, took, gate = tokens.issue(KEY, **CALL, now=now[0]), [], threading.Barrier(16, timeout=WAIT_S)

    def one() -> None:
        gate.wait()
        try:
            took.append(backend.check(t, **CALL)["nonce"])
        except TokenError as exc:
            assert exc.code == "replayed"

    threads = [threading.Thread(target=one) for _ in range(16)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert len(took) == 1
    for _ in range(50):
        backend.check(tokens.issue(KEY, **CALL, now=now[0]), **CALL)
    now[0] += 61
    backend.check(tokens.issue(KEY, **CALL, now=now[0]), **CALL)
    assert len(backend._used) == 1


def test_processes_that_share_a_store_take_a_token_once():
    seen: set[str] = set()

    def first_use(nonce: str, expires_at: int) -> bool:
        new = nonce not in seen
        seen.add(nonce)
        return new

    a, b = (GatewayTokens([PUBLIC], first_use=first_use) for _ in range(2))
    t = tokens.issue(KEY, **CALL)
    a.check(t, **CALL)
    assert refused(b, t) == "replayed"


@run
async def test_a_strict_backend_with_the_public_key_takes_the_gateways_calls(env, monkeypatch):  # noqa: F811
    public = write_signing_key(env["dir"] / "tokens.key")
    signed = {"token_key": None, "token_key_file": str(env["dir"] / "tokens.key")}
    gw, backend = make(env, **signed)
    monkeypatch.delenv("CS_GATEWAY_TOKEN_KEY")  # the backend holds nothing a token can be made with
    monkeypatch.setenv("CS_GATEWAY_TOKEN_PUBLIC_KEY", public)
    await reset("gw-tok1")
    ans = await verify_and_refund(gw, "gw-tok1")
    assert ans.status == 200, ans.body
    sent = backend.requests[-1].headers["x-gateway-token"]
    assert sent.startswith("v2.") and receipts(gw)[-1].payload["token_nonce"]

    monkeypatch.setenv("CS_GATEWAY_TOKEN_PUBLIC_KEY", rc.public_key_b64(Ed25519PrivateKey.generate()))
    await reset("gw-tok2")
    assert (await verify_and_refund(gw, "gw-tok2")).status == 403


def test_one_kind_of_key_is_configured(env):  # noqa: F811
    with pytest.raises(ConfigError, match="not both"):
        load_config(CONFIG, {"token_key_file": "tokens.key"})
