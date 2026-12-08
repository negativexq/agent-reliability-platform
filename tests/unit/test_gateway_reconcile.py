"""Reconciliation (ADR-0021 §4): a call the gateway signed as of unknown outcome after a crash is
looked up in the system of record, and the answer is signed as a reconcile receipt."""

import asyncio
import time

import httpx
import pytest
from agentrel_gateway import load_config
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import ToolGateway

from tests.unit import test_gateway as base
from tests.unit.test_gateway import CONFIG, call, chain_ok, make, receipts, reset, run

env = pytest.fixture(base.env.__wrapped__)  # the same fixture, under this module's name

REFUND = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY", "idempotency_key": "idem-recon-1"}


async def _ready(gw, sandbox):
    await reset(sandbox)
    for tool, args in [
        ("verify_customer", {"customer_id": "C-1001", "code": "4321"}),
        ("lookup_order", {"order_id": "ORD-100"}),
        ("get_refund_policy", {}),
    ]:
        assert (await call(gw, sandbox, tool, args)).status == 200


async def _crash_after_upstream(gw, sandbox):
    """Killed between the backend's answer and the spool: the refund happened."""
    real = gw._sign

    async def die(body, session=None, receipt_id=None):
        if body.get("tool") == "execute_refund":
            raise SystemExit("killed")
        return await real(body, session, receipt_id)

    gw._sign = die
    with pytest.raises(SystemExit):
        await call(gw, sandbox, "execute_refund", REFUND)


async def _crash_before_upstream(gw, sandbox):
    """Killed after the intent was written, before the call reached the backend."""

    async def die(*a, **kw):
        raise SystemExit("killed")

    gw._call_route = die
    with pytest.raises(SystemExit):
        await call(gw, sandbox, "execute_refund", REFUND)


@run
async def test_a_refund_that_took_effect_is_reconciled_as_committed(env):
    gw, backend = make(env)
    await _ready(gw, "rc-1")
    await _crash_after_upstream(gw, "rc-1")

    gw2, backend2 = make(env)
    assert gw2.recovered == 1 and gw2.health()["unresolved"] == 1
    unknown, closed, _ = (r.payload for r in receipts(gw2)[-3:])
    assert unknown["upstream"]["unknown"] is True and closed["reason"] == "crashed"
    assert await gw2.reconcile() == {"committed": 1, "not_committed": 0, "undecided": 0}

    (lookup,) = [r for r in backend2.requests if r.url.path == "/tools/refunds" and r.method == "GET"]
    assert lookup.url.params["idempotency_key"] == "idem-recon-1"
    assert lookup.headers["x-sandbox-id"] == "rc-1"  # forwarded as the original call was
    assert "authorization" not in lookup.headers

    rec = receipts(gw2)[-1].payload
    assert rec["kind"] == "reconcile" and rec["outcome"] == "committed"
    assert rec["reconciles"] == unknown["receipt_id"] and rec["tool"] == "execute_refund"
    assert rec["context"] == unknown["context"]  # found with the call's trace
    assert rec["lookup"]["tool"] == "find_refund" and rec["lookup"]["status"] == 200
    assert str(rec["receipt_id"]) == lookup.headers["x-agentrel-receipt-id"]
    chain_ok(gw2)
    assert gw2.health()["unresolved"] == 0

    gw3, _ = make(env)  # starting again signs nothing twice
    assert gw3.recovered == 0 and gw3.health()["unresolved"] == 0
    assert await gw3.reconcile() == {"committed": 0, "not_committed": 0, "undecided": 0}
    assert len(receipts(gw3)) == len(receipts(gw2)) + 1  # its start receipt only


@run
async def test_a_refund_that_never_arrived_is_not_committed_only_once_settled(env, monkeypatch):
    gw, backend = make(env)
    await _ready(gw, "rc-2")
    await _crash_before_upstream(gw, "rc-2")
    assert not [r for r in backend.requests if r.url.path == "/tools/refunds"]

    gw2, _ = make(env)
    assert gw2.recovered == 1
    # the backend has no such refund, but the call was sent a moment ago: it may still land
    assert await gw2.reconcile() == {"committed": 0, "not_committed": 0, "undecided": 1}
    assert gw2.health()["unresolved"] == 1

    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 61)  # past settle_s (60)
    assert await gw2.reconcile() == {"committed": 0, "not_committed": 1, "undecided": 0}
    rec = receipts(gw2)[-1].payload
    assert rec["kind"] == "reconcile" and rec["outcome"] == "not_committed"
    chain_ok(gw2)


class Unreachable(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        raise httpx.ConnectError("system of record is down")


@run
async def test_an_unreachable_system_of_record_leaves_the_call_unresolved(env):
    gw, _ = make(env)
    await _ready(gw, "rc-3")
    await _crash_after_upstream(gw, "rc-3")
    overrides = {
        "signing": {"key_id": "cs-gateway/1", "key_file": str(env["dir"] / "gateway.key")},
        "spool_dir": str(env["dir"] / "spool"),
    }
    gw2 = ToolGateway(load_config(CONFIG, overrides), upstream_transport=Unreachable())
    before = len(receipts(gw2))
    assert await gw2.reconcile() == {"committed": 0, "not_committed": 0, "undecided": 1}
    assert len(receipts(gw2)) == before and gw2.health()["unresolved"] == 1

    gw3, _ = make(env)  # reachable again after a restart: decided then
    assert gw3.recovered == 0
    assert (await gw3.reconcile())["committed"] == 1


@run
async def test_two_rounds_at_once_sign_one_reconcile_receipt(env):
    gw, _ = make(env)
    await _ready(gw, "rc-4")
    await _crash_after_upstream(gw, "rc-4")
    gw2, _ = make(env)
    first, second = await asyncio.gather(gw2.reconcile(), gw2.reconcile())
    assert first["committed"] + second["committed"] == 1
    assert sum(1 for r in receipts(gw2) if r.payload["kind"] == "reconcile") == 1


@run
async def test_a_route_without_a_reconcile_lookup_stays_unknown(env):
    gw, _ = make(env)
    await reset("rc-5")
    real = gw._sign

    async def die(body, session=None, receipt_id=None):
        if body.get("tool") == "verify_customer":
            raise SystemExit("killed")
        return await real(body, session, receipt_id)

    gw._sign = die
    with pytest.raises(SystemExit):
        await call(gw, "rc-5", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    gw2, _ = make(env)
    assert gw2.recovered == 1 and gw2.health()["unresolved"] == 0  # the platform's finding covers it


def test_a_reconcile_lookup_must_be_a_route_and_never_use_secret_arguments(env):
    tools = load_config(CONFIG, {"spool_dir": "x"}).model_dump()["tools"]
    bad = {
        **tools,
        "execute_refund": {
            **tools["execute_refund"],
            "reconcile": {**tools["execute_refund"]["reconcile"], "tool": "nope"},
        },
    }
    with pytest.raises(ConfigError, match="not a route"):
        load_config(CONFIG, {"tools": bad})
    secret = {
        **tools,
        "execute_refund": {**tools["execute_refund"], "secret_args": ["idempotency_key"]},
    }
    with pytest.raises(ConfigError, match="secret arguments"):
        load_config(CONFIG, {"tools": secret})
