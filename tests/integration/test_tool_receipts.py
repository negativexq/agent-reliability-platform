"""Tool gateways and their signed receipts (ADR-0021, stage 1): registration with public keys,
the gateway-scoped key, `POST /tool-receipts`, the chain and checkpoints, revocation, and
immutable storage. The gateway side is simulated with the receipt library itself."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from agentrel_cli.client import ApiError
from agentrel_guardrails import receipts as r
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import text

from tests.conftest import REVIEWER, api_for

pytestmark = pytest.mark.integration


def _agent(api, slug="pay-agent"):
    return api.post(
        "/agents", {"slug": slug, "name": slug, "risk_level": "high", "agent_type": "tool_calling"}
    )


def _key_in(key, key_id="gw-pay/1", custody="file"):
    return {"key_id": key_id, "public_key": r.public_key_b64(key), "custody": custody}


def _register(api, name="gw-pay", agent="pay-agent", key=None, key_id="gw-pay/1"):
    key = key or Ed25519PrivateKey.generate()
    body = api.post("/gateways", {"name": name, "agent": agent, "keys": [_key_in(key, key_id)]})
    return body, key


def _call(agent="pay-agent", **over):
    body = {
        "mode": "enforce",
        "act": {"agent_id": agent, "credential_id": "cred-1"},
        "context": {"execution_id": "exec-1", "trace_id": "a" * 32, "tool_call_id": "call-1"},
        "tool": "execute_refund",
        "args_digest": r.args_digest({"order_id": "ORD-1", "amount": 100}),
        "args_preview": {"order_id": "ORD-1", "amount": 100},
        "policy_digest": "sha256:" + "0" * 64,
        "decision": "ALLOW",
        "upstream": {"status": 200},
        "enforced": True,
    }
    body.update(over)
    return body


@pytest.fixture
def gw(client, api):
    _agent(api)
    reg, key = _register(api)
    chain = r.ReceiptChain("gw-pay", "gw-pay/1", key)
    return {"reg": reg, "key": key, "chain": chain, "api": api_for(client, reg["api_key"])}


def _send(gw, *envelopes):
    return gw["api"].post("/tool-receipts", {"envelopes": list(envelopes)})


def _statuses(out):
    return [(x["status"], x.get("code")) for x in out["results"]]


def test_registration_is_for_admins_and_returns_a_key_that_only_sends_receipts(client, api, reviewer_api):
    _agent(api)
    key = Ed25519PrivateKey.generate()
    with pytest.raises(ApiError) as e:
        reviewer_api.post("/gateways", {"name": "gw-x", "agent": "pay-agent", "keys": [_key_in(key)]})
    assert e.value.status == 403
    for bad in (
        {"name": "gw x", "agent": "pay-agent", "keys": [_key_in(key)]},  # not a gateway id
        {"name": "gw-x", "agent": "nope", "keys": [_key_in(key)]},
        {"name": "gw-x", "agent": "pay-agent", "keys": []},
        {"name": "gw-x", "agent": "pay-agent", "keys": [{**_key_in(key), "public_key": "AAAA"}]},
        {"name": "gw-x", "agent": "pay-agent", "keys": [_key_in(key, custody="usb-stick")]},
    ):
        with pytest.raises(ApiError) as e:
            api.post("/gateways", bad)
        assert e.value.status in (404, 422), bad

    reg, _ = _register(api, key=key)
    assert reg["api_key"].startswith("ar_") and reg["name"] == "gw-pay"
    assert reg["keys"][0]["custody"] == "file" and reg["keys"][0]["algorithm"] == "ed25519"
    with pytest.raises(ApiError) as e:
        _register(api)  # the name is taken in this workspace
    assert e.value.status == 409
    with pytest.raises(ApiError) as e:  # a key id is unique in the workspace
        api.post("/gateways", {"name": "gw-other", "agent": "pay-agent", "keys": [_key_in(key)]})
    assert e.value.status == 409

    gw_api = api_for(client, reg["api_key"])
    for path in ("/agents", "/gateways", "/me", "/api-keys"):
        with pytest.raises(ApiError) as e:
            gw_api.get(path)
        assert e.value.status == 403
    with pytest.raises(ApiError) as e:
        gw_api.post("/traces/ingest", {"spans": []})
    assert e.value.status == 403
    with pytest.raises(ApiError) as e:  # and only gateway keys send receipts
        api.post("/tool-receipts", {"envelopes": []})
    assert e.value.status == 403

    keys = api.get("/api-keys")
    assert any(k["gateway"] and k["gateway"]["name"] == "gw-pay" for k in keys)
    actions = [a["action"] for a in api.get("/audit-events", params={"action": "gateway."})["items"]]
    assert "gateway.register" in actions


def test_receipts_are_verified_stored_and_idempotent(gw, api):
    chain = gw["chain"]
    envs = [
        chain.call(_call()),
        chain.call(_call(decision="BLOCK", reason="over limit")),
        chain.close({"execution_id": "exec-1"}, calls=2),
    ]
    out = _send(gw, *envs)
    assert _statuses(out) == [("accepted", None)] * 3
    assert out["chain"]["verified_seq"] == 3 and out["chain"]["gaps"] == []

    again = _send(gw, envs[0])  # a resend from the spool
    assert _statuses(again) == [("duplicate", None)]

    gid = gw["reg"]["id"]
    items = api.get(f"/gateways/{gid}/receipts")["items"]
    assert [i["seq"] for i in items] == [1, 2, 3]
    assert items[1]["decision"] == "BLOCK" and items[1]["tool"] == "execute_refund"
    assert items[0]["execution_id"] == "exec-1" and items[0]["tool_call_id"] == "call-1"
    assert items[2]["kind"] == "close" and items[0]["envelope"] == envs[0]
    assert items[0]["digest"] == r.envelope_digest(envs[0])


def test_what_is_not_this_gateways_signed_receipt_is_rejected(gw, api, client):
    chain = gw["chain"]
    good = chain.call(_call())
    tampered = {**good, "payload": good["payload"][:-8] + "AAAAAAA="}
    stranger = r.ReceiptChain("gw-pay", "gw-pay/1", Ed25519PrivateKey.generate()).call(_call())
    unknown = r.ReceiptChain("gw-pay", "gw-pay/9", gw["key"]).call(_call())
    other_name = r.ReceiptChain("gw-else", "gw-pay/1", gw["key"]).call(_call())
    wrong_agent = r.ReceiptChain("gw-pay", "gw-pay/1", gw["key"]).call(_call(agent="other-agent"))
    future = r.ReceiptChain("gw-pay", "gw-pay/1", gw["key"]).call(
        _call(), at=datetime.now(UTC) + timedelta(hours=1)
    )
    out = _send(gw, tampered, stranger, unknown, other_name, wrong_agent, future, {"payload": "x"})
    assert _statuses(out) == [
        ("rejected", "bad_signature"),
        ("rejected", "bad_signature"),
        ("rejected", "unknown_key"),
        ("rejected", "wrong_gateway"),
        ("rejected", "wrong_agent"),
        ("rejected", "clock_skew"),
        ("rejected", "invalid_envelope"),
    ]
    assert out["chain"]["max_seq"] == 0

    # another gateway's key cannot speak for this one, even with a valid receipt of its own
    _agent(api, "other-agent")
    reg2, key2 = _register(api, name="gw-two", agent="other-agent", key_id="gw-two/1")
    two = api_for(client, reg2["api_key"])
    out = two.post("/tool-receipts", {"envelopes": [good]})
    assert _statuses(out) == [("rejected", "unknown_key")]


def test_the_chain_shows_gaps_until_they_are_filled(gw, api):
    chain = gw["chain"]
    e1, e2, e3, e4 = (chain.call(_call()) for _ in range(4))
    out = _send(gw, e1, e3)
    assert out["chain"]["verified_seq"] == 1 and out["chain"]["max_seq"] == 3
    assert out["chain"]["gaps"] == [{"from_seq": 2, "to_seq": 2}]

    # a checkpoint names the tip: receipts never sent are a gap too
    out = _send(gw, chain.checkpoint())
    assert _statuses(out) == [("accepted", None)]
    assert out["chain"]["checkpoint_seq"] == 4
    assert out["chain"]["gaps"] == [{"from_seq": 2, "to_seq": 2}, {"from_seq": 4, "to_seq": 4}]

    out = _send(gw, e4, e2)  # out of order is fine
    assert out["chain"]["verified_seq"] == 4 and out["chain"]["gaps"] == []
    assert out["chain"]["events"] == []


def test_a_second_receipt_for_a_seq_is_a_conflict(gw, api):
    chain = gw["chain"]
    _send(gw, chain.call(_call()))
    fork = r.ReceiptChain("gw-pay", "gw-pay/1", gw["key"])  # restarted without its saved head
    out = _send(gw, fork.call(_call(decision="BLOCK")))
    assert _statuses(out) == [("rejected", "conflict")]
    assert [e["kind"] for e in out["chain"]["events"]] == ["conflict"]

    # a well-signed receipt whose prev is not the stored digest breaks the link
    bad_link = r.ReceiptChain("gw-pay", "gw-pay/1", gw["key"], seq=1, prev="sha256:" + "f" * 64)
    out = _send(gw, bad_link.call(_call()))
    assert _statuses(out) == [("accepted", None)]
    assert out["chain"]["verified_seq"] == 1
    assert [e["kind"] for e in out["chain"]["events"]] == ["conflict", "link_mismatch"]


def test_a_checkpoint_that_disagrees_with_stored_receipts_is_recorded(gw, api):
    chain = gw["chain"]
    _send(gw, chain.call(_call()))
    liar = r.ReceiptChain("gw-pay", "gw-pay/1", gw["key"], seq=1, prev="sha256:" + "e" * 64)
    out = _send(gw, liar.checkpoint())
    assert _statuses(out) == [("accepted", None)]
    assert [e["kind"] for e in out["chain"]["events"]] == ["checkpoint_mismatch"]


def test_rotation_and_revocation(gw, api):
    gid, chain = gw["reg"]["id"], gw["chain"]
    _send(gw, chain.call(_call()))
    new = Ed25519PrivateKey.generate()
    with pytest.raises(ApiError) as e:  # admins only
        api_for(gw["api"].http, REVIEWER).post(f"/gateways/{gid}/keys", _key_in(new, "gw-pay/2", "kms"))
    assert e.value.status == 403
    added = api.post(f"/gateways/{gid}/keys", _key_in(new, "gw-pay/2", "kms"))
    chain.rotate("gw-pay/2", new)
    assert _statuses(_send(gw, chain.call(_call()))) == [("accepted", None)]

    old = next(k for k in api.get(f"/gateways/{gid}")["keys"] if k["key_id"] == "gw-pay/1")
    api.post(f"/gateways/{gid}/keys/{old['id']}/revoke", {})
    with pytest.raises(ApiError) as e:
        api.post(f"/gateways/{gid}/keys/{old['id']}/revoke", {})
    assert e.value.status == 409
    # the revoked key cannot sign anything new, even backdated past the grace period
    stale = r.ReceiptChain("gw-pay", "gw-pay/1", gw["key"], seq=chain.seq, prev=chain.prev)
    assert _statuses(_send(gw, stale.call(_call()))) == [("rejected", "key_revoked")]
    backdated = r.ReceiptChain("gw-pay", "gw-pay/1", gw["key"], seq=chain.seq, prev=chain.prev)
    env = backdated.call(_call(), at=datetime.now(UTC) - timedelta(hours=3))
    assert _statuses(_send(gw, env)) == [("rejected", "key_revoked")]
    assert _statuses(_send(gw, chain.call(_call()))) == [("accepted", None)]

    detail = api.get(f"/gateways/{gid}")
    keys = {k["key_id"]: k for k in detail["keys"]}
    assert keys["gw-pay/1"]["revoked_at"] and keys["gw-pay/2"]["custody"] == "kms"
    assert added["key_id"] == "gw-pay/2"
    assert detail["chain"]["verified_seq"] == 3


def test_receipts_checkpoints_and_events_are_immutable(gw):
    chain = gw["chain"]
    _send(gw, chain.call(_call()), chain.checkpoint())
    from agentrel_api.core.db import session_scope

    for table in ("tool_receipts", "gateway_checkpoints"):
        with pytest.raises(Exception, match="immutable"), session_scope() as db:
            db.execute(text(f"UPDATE {table} SET seq = seq + 1"))  # noqa: S608
        with pytest.raises(Exception, match="immutable"), session_scope() as db:
            db.execute(text(f"DELETE FROM {table}"))  # noqa: S608


def test_gateways_are_scoped_to_their_workspace(gw, api):
    from agentrel_api.core.db import session_scope

    gid = gw["reg"]["id"]
    with session_scope() as db:  # move it to another workspace
        ws = db.execute(
            text(
                "INSERT INTO workspaces (id, slug, name, pii_policy, created_at) VALUES "
                "(gen_random_uuid(), 'other', 'Other', '{}', now()) RETURNING id"
            )
        ).scalar()
        db.execute(text("UPDATE gateways SET workspace_id = :w WHERE id = :g"), {"w": ws, "g": gid})
    with pytest.raises(ApiError) as e:
        api.get(f"/gateways/{gid}")
    assert e.value.status == 404
    assert api.get("/gateways") == []


def test_batch_limits(gw):
    with pytest.raises(ApiError) as e:
        _send(gw, *([{"payload": "x"}] * 501))
    assert e.value.status == 422


def test_a_reconcile_receipt_says_what_became_of_a_call_of_unknown_outcome(gw, api):
    """A gateway that stopped mid-call signs the call as of unknown outcome when it restarts,
    then what the system of record told it, as a reconcile receipt (ADR-0021 §4)."""
    chain, rid = gw["chain"], "11111111-2222-4333-8444-555555555555"
    unknown = chain.call(_call(upstream={"status": None, "unknown": True}), receipt_id=UUID(rid))
    ctx = {"execution_id": "exec-1", "trace_id": "a" * 32, "tool_call_id": "call-1"}
    lookup = {"tool": "find_refund", "status": 200, "result_digest": "sha256:" + "1" * 64}
    said = {"context": ctx, "tool": "execute_refund", "reconciles": rid, "lookup": lookup}
    decided = chain.reconcile({**said, "outcome": "committed"})
    out = _send(gw, unknown, decided)
    assert _statuses(out) == [("accepted", None), ("accepted", None)]
    assert out["chain"]["verified_seq"] == 2
    items = {x["seq"]: x for x in api.get(f"/gateways/{gw['reg']['id']}/receipts")["items"]}
    said_of_it = {"outcome": "committed", "half_done": False, "seq": 2, "attestation": None, "differs": False}
    assert items[1]["reconciled"] == said_of_it
    assert items[2]["kind"] == "reconcile" and items[2]["tool"] == "execute_refund"
    assert items[2]["trace_id"] == "a" * 32 and items[2]["decision"] is None
    assert items[2]["reconciled"] is None

    # a second one that says otherwise is kept, and shown as a disagreement
    again = chain.reconcile({**said, "outcome": "not_committed"})
    assert _statuses(_send(gw, again)) == [("accepted", None)]
    items = {x["seq"]: x for x in api.get(f"/gateways/{gw['reg']['id']}/receipts")["items"]}
    assert items[1]["reconciled"]["outcome"] == "not_committed" and items[1]["reconciled"]["differs"] is True


def test_a_start_receipt_is_accepted_and_shown_in_the_chain(gw, api):
    """A gateway that starts again over its chain says so; the receipt names no trace."""
    g, chain = gw["reg"], gw["chain"]
    out = _send(gw, chain.call(_call()), chain.start(recovered=0))
    assert [x["status"] for x in out["results"]] == ["accepted", "accepted"]
    items = api.get(f"/gateways/{g['id']}/receipts")["items"]
    start = next(x for x in items if x["kind"] == "start")
    assert start["seq"] == 2 and start["trace_id"] is None and start["payload"]["recovered"] == 0
