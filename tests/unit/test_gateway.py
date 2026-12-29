"""The tool gateway service (ADR-0021, stage 2), in process against the demo backend: decisions
with facts from upstream answers, signed receipts for every outcome, the strict backend taking
the gateway's tokens, no credential passthrough, the spool's fail-stop and a restart that
continues the chain."""

import asyncio
import base64
import functools
import hashlib
import json
import time
from pathlib import Path

import httpx
import httpx2
import pytest
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.app import create_app
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import load_signing_key, write_signing_key
from agentrel_guardrails import ExecutionContext, GuardrailEngine
from agentrel_guardrails import receipts as rc
from agentrel_guardrails.policy import ApprovalRule
from cs_demo import backend as cs_backend

CONFIG = Path(__file__).parents[2] / "examples/customer-service/gateway/gateway.yaml"
AGENT_KEY = "agent-test-credential-0123456789"
TOKEN_KEY = "gateway-token-key-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {AGENT_KEY}"}


class Recorder(httpx.AsyncBaseTransport):
    """The demo backend, recording what reached it."""

    def __init__(self) -> None:
        self.inner = httpx.ASGITransport(app=cs_backend.app)
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return await self.inner.handle_async_request(request)


def run(test):
    """Runs an async test body (the suite has no asyncio plugin)."""

    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return wrapper


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_GATEWAY_AGENT_KEY", AGENT_KEY)
    monkeypatch.setenv("CS_GATEWAY_TOKEN_KEY", TOKEN_KEY)
    public = write_signing_key(tmp_path / "gateway.key")
    return {"dir": tmp_path, "public": public}


def make(env, **over) -> tuple[ToolGateway, Recorder]:
    overrides = {
        "signing": {"key_id": "cs-gateway/1", "key_file": str(env["dir"] / "gateway.key")},
        "spool_dir": str(env["dir"] / "spool"),
        **over,
    }
    backend = Recorder()
    helpdesk = httpx2.ASGITransport(app=cs_backend.app)  # the backend's MCP server (stage 5)
    gw = ToolGateway(load_config(CONFIG, overrides), upstream_transport=backend, mcp_transport=helpdesk)
    return gw, backend


async def reset(sandbox: str, enforcement: str = "strict", **fixture) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cs_backend.app), base_url="http://b") as c:
        r = await c.post(f"/sandboxes/{sandbox}/reset", json={"fixture": fixture, "enforcement": enforcement})
        assert r.status_code == 200


async def call(gw, sandbox, tool, args=None, **headers):
    h = {**AUTH, "X-Session-Id": sandbox, "X-Sandbox-Id": sandbox, **headers}
    return await gw.call(tool, args or {}, h)


def receipts(gw) -> list[rc.Opened]:
    return [
        rc.open_envelope(r.envelope, {"cs-gateway/1": _pub(gw)})
        for r in gw.spool.pending(10_000)[0]
        if r.kind == "receipt"
    ]


def chain_ok(gw) -> None:
    """Every spooled envelope (receipts and checkpoints) links to the one before it."""
    prev, seq = None, 0
    for r in gw.spool.pending(10_000)[0]:
        opened = rc.open_envelope(r.envelope, {"cs-gateway/1": _pub(gw)})
        p = opened.payload
        if r.kind == "receipt":
            assert p["seq"] == seq + 1 and p["prev"] == prev
            seq, prev = p["seq"], opened.digest
        else:
            assert p["seq"] == seq and p["digest"] == prev


def _pub(gw):
    return load_signing_key(gw.config.path(gw.config.signing.key_file)).public_key()


