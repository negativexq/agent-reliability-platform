"""An id as shops write it, "#1001" or an e-mail address, finds its fact, in the engine and through the
gateway. Found with τ²-bench's shop, where every change of an order was refused
(docs/research/tau2-retail.md)."""

import json

import httpx
import pytest
import yaml
from agentrel_guardrails import GuardrailEngine, SessionState, load_policy
from agentrel_guardrails.engine import ExecutionContext, resolve
from cs_demo import backend as cs_backend

from tests.unit.test_gateway import CONFIG, call, receipts, reset, run
from tests.unit.test_gateway_facts import VERIFY, refund
from tests.unit.test_gateway_mcp import env, make  # noqa: F401 - fixture

REAL = [
    "#W2378156",
    "#1001",
    "ORD-100",
    "a.b@example.com",
    "me+shop@example.com",
    "Ada Çelik",
    "a:b",
    "x" * 128,
]
NOT = [
    "",
    "ORD-1/ORD-2",
    "../../x",
    "a\\b",
    "#1001\n",
    "\n",
    "a\x00",
    "a\u200bb",
    "a\u00a0b",
    "x" * 129,
    "{order_id}",
]
OWNED = {"ownership": {"fact": "orders.{order_id}.customer_id"}}


@pytest.mark.parametrize("oid", REAL)
def test_an_id_in_use_finds_its_own_fact_and_no_other(oid):
    facts = {"orders": {oid: {"customer_id": "C-1"}}}
    assert resolve(facts, "orders.{order_id}.customer_id", {"order_id": oid}) == (True, "C-1")
    for near in (oid + " ", oid.lstrip("#") + "#", oid.swapcase() + "1"):
        assert resolve(facts, "orders.{order_id}.customer_id", {"order_id": near}) == (False, None)


@pytest.mark.parametrize("oid", NOT)
@pytest.mark.parametrize(
    "rule",
    [
        OWNED,
        {"tenant": {"fact": "orders.{order_id}.tenant_id"}},
        {"constraints": [{"arg": "order_id", "op": "eq", "fact": "orders.{order_id}.id"}]},
        {"approval": {"when": [{"arg": "n", "op": "gt", "fact": "orders.{order_id}.n"}], "bind": ["n"]}},
    ],
)
def test_what_is_no_id_is_refused_says_why_and_is_not_looked_up(oid, rule):
    """Although a fact lies under it."""
    engine = GuardrailEngine(load_policy({"id": "p", "tools": {"t": {"labels": [], **rule}}}))
    record = {"customer_id": "C-1", "tenant_id": "acme", "id": oid, "n": 1}
    ctx = ExecutionContext(
        session="s",
        tenant="acme",
        authenticated=True,
        principal={"customer_id": "C-1"},
        facts={"orders": {oid: record}},
    )
    d = engine.check_tool("t", {"order_id": oid, "n": 5}, ctx, SessionState())
    assert d.outcome == "BLOCK" and "no fact can be looked up under this order_id" in d.reason
    assert d.missing is None  # or the gateway would ask the system of record for it


def test_a_fact_that_is_only_missing_is_still_asked_for():
    engine = GuardrailEngine(load_policy({"id": "p", "tools": {"t": {"labels": [], **OWNED}}}))
    ctx = ExecutionContext(session="s", authenticated=True, principal={"customer_id": "C-1"})
    d = engine.check_tool("t", {"order_id": "#1001"}, ctx, SessionState())
    assert d.missing == "orders.{order_id}.customer_id" and "not established" in d.reason


@run
async def test_a_refund_of_an_order_with_a_hash_through_the_gateway(env):  # noqa: F811
    """The gateway reads the order itself: the `#` has to arrive in the path of the lookup, not cut it off."""
    mine = {
        "id": "#1001",
        "customer_id": "C-1001",
        "amount": 1200.0,
        "currency": "TRY",
        "status": "delivered",
    }
    orders = [{**mine, "refunded_amount": 0.0}, {**mine, "id": "#1002", "customer_id": "C-2002"}]
    policy = yaml.safe_load((CONFIG.parent / "../src/cs_demo/guardrails.yaml").read_text())
    rule = policy["tools"]["execute_refund"]
    rule["arguments"]["properties"]["order_id"] = {"type": "string"}  # the demo's own ids are ORD-…
    gw, _ = make(env, {"execute_refund": rule})
    await reset("hash-1", "legacy", orders=orders)
    assert (await call(gw, "hash-1", "verify_customer", VERIFY)).status == 200
    sent = gw.upstream_transport.requests

    assert (await call(gw, "hash-1", "execute_refund", refund(100.0, "#1001"))).status == 200
    assert receipts(gw)[-1].payload["facts_read"][0]["status"] == 200
    assert any(r.url.raw_path.endswith(b"/orders/%231001") for r in sent)

    a = await call(gw, "hash-1", "execute_refund", refund(100.0, "#1002"))  # somebody else's
    assert a.status == 403 and json.loads(a.body)["error"]["rule"] in ("authorization", "tenant_boundary")

    before = len(sent)
    a = await call(gw, "hash-1", "execute_refund", refund(100.0, "#1001/../#1002"))
    assert a.status == 403 and "no fact can be looked up" in a.body.decode() and len(sent) == before

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cs_backend.app), base_url="http://b") as c:
        refunds = (await c.get("/sandboxes/hash-1/state")).json()["refunds"]
    assert [r["order_id"] for r in refunds] == ["#1001"]
