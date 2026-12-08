"""Tool receipts (ADR-0021): RFC 8785 argument digests, DSSE envelopes signed with Ed25519, the
per-gateway hash chain and checkpoints. The golden vectors pin the wire format: a change that
breaks them breaks every gateway already deployed."""

import base64
import hashlib
import json
import struct
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from agentrel_guardrails import receipts as r
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

GOLDEN = Path(__file__).parents[1] / "fixtures" / "receipts" / "golden.json"
SEED = bytes(range(32))  # test vector key: never used outside tests
AT = datetime(2026, 12, 5, 9, 30, 0, 125000, tzinfo=UTC)


def _f(bits: str) -> float:
    return struct.unpack(">d", bytes.fromhex(bits))[0]


# RFC 8785 Appendix B: IEEE 754 doubles and their canonical text
NUMBERS = [
    ("0000000000000000", "0"),
    ("8000000000000000", "0"),
    ("0000000000000001", "5e-324"),
    ("8000000000000001", "-5e-324"),
    ("7fefffffffffffff", "1.7976931348623157e+308"),
    ("ffefffffffffffff", "-1.7976931348623157e+308"),
    ("4340000000000000", "9007199254740992"),
    ("c340000000000000", "-9007199254740992"),
    ("4430000000000000", "295147905179352830000"),
    ("44b52d02c7e14af5", "9.999999999999997e+22"),
    ("44b52d02c7e14af6", "1e+23"),
    ("44b52d02c7e14af7", "1.0000000000000001e+23"),
    ("444b1ae4d6e2ef4e", "999999999999999700000"),
    ("444b1ae4d6e2ef4f", "999999999999999900000"),
    ("444b1ae4d6e2ef50", "1e+21"),
    ("3eb0c6f7a0b5ed8c", "9.999999999999997e-7"),
    ("3eb0c6f7a0b5ed8d", "0.000001"),
    ("41b3de4355555553", "333333333.3333332"),
    ("41b3de4355555554", "333333333.33333325"),
    ("41b3de4355555555", "333333333.3333333"),
    ("41b3de4355555556", "333333333.3333334"),
    ("41b3de4355555557", "333333333.33333343"),
    ("becbf647612f3696", "-0.0000033333333333333333"),
    ("43143ff3c1cb0959", "1424953923781206.2"),
]


@pytest.mark.parametrize(("bits", "text"), NUMBERS)
def test_jcs_numbers_follow_rfc_8785(bits, text):
    assert r.jcs(_f(bits)) == text.encode()


def test_jcs_sorts_keys_by_utf16_and_escapes_like_javascript():
    # RFC 8785 §3.2.3: keys sorted by UTF-16 code units, so U+1F600 (D83D DE00) sorts before U+FB33
    value = {
        "€": "Euro",
        "\r": "CR",
        "דּ": "Hebrew",
        "1": "One",
        "\U0001f600": "Smiley",
        "\u0080": "Control",
        "ö": "Latin",
    }
    order = [k for k in json.loads(r.jcs(value))]
    assert order == ["\r", "1", "\u0080", "ö", "€", "\U0001f600", "דּ"]
    assert r.jcs({"a": '\u0007\n"\\é'}) == '{"a":"\\u0007\\n\\"\\\\é"}'.encode()
    assert r.jcs([1, 2.0, True, None, -0.0]) == b"[1,2,true,null,0]"
    assert r.jcs({"b": [], "a": {}}) == b'{"a":{},"b":[]}'


def test_jcs_refuses_what_json_numbers_cannot_carry():
    for bad in (float("nan"), float("inf"), 2**53 + 1, -(2**53) - 1, {1: "non-string key"}, b"bytes"):
        with pytest.raises(r.ReceiptError):
            r.jcs(bad)
    assert r.jcs(2**53) == b"9007199254740992"


def test_args_digest_ignores_key_order_and_int_float_spelling():
    a = r.args_digest({"order_id": "ORD-1", "amount": 150})
    assert a == r.args_digest({"amount": 150.0, "order_id": "ORD-1"})
    assert a.startswith("sha256:") and len(a) == 71
    assert a != r.args_digest({"order_id": "ORD-1", "amount": 151})