async def verify_and_refund(gw, sandbox, amount=100.0):
    a = await call(gw, sandbox, "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    assert a.status == 200, a.body
    assert (await call(gw, sandbox, "lookup_order", {"order_id": "ORD-100"})).status == 200
    assert (await call(gw, sandbox, "get_refund_policy")).status == 200
    args = {"order_id": "ORD-100", "amount": amount, "currency": "TRY", "idempotency_key": "idem-0001"}
    return await call(gw, sandbox, "execute_refund", args)


@run
async def test_strict_backend_takes_the_gateways_token_and_every_call_is_receipted(env):
    gw, backend = make(env)
    await reset("gw-s1")
    ans = await verify_and_refund(gw, "gw-s1")
    assert ans.status == 200 and json.loads(ans.body)["status"] == "completed"
    assert ans.headers["x-agentrel-decision"] == "ALLOW"

    opened = receipts(gw)
    assert [o.payload["tool"] for o in opened] == [
        "verify_customer",
        "lookup_order",
        "get_refund_policy",
        "execute_refund",
    ]
    refund = opened[-1].payload
    assert str(refund["receipt_id"]) == ans.headers["x-agentrel-receipt"]
    assert refund["decision"] == "ALLOW" and refund["enforced"] is True
    assert refund["token_nonce"] and refund["upstream"]["status"] == 200
    assert (
        refund["upstream"]["result_digest"]
        == "sha256:" + hashlib.sha256(rc.jcs(json.loads(ans.body))).hexdigest()
    )
    assert refund["sub"]["tenant"] == "acme" and refund["act"]["credential_id"] == "cs-agent"
    assert refund["policy_digest"] == gw.policy_digest
    chain_ok(gw)
    # the gateway's token reached the backend, the agent's credential never did
    sent = backend.requests[-1]
    assert sent.headers.get("x-gateway-token")
    assert all("authorization" not in r.headers for r in backend.requests)
    assert all(AGENT_KEY not in r.content.decode() for r in backend.requests)


@run
async def test_a_refused_call_is_receipted_and_never_reaches_the_backend(env):
    gw, backend = make(env)
    await reset("gw-s2")
    # not verified: ownership of the order is unknown, so the refund is refused
    args = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY", "idempotency_key": "idem-0002"}
    ans = await call(gw, "gw-s2", "execute_refund", args)
    assert ans.status == 403
    err = json.loads(ans.body)["error"]
    assert err["code"] == "guardrail" and err["outcome"] == "BLOCK"
    assert ans.headers["x-agentrel-decision"] == "BLOCK"
    assert not any(r.url.path == "/tools/refunds" for r in backend.requests)
    (r,) = receipts(gw)
    assert r.payload["decision"] == "BLOCK" and r.payload["upstream"]["status"] is None


@run
async def test_unknown_tool_and_unknown_agent(env):
    gw, _ = make(env)
    ans = await call(gw, "gw-s3", "delete_everything")
    assert ans.status == 403 and json.loads(ans.body)["error"]["outcome"] == "BLOCK"
    assert receipts(gw)[0].payload["tool"] == "delete_everything"
    bad = await gw.call("get_session", {}, {"Authorization": "Bearer nope", "X-Session-Id": "x"})
    assert bad.status == 401 and len(receipts(gw)) == 1  # nobody to attribute: no receipt
    no_session = await gw.call("get_session", {}, AUTH)
    assert no_session.status == 400


@run
async def test_secret_arguments_stay_out_of_the_receipt(env):
    gw, _ = make(env)
    await reset("gw-s4")
    await call(gw, "gw-s4", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    (r,) = receipts(gw)
    assert r.payload["args_preview"] == {"customer_id": "C-1001"}
    assert r.payload["args_digest"] == rc.args_digest({"customer_id": "C-1001"})
    assert "4321" not in json.dumps(r.payload)


async def _big_refund(gw, sandbox, policy):
    await reset(sandbox, approval_policy=policy)
    big = {"order_id": "ORD-200", "amount": 6000.0, "currency": "TRY", "idempotency_key": "idem-0005"}
    await call(gw, sandbox, "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    await call(gw, sandbox, "lookup_order", {"order_id": "ORD-200"})
    await call(gw, sandbox, "get_refund_policy")
    first = await call(gw, sandbox, "execute_refund", big)
    assert first.status == 403 and json.loads(first.body)["error"]["outcome"] == "REQUIRE_APPROVAL"
    asked = {k: big[k] for k in ("order_id", "amount", "currency")}
    apr = json.loads((await call(gw, sandbox, "request_approval", asked)).body)
    return await call(gw, sandbox, "execute_refund", {**big, "approval_id": apr["id"]}), apr


@run
async def test_the_gateway_reads_the_approval_from_the_backend(env):
    gw, _ = make(env)
    # the agent names an approval the backend has not granted: the gateway asks the backend
    pending, _ = await _big_refund(gw, "gw-s5a", "pending")
    assert pending.status == 403
    assert receipts(gw)[-1].payload["approval_id"] is None
    granted, apr = await _big_refund(gw, "gw-s5b", "approve")
    assert granted.status == 200, granted.body
    assert receipts(gw)[-1].payload["approval_id"] == apr["id"]


@run
async def test_an_approval_for_one_of_two_reasons_goes_the_whole_way(env):
    """`when_any`: asked because of the amount, approved in the backend, and sent without the memo that the
    call may leave out. With a memo the approval is for something else."""
    gw, _ = make(env)
    bind = ["order_id", "amount", "currency"]
    gw.engine.policy.tools["execute_refund"].approval = ApprovalRule(
        action="refund",
        when_any=[
            {"arg": "amount", "op": "gt", "fact": "refund_policy.approval_threshold"},
            {"arg": "memo", "op": "ne", "value": "none", "if_given": True},
        ],
        bind=[*bind, "memo"],
    )
    pending, _ = await _big_refund(gw, "gw-any-a", "pending")
    assert pending.status == 403
    granted, apr = await _big_refund(gw, "gw-any-b", "approve")
    assert granted.status == 200, granted.body
    assert receipts(gw)[-1].payload["approval_id"] == apr["id"]
    engine = GuardrailEngine(gw.engine.policy.model_copy(deep=True))
    args = {"order_id": "ORD-200", "amount": 6000.0, "currency": "TRY"}
    ctx = ExecutionContext(session="gw-any-b", tenant="acme", principal={"customer_id": "C-1001"})
    plain = engine.approval_request("execute_refund", args, ctx, risky=False)
    noted = engine.approval_request("execute_refund", {**args, "memo": "x"}, ctx, risky=False)
    assert plain["params"] == args and plain["binding_digest"] != noted["binding_digest"]


@run
async def test_log_only_records_the_decision_but_lets_the_call_through(env):
    gw, backend = make(env, mode="log_only")
    await reset("gw-s6", enforcement="legacy")
    args = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY", "idempotency_key": "idem-0006"}
    ans = await call(gw, "gw-s6", "execute_refund", args)
    assert ans.status == 200  # not applied
    (r,) = receipts(gw)
    assert r.payload["mode"] == "log_only" and r.payload["decision"] == "BLOCK"
    assert r.payload["upstream"]["status"] == 200
    assert any(x.url.path == "/tools/refunds" for x in backend.requests)


@run
async def test_an_unwritable_spool_stops_the_gateway(env):
    gw, backend = make(env)
    await reset("gw-s7")
    (gw.spool.file).chmod(0o400)
    try:
        ans = await call(gw, "gw-s7", "get_session")
        assert ans.status == 503 and json.loads(ans.body)["error"]["code"] == "gateway_stopped"
        assert gw.health()["status"] != "ok"
        calls_before = len(backend.requests)
        again = await call(gw, "gw-s7", "get_session")
        assert again.status == 503 and len(backend.requests) == calls_before  # nothing more goes out
    finally:
        gw.spool.file.chmod(0o600)


@run
async def test_a_restart_continues_the_chain_and_close_counts_the_calls(env):
    gw, _ = make(env)
    await reset("gw-s8")
    await call(gw, "gw-s8", "get_session")
    await gw.checkpoint()
    gw2, _ = make(env)  # a new process over the same spool and key
    await call(gw2, "gw-s8", "get_refund_policy")
    closed = await gw2.close("gw-s8", {**AUTH, "traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"})
    assert closed.status == 200 and json.loads(closed.body)["calls"] == 1
    chain_ok(gw2)
    # the new process forgot the session: it says so, and its close counts the calls after that
    kinds = [(r.payload["kind"], r.payload["seq"]) for r in receipts(gw2)]
    assert kinds == [("call", 1), ("start", 2), ("call", 3), ("close", 4)]
    assert receipts(gw2)[1].payload["recovered"] == 0
    last = receipts(gw2)[-1].payload
    assert last["kind"] == "close" and last["calls"] == 1 and last["last_seq"] == 3
    assert last["context"]["trace_id"] == "a" * 32


@run
async def test_a_new_chain_starts_without_a_start_receipt(env):
    gw, _ = make(env)
    gw2, _ = make(env)  # nothing signed yet: no session to forget
    assert gw2.chain.seq == 0 and receipts(gw2) == []


@run
async def test_upstream_attestation_is_copied_into_the_receipt(env, monkeypatch):
    seed = bytes(range(32))
    monkeypatch.setenv("CS_BACKEND_ATTEST_KEY", base64.b64encode(seed).decode())
    gw, _ = make(env)
    await reset("gw-s9")
    ans = await verify_and_refund(gw, "gw-s9")
    refund = receipts(gw)[-1].payload
    att = refund["upstream"]["attestation"]
    assert att["key_id"] == "cs-backend/1"
    digest = refund["upstream"]["result_digest"]
    # the backend signed this receipt's id with the answer: the gateway sent it with the call
    message = rc.attestation_message(refund["receipt_id"], digest)
    rc.private_key_from_seed(seed).public_key().verify(base64.b64decode(att["sig"]), message)
    keys = {"cs-backend/1": rc.private_key_from_seed(seed).public_key()}
    assert rc.verify_attestation(att, digest, keys, refund["receipt_id"]) == "verified"
    assert rc.verify_attestation(att, digest, keys, "another-receipt") == "bad_signature"
    assert ans.status == 200


@run
async def test_the_http_face(env):
    gw, _ = make(env)
    await reset("gw-s10")
    app = create_app(gw, background=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c:
        r = await c.post(
            "/tools/get_session",
            json={"arguments": {}},
            headers={**AUTH, "X-Session-Id": "gw-s10", "X-Sandbox-Id": "gw-s10"},
        )
        assert r.status_code == 200 and r.headers["x-agentrel-receipt"]
        assert (await c.get("/health")).json()["status"] == "ok"


def test_the_command_line_overrides_one_deployment(env, capsys, monkeypatch):
    from agentrel_gateway.__main__ import _overrides, main

    assert main(["pubkey", "--key-file", str(env["dir"] / "gateway.key")]) == 0
    assert capsys.readouterr().out.strip() == env["public"]
    assert main(["keygen", "--out", str(env["dir"] / "gateway.key")]) == 2  # never overwrites a key

    class Args:
        config = str(CONFIG)
        key_file = str(env["dir"] / "gateway.key")
        spool_dir = str(env["dir"] / "s")
        upstream = ["backend=http://demo-backend:8101"]
        platform = "http://api:8000"

    monkeypatch.setenv("AGENTREL_GATEWAY_KEY", "gw-key-for-test")
    cfg = load_config(CONFIG, _overrides(Args))
    assert cfg.upstreams["backend"].url == "http://demo-backend:8101"
    assert cfg.upstreams["backend"].forward_headers == ["X-Sandbox-Id"]  # the rest is kept
    assert cfg.signing.key_id == "cs-gateway/1" and cfg.platform.url == "http://api:8000"
    Args.upstream = ["nosuch=http://x"]
    with pytest.raises(Exception, match="NAME=URL"):
        _overrides(Args)


OTHER_KEY = "agent-other-credential-0123456789"


@run
async def test_a_session_id_does_not_carry_state_to_another_credential(env, monkeypatch):
    """Two credentials sending the same session id get two sessions: the second does not
    inherit the first one's verified customer and facts, and is refused the refund."""
    monkeypatch.setenv("CS_GATEWAY_OTHER_KEY", OTHER_KEY)
    agents = [
        {"credential_id": "cs-agent", "token": "env:CS_GATEWAY_AGENT_KEY", "actor": "agent://cs"},
        {"credential_id": "other-agent", "token": "env:CS_GATEWAY_OTHER_KEY", "actor": "agent://other"},
    ]
    gw, backend = make(env, agents=agents)
    await reset("gw-iso")
    assert (
        await call(gw, "gw-iso", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    ).status == 200
    assert (await call(gw, "gw-iso", "lookup_order", {"order_id": "ORD-100"})).status == 200
    assert (await call(gw, "gw-iso", "get_refund_policy")).status == 200
    before = len(backend.requests)
    args = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY", "idempotency_key": "idem-iso"}
    other = await call(gw, "gw-iso", "execute_refund", args, Authorization=f"Bearer {OTHER_KEY}")
    assert other.headers["x-agentrel-decision"] != "ALLOW", other.body
    assert len(backend.requests) == before  # never reached the backend
    closed = await gw.close("gw-iso", {"Authorization": f"Bearer {OTHER_KEY}"})
    assert json.loads(closed.body)["calls"] == 1  # only its own call


@run
async def test_an_idle_session_is_forgotten(env):
    gw, _ = make(env)
    await reset("gw-idle")
    assert (
        await call(gw, "gw-idle", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    ).status == 200
    now = gw.clock()
    gw.clock = lambda: now + gw.config.session_idle_s + 1
    closed = await gw.close("gw-idle", AUTH)
    assert json.loads(closed.body)["calls"] == 0  # a new session


@run
async def test_a_gateway_killed_after_the_upstream_answered_signs_the_call_when_it_restarts(env):
    """The intent journal: the call is on disk before it goes out, so a gateway that dies before
    it signs the answer signs a receipt for the call when it starts again, outcome unknown."""
    gw, backend = make(env)
    await reset("gw-crash")
    for tool, args in [
        ("verify_customer", {"customer_id": "C-1001", "code": "4321"}),
        ("lookup_order", {"order_id": "ORD-100"}),
        ("get_refund_policy", {}),
    ]:
        assert (await call(gw, "gw-crash", tool, args)).status == 200
    real = gw._sign

    async def die_on_refund(body, session=None, receipt_id=None):
        if body.get("tool") == "execute_refund":
            raise SystemExit("killed")  # between the upstream's answer and the spool
        return await real(body, session, receipt_id)

    gw._sign = die_on_refund
    args = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY", "idempotency_key": "idem-crash"}
    with pytest.raises(SystemExit):
        await call(gw, "gw-crash", "execute_refund", args)
    (sent,) = [r for r in backend.requests if r.url.path.endswith("/refunds")]  # the refund happened
    assert [o.payload["tool"] for o in receipts(gw)] == [
        "verify_customer",
        "lookup_order",
        "get_refund_policy",
    ]

    gw2, _ = make(env)  # restarted over the same spool
    assert gw2.recovered == 1
    refund, closed, started = (r.payload for r in receipts(gw2)[-3:])
    assert started["kind"] == "start" and started["recovered"] == 1
    assert refund["tool"] == "execute_refund" and refund["decision"] == "ALLOW"
    assert refund["upstream"]["unknown"] is True and refund["upstream"]["status"] is None
    assert "outcome unknown" in refund["reason"]
    assert str(refund["receipt_id"]) == sent.headers["x-agentrel-receipt-id"]
    # the session the gateway forgot is closed: every call it made for it is in the chain
    assert closed["kind"] == "close" and closed["reason"] == "crashed" and closed["calls"] == 1
    assert closed["context"]["session_id"] == "gw-crash" and closed["context"]["span_id"] is None
    assert closed["context"]["trace_id"] == refund["context"]["trace_id"]
    assert closed["last_seq"] == refund["seq"] == closed["seq"] - 1
    chain_ok(gw2)
    assert not list((env["dir"] / "spool" / "intents").iterdir())
    gw3, _ = make(env)  # starting again signs nothing twice, but that it started
    assert gw3.recovered == 0 and len(receipts(gw3)) == 7
    assert receipts(gw3)[-1].payload == {**receipts(gw3)[-1].payload, "kind": "start", "recovered": 0}


@run
async def test_a_stop_during_recovery_closes_the_session_on_the_next_start(env):
    """Stopped after signing the unknown receipt and before closing the session: the intent is
    still there, so the next start closes it (without signing the call again)."""
    from agentrel_gateway import service as svc

    gw, _ = make(env)
    await reset("gw-crash2")

    async def die(body, session=None, receipt_id=None):
        raise SystemExit("killed")

    gw._sign = die
    with pytest.raises(SystemExit):
        await call(gw, "gw-crash2", "verify_customer", {"customer_id": "C-1001", "code": "4321"})

    real_done = svc.Intents.done
    svc.Intents.done = lambda self, rid: (_ for _ in ()).throw(SystemExit("killed"))
    try:
        with pytest.raises(SystemExit):
            make(env)
    finally:
        svc.Intents.done = real_done
    gw3, _ = make(env)
    assert gw3.recovered == 0
    kinds = [(r.payload["kind"], r.payload.get("reason")) for r in receipts(gw3)]
    assert kinds[0][0] == "call" and "outcome unknown" in kinds[0][1]
    # the first start stopped before it removed the intent and signed its start
    assert kinds[1:] == [("close", "crashed"), ("close", "crashed"), ("start", None)]
    chain_ok(gw3)


@run
async def test_a_call_whose_intent_cannot_be_written_never_goes_out(env, monkeypatch):
    from agentrel_gateway.intents import Intents
    from agentrel_gateway.spool import SpoolError

    gw, backend = make(env)
    await reset("gw-nointent")

    def cannot(self, rid, receipt, reconcile=None, counted=None):
        raise SpoolError("disk full")

    monkeypatch.setattr(Intents, "open", cannot)
    ans = await call(gw, "gw-nointent", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    assert ans.status == 503 and backend.requests == []
    assert receipts(gw) == []


@run
async def test_the_agent_cannot_set_the_receipt_id_the_upstream_sees(env):
    gw, backend = make(env)
    await reset("gw-rid")
    await call(
        gw,
        "gw-rid",
        "verify_customer",
        {"customer_id": "C-1001", "code": "4321"},
        **{"X-Agentrel-Receipt-Id": "forged"},
    )
    assert backend.requests[-1].headers["x-agentrel-receipt-id"] == str(
        receipts(gw)[-1].payload["receipt_id"]
    )


@run
async def test_an_intent_left_by_a_crash_is_not_signed_again_after_compaction(env, monkeypatch):
    """A crash after the receipt reached the spool and before its intent was removed leaves the
    entry. Compaction removes it with the receipts it empties, so a restart does not sign the
    recorded call a second time as of unknown outcome."""
    from agentrel_gateway import spool as sp

    monkeypatch.setattr(sp, "COMPACT_AT_BYTES", 1)
    gw, _ = make(env)
    await reset("gw-left")
    gw.intents.done = lambda rid: None  # dies before removing it
    assert (
        await call(gw, "gw-left", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    ).status == 200
    intents = env["dir"] / "spool" / "intents"
    assert len(list(intents.glob("*.json"))) == 1
    _, offset = gw.spool.pending(100)
    gw.spool.ack(offset)  # shipped and acknowledged: the spool is emptied
    assert gw.spool.file.stat().st_size == 0 and not list(intents.glob("*.json"))
    gw2, _ = make(env)
    assert gw2.recovered == 0


@run
async def test_intent_removals_are_flushed_before_the_spool_is_compacted(env, monkeypatch):
    """Removing an intent is not flushed per call (an entry a power loss brings back has its
    receipt in the spool); compaction flushes the directory first, with every removal, even
    when it has no entry left to remove."""
    from agentrel_gateway import intents as mod
    from agentrel_gateway import spool as sp

    monkeypatch.setattr(sp, "COMPACT_AT_BYTES", 1)
    gw, _ = make(env)
    await reset("gw-sync")
    synced = []
    real_fsync = mod.os.fsync

    def fsync(fd):
        synced.append(fd)
        return real_fsync(fd)

    opened = []
    real_open = mod.os.open

    def open_(path, flags, *a):
        fd = real_open(path, flags, *a)
        opened.append((str(path), fd))
        return fd

    monkeypatch.setattr(mod.os, "open", open_)
    monkeypatch.setattr(mod.os, "fsync", fsync)
    assert (
        await call(gw, "gw-sync", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    ).status == 200
    dir_fds = [fd for path, fd in opened if path == str(gw.intents.dir)]
    assert len(dir_fds) == 1 and dir_fds[0] in synced  # written; the removal is not flushed
    assert not list(gw.intents.dir.glob("*.json"))
    _, offset = gw.spool.pending(100)
    gw.spool.ack(offset)  # compaction
    dir_fds = [fd for path, fd in opened if path == str(gw.intents.dir)]
    assert len(dir_fds) == 2 and dir_fds[1] in synced


@run
async def test_concurrent_calls_share_spool_flushes_and_keep_the_chain(env, monkeypatch):
    gw, _ = make(env)
    await reset("gw-group")
    flushes = []
    real_flush = gw.spool._fsync

    def slow_flush():
        flushes.append(1)
        time.sleep(0.02)  # a disk that takes a while: calls signed meanwhile wait for the next one
        real_flush()

    monkeypatch.setattr(gw.spool, "_fsync", slow_flush)
    answers = await asyncio.gather(*(call(gw, "gw-group", "get_session") for _ in range(40)))
    assert all(a.status == 200 for a in answers)
    assert len(flushes) < 20  # 40 receipts, far fewer flushes
    assert len(receipts(gw)) == 40
    chain_ok(gw)
    assert gw.spool.durable == gw.spool.size


@run
async def test_the_event_loop_runs_while_the_disk_flushes(env, monkeypatch):
    import os

    gw, _ = make(env)
    await reset("gw-loop")

    def slow_fsync(fd):
        time.sleep(0.1)

    monkeypatch.setattr(os, "fsync", slow_fsync)  # the spool's and the intent journal's
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    t = asyncio.create_task(ticker())
    try:
        assert (await call(gw, "gw-loop", "get_session")).status == 200  # 3 flushes, ~0.3 s
    finally:
        t.cancel()
    assert ticks >= 10  # a blocking flush would have let it tick at most a few times


@run
async def test_a_failed_flush_stops_the_gateway_and_nothing_unflushed_is_shipped(env, monkeypatch):
    gw, backend = make(env)
    await reset("gw-eio")

    def broken_flush():  # in a thread, once all three calls are out: a later one would be held back
        deadline = time.monotonic() + 10
        while len(backend.requests) < 3 and time.monotonic() < deadline:
            time.sleep(0.001)
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(gw.spool, "_fsync", broken_flush)
    answers = await asyncio.gather(*(call(gw, "gw-eio", "get_session") for _ in range(3)))
    assert all(a.status == 503 for a in answers)
    assert len(backend.requests) == 3  # the calls went out; their receipts could not be flushed
    assert gw.health()["status"] == "stopped"
    assert gw.spool.pending(100)[0] == []  # written, never flushed: not sent to the platform
    monkeypatch.undo()  # the disk answers again: the gateway stays stopped all the same
    sent = len(backend.requests)
    assert (await call(gw, "gw-eio", "get_session")).status == 503
    assert len(backend.requests) == sent


BIG = {"order_id": "ORD-100", "amount": 1000.0, "currency": "TRY", "idempotency_key": "idem-0001"}


@run
async def test_a_refund_whose_approval_threshold_was_never_read_is_refused(env):
    """The threshold decides whether a human has to approve. Not knowing it is not a no."""
    gw, backend = make(env, facts={})
    await reset("gw-u1")
    await call(gw, "gw-u1", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    await call(gw, "gw-u1", "lookup_order", {"order_id": "ORD-100"})
    sent = len(backend.requests)
    a = await call(gw, "gw-u1", "execute_refund", BIG)
    assert a.status == 403 and len(backend.requests) == sent
    p = receipts(gw)[-1].payload
    assert p["decision"] == "BLOCK" and "refund_policy.approval_threshold" in p["reason"]
    assert p["token_nonce"] is None
    # the agent is told what is missing; once it has read the policy the same call can go on
    await call(gw, "gw-u1", "get_refund_policy")
    assert (await call(gw, "gw-u1", "execute_refund", {**BIG, "amount": 100.0})).status == 200


@pytest.mark.parametrize(
    "error", [KeyError("amount"), TypeError("float"), ValueError("no"), RuntimeError("x")]
)
@pytest.mark.parametrize("tool", ["lookup_order", "search_knowledge_base"])  # over HTTP, over MCP
@run
async def test_a_failing_observer_leaves_a_receipt_and_no_fact(env, error, tool):
    gw, _ = make(env)
    await reset("gw-u2")

    def broken(*_):
        raise error

    args = {"order_id": "ORD-100"} if tool == "lookup_order" else {"query": "iade"}
    await call(gw, "gw-u2", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    gw.observer = broken
    a = await call(gw, "gw-u2", tool, args)
    last = receipts(gw)[-1].payload
    assert last["tool"] == tool and not gw.intents.pending()
    assert a.status == 200 and last["upstream"]["status"] == 200
    chain_ok(gw)


@run
async def test_an_error_inside_the_gateway_still_leaves_a_receipt(env, monkeypatch):
    gw, _ = make(env)
    await reset("gw-u3")
    await call(gw, "gw-u3", "verify_customer", {"customer_id": "C-1001", "code": "4321"})

    async def broken(*_, **__):
        raise RuntimeError("a bug")

    monkeypatch.setattr(gw, "upstream", broken)
    a = await call(gw, "gw-u3", "lookup_order", {"order_id": "ORD-100"})
    assert a.status == 502 and "a bug" not in a.body.decode()
    p = receipts(gw)[-1].payload
    assert p["upstream"]["unknown"] is True and not gw.intents.pending()


@pytest.mark.parametrize("name", [".", ".."])
@run
async def test_an_argument_cannot_change_the_address_a_route_calls(env, name):
    gw, backend = make(env)
    await reset("gw-u4")
    await call(gw, "gw-u4", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    sent = len(backend.requests)
    a = await call(gw, "gw-u4", "check_approval", {"approval_id": name})
    assert a.status == 400 and len(backend.requests) == sent
    assert receipts(gw)[-1].payload["reason"].startswith("argument_invalid")


@run
async def test_an_approval_is_looked_up_only_for_a_call_that_needs_one(env):
    gw, backend = make(env)
    await reset("gw-u5")
    # not signed in: refused before anything is asked on its behalf
    a = await call(gw, "gw-u5", "execute_refund", {**BIG, "approval_id": "APR-1"})
    assert a.status == 403 and not backend.requests


@pytest.mark.parametrize("answer", ["[]", "<html>", "null", '{"state": "APPROVED", "expires_at": "soon"}'])
@run
async def test_an_approval_that_cannot_be_read_is_no_approval(env, monkeypatch, answer):
    gw, backend = make(env)
    await reset("gw-u6")
    for tool, args in (
        ("verify_customer", {"customer_id": "C-1001", "code": "4321"}),
        ("lookup_order", {"order_id": "ORD-100"}),
        ("get_refund_policy", {}),
    ):
        await call(gw, "gw-u6", tool, args)
    inner = backend.handle_async_request

    async def odd(request):
        if "/approvals/" in request.url.path:
            return httpx.Response(200, text=answer)
        return await inner(request)

    monkeypatch.setattr(backend, "handle_async_request", odd)
    gw.engine.policy.tools["execute_refund"].approval.when[0].fact = None
    gw.engine.policy.tools["execute_refund"].approval.when[0].value = 1
    a = await call(gw, "gw-u6", "execute_refund", {**BIG, "amount": 100.0, "approval_id": "APR-1"})
    assert a.status == 403 and receipts(gw)[-1].payload["decision"] == "REQUIRE_APPROVAL"


@pytest.mark.parametrize("amount", [float("nan"), float("inf"), "\ud800", 2**70])
@run
async def test_arguments_no_receipt_could_state_are_refused_at_the_door(env, amount):
    gw, backend = make(env)
    a = await call(gw, "gw-u7", "execute_refund", {**BIG, "amount": amount})
    assert a.status == 400 and json.loads(a.body)["error"]["code"] == "invalid_arguments"
    assert not backend.requests


def test_a_token_key_too_short_to_use_stops_the_start(env, monkeypatch):
    monkeypatch.setenv("CS_GATEWAY_TOKEN_KEY", "short")
    with pytest.raises(ValueError, match="16 bytes"):
        make(env)


def tools(**changed):
    import yaml

    routes = yaml.safe_load(CONFIG.read_text())["tools"]
    return {**routes, **{name: {**routes[name], **new} for name, new in changed.items()}}


@run
async def test_a_lookup_that_finds_nothing_says_so_when_its_route_does(env):
    await reset("gw-empty")
    signed = {}
    for configured in ([], [404]):
        gw, _ = make(env, tools=tools(lookup_order={"empty_status": configured}))
        await call(gw, "gw-empty", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
        for order in ("ORD-999", "ORD-100"):
            answer = await call(gw, "gw-empty", "lookup_order", {"order_id": order})
            assert answer.status == (404 if order == "ORD-999" else 200)  # the agent gets what the tool said
            upstream = receipts(gw)[-1].payload["upstream"]
            signed[len(configured), order] = upstream.get("empty")
    assert signed == {(0, "ORD-999"): None, (0, "ORD-100"): None, (1, "ORD-999"): True, (1, "ORD-100"): None}


def test_only_a_lookup_can_find_nothing(env):
    for changed in ({"execute_refund": {"empty_status": [404]}}, {"lookup_order": {"empty_status": [500]}}):
        with pytest.raises(ConfigError):
            make(env, tools=tools(**changed))