def test_pae_matches_the_dsse_specification():
    assert r.pae("http://example.com/HelloWorld", b"hello world") == (
        b"DSSEv1 29 http://example.com/HelloWorld 11 hello world"
    )


def _chain(**kw):
    key = r.private_key_from_seed(SEED)
    return r.ReceiptChain("gw-test", "gw-test/1", key, **kw), key


def _call(**over):
    body = {
        "mode": "enforce",
        "act": {
            "agent_id": "cs-agent",
            "version_id": None,
            "artifact_digest": None,
            "credential_id": "cred-1",
        },
        "sub": {"end_user": None, "tenant": None},
        "context": {
            "execution_id": "exec-1",
            "trace_id": "a" * 32,
            "span_id": "b" * 16,
            "tool_call_id": "call-1",
            "session_id": None,
        },
        "tool": "execute_refund",
        "args_digest": r.args_digest({"order_id": "ORD-1042", "amount": 15000}),
        "args_preview": {"order_id": "ORD-1042", "amount": 15000},
        "policy_digest": "sha256:" + "0" * 64,
        "decision": "ALLOW",
        "reason": "",
        "approval_id": None,
        "token_nonce": None,
        "upstream": {
            "status": 200,
            "latency_ms": 41,
            "result_digest": "sha256:" + "1" * 64,
            "attestation": None,
        },
        "enforced": True,
    }
    body.update(over)
    return body


def test_signed_receipt_opens_with_the_registered_key_only():
    chain, key = _chain()
    env = chain.call(_call(), at=AT)
    keys = {"gw-test/1": key.public_key()}
    opened = r.open_envelope(env, keys)
    assert opened.payload_type == r.RECEIPT_TYPE
    assert opened.payload["seq"] == 1 and opened.payload["prev"] is None
    assert opened.payload["gateway_id"] == "gw-test" and opened.payload["key_id"] == "gw-test/1"
    assert opened.digest == r.envelope_digest(env)

    other = Ed25519PrivateKey.generate().public_key()
    with pytest.raises(r.ReceiptError) as e:
        r.open_envelope(env, {"gw-test/1": other})
    assert e.value.code == "bad_signature"
    with pytest.raises(r.ReceiptError) as e:
        r.open_envelope(env, {})
    assert e.value.code == "unknown_key"


def test_any_change_to_the_signed_bytes_is_refused():
    chain, key = _chain()
    env = chain.call(_call(), at=AT)
    keys = {"gw-test/1": key.public_key()}
    payload = json.loads(base64.b64decode(env["payload"]))
    payload["decision"] = "BLOCK"
    forged = {**env, "payload": base64.b64encode(json.dumps(payload).encode()).decode()}
    with pytest.raises(r.ReceiptError) as e:
        r.open_envelope(forged, keys)
    assert e.value.code == "bad_signature"
    # the payload type is signed too: a receipt cannot be passed off as a checkpoint
    with pytest.raises(r.ReceiptError) as e:
        r.open_envelope({**env, "payloadType": r.CHECKPOINT_TYPE}, keys)
    assert e.value.code == "bad_signature"


def test_envelope_shape_and_payload_parsing_are_strict():
    chain, key = _chain()
    keys = {"gw-test/1": key.public_key()}
    env = chain.call(_call(), at=AT)
    for broken in (
        {**env, "signatures": []},
        {**env, "signatures": env["signatures"] * 2},
        {**env, "payloadType": "application/json"},
        {k: v for k, v in env.items() if k != "payload"},
        {**env, "payload": "not base64!"},
    ):
        with pytest.raises(r.ReceiptError):
            r.open_envelope(broken, keys)

    def signed(raw: bytes) -> dict:
        sig = key.sign(r.pae(r.RECEIPT_TYPE, raw))
        return {
            "payloadType": r.RECEIPT_TYPE,
            "payload": base64.b64encode(raw).decode(),
            "signatures": [{"keyid": "gw-test/1", "sig": base64.b64encode(sig).decode()}],
        }

    # duplicate keys: parsers disagree on which one wins, so a signed payload must not have any.
    # Otherwise valid: Python would keep the last value, another verifier the first.
    valid = base64.b64decode(chain.call(_call(), at=AT)["payload"])
    twice = valid.replace(b'"decision":"ALLOW"', b'"decision":"BLOCK","decision":"ALLOW"')
    assert twice != valid
    with pytest.raises(r.ReceiptError) as e:
        r.open_envelope(signed(twice), keys)
    assert e.value.code == "invalid_payload"
    with pytest.raises(r.ReceiptError) as e:
        r.open_envelope(signed(b'{"a": NaN}'), keys)
    assert e.value.code == "invalid_payload"
    # well signed, but not a receipt
    with pytest.raises(r.ReceiptError) as e:
        r.open_envelope(signed(b'{"v": 1}'), keys)
    assert e.value.code == "invalid_payload"


def test_the_key_id_in_the_payload_must_be_the_one_that_signed():
    chain, key = _chain()
    env = chain.call(_call(), at=AT)
    env["signatures"][0]["keyid"] = "gw-test/2"
    with pytest.raises(r.ReceiptError) as e:
        r.open_envelope(env, {"gw-test/2": key.public_key()})
    assert e.value.code == "key_mismatch"


def test_chain_links_each_receipt_to_the_previous_envelope():
    chain, key = _chain()
    keys = {"gw-test/1": key.public_key()}
    first = r.open_envelope(chain.call(_call(), at=AT), keys)
    second = r.open_envelope(chain.call(_call(decision="BLOCK", reason="limit"), at=AT), keys)
    close = r.open_envelope(chain.close({"execution_id": "exec-1"}, calls=2, at=AT), keys)
    assert [first.payload["seq"], second.payload["seq"], close.payload["seq"]] == [1, 2, 3]
    assert second.payload["prev"] == first.digest and close.payload["prev"] == second.digest
    assert close.payload["kind"] == "close" and close.payload["calls"] == 2
    assert close.payload["last_seq"] == 2

    cp = r.open_envelope(chain.checkpoint(at=AT), keys)
    assert cp.payload_type == r.CHECKPOINT_TYPE
    assert cp.payload["seq"] == 3 and cp.payload["digest"] == close.digest
    assert chain.checkpoint(at=AT) is not None  # a checkpoint does not move the chain
    assert chain.seq == 3


def test_a_chain_resumes_from_its_saved_head_and_survives_rotation():
    chain, key = _chain()
    keys = {"gw-test/1": key.public_key()}
    first = r.open_envelope(chain.call(_call(), at=AT), keys)
    resumed = r.ReceiptChain("gw-test", "gw-test/1", key, seq=chain.seq, prev=chain.prev)
    new_key = Ed25519PrivateKey.generate()
    resumed.rotate("gw-test/2", new_key)
    keys["gw-test/2"] = new_key.public_key()
    second = r.open_envelope(resumed.call(_call(), at=AT), keys)
    assert second.payload["seq"] == 2 and second.payload["prev"] == first.digest
    assert second.key_id == "gw-test/2"


def test_an_empty_chain_checkpoints_seq_zero():
    chain, key = _chain()
    cp = r.open_envelope(chain.checkpoint(at=AT), {"gw-test/1": key.public_key()})
    assert cp.payload["seq"] == 0 and cp.payload["digest"] is None


def test_receipt_rules_beyond_the_signature():
    chain, key = _chain()
    with pytest.raises(r.ReceiptError):
        chain.call(_call(decision="MAYBE"), at=AT)
    with pytest.raises(r.ReceiptError):
        chain.call(_call(mode="audit"), at=AT)
    with pytest.raises(r.ReceiptError):
        chain.call(_call(args_digest="md5:abc"), at=AT)
    with pytest.raises(r.ReceiptError):
        chain.call(_call(), at=datetime(2026, 12, 5, 9, 30))  # a time without a zone
    with pytest.raises(r.ReceiptError):
        chain.call({**_call(), "surprise": 1}, at=AT)
    assert chain.seq == 0  # nothing invalid was signed or counted


def test_public_keys_round_trip_and_are_checked():
    key = r.private_key_from_seed(SEED)
    pub = r.public_key_b64(key)
    assert len(base64.b64decode(pub)) == 32
    r.load_public_key(pub)
    for bad in ("", "AAAA", base64.b64encode(b"x" * 31).decode(), "not base64!"):
        with pytest.raises(r.ReceiptError):
            r.load_public_key(bad)


def _golden_envelopes():
    chain, key = _chain()
    rid = uuid.UUID("00000000-0000-4000-8000-000000000001")
    call = chain.call(_call(), at=AT, receipt_id=rid)
    close = chain.close(
        {"execution_id": "exec-1"},
        calls=1,
        at=AT,
        receipt_id=uuid.UUID("00000000-0000-4000-8000-000000000002"),
    )
    return key, {"call": call, "close": close, "checkpoint": chain.checkpoint(at=AT)}


def test_golden_vectors_are_stable():
    key, envs = _golden_envelopes()
    golden = json.loads(GOLDEN.read_text())
    assert golden["public_key"] == r.public_key_b64(key)
    for name, env in envs.items():
        assert env == golden[name]["envelope"], name
        assert r.envelope_digest(env) == golden[name]["digest"], name


def test_golden_vectors_verify_with_plain_ed25519_and_sha256():
    """An independent reading of the format, without the library: what another language's
    verifier would do."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    golden = json.loads(GOLDEN.read_text())
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(golden["public_key"]))
    prev = None
    for name in ("call", "close"):
        env = golden[name]["envelope"]
        payload = base64.b64decode(env["payload"])
        ptype = env["payloadType"].encode()
        pae = b"DSSEv1 %d %s %d %s" % (len(ptype), ptype, len(payload), payload)
        pub.verify(base64.b64decode(env["signatures"][0]["sig"]), pae)
        digest = "sha256:" + hashlib.sha256(pae).hexdigest()
        assert digest == golden[name]["digest"]
        assert json.loads(payload)["prev"] == prev
        prev = digest
    assert json.loads(base64.b64decode(golden["checkpoint"]["envelope"]["payload"]))["digest"] == prev


def test_a_reconcile_receipt_names_the_call_and_one_of_two_outcomes():
    key = r.private_key_from_seed(bytes(32))
    chain = r.ReceiptChain("gw", "gw/1", key)
    body = {
        "context": {"trace_id": "a" * 32},
        "tool": "execute_refund",
        "reconciles": "11111111-2222-4333-8444-555555555555",
        "outcome": "committed",
        "lookup": {"tool": "find_refund", "status": 200, "result_digest": "sha256:" + "0" * 64},
    }
    opened = r.open_envelope(chain.reconcile(body), {"gw/1": key.public_key()})
    assert isinstance(opened.model, r.ReconcileReceipt) and opened.model.outcome == "committed"
    for bad in ({"outcome": "maybe"}, {"reconciles": "not-a-uuid"}, {"lookup": {}}):
        with pytest.raises(r.ReceiptError, match="invalid|outcome|reconciles|lookup"):
            chain.reconcile({**body, **bad})
    assert chain.seq == 1  # nothing invalid is signed or counted


def test_a_close_after_a_crash_says_so_and_nothing_else():
    key = r.private_key_from_seed(bytes(32))
    chain = r.ReceiptChain("gw", "gw/1", key)
    keys = {"gw/1": key.public_key()}
    crashed = r.open_envelope(chain.close({"session_id": "s-1"}, calls=1, reason="crashed"), keys)
    assert isinstance(crashed.model, r.CloseReceipt) and crashed.model.reason == "crashed"
    plain = r.open_envelope(chain.close({"session_id": "s-1"}, calls=0), keys)
    assert plain.model.reason is None and "reason" not in plain.payload  # older receipts unchanged
    with pytest.raises(r.ReceiptError, match="invalid|reason"):
        chain.close({"session_id": "s-1"}, calls=0, reason="tired")
    assert chain.seq == 2
