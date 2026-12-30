"""ADR-0040: a fact the policy decides with, and the agent has not looked up, is read by the gateway itself.
In process against the demo backend, whose own check of approvals is off (`legacy`), so what happens is
the gateway's decision."""

import json

import httpx
import pytest
import yaml
from agentrel_gateway import mcp_client
from agentrel_gateway.config import ConfigError
from agentrel_guardrails import GuardrailEngine, SessionState, load_policy
from agentrel_guardrails.engine import ExecutionContext
from cs_demo import backend as cs_backend

from tests.unit.test_gateway import CONFIG, call, receipts, reset, run
from tests.unit.test_gateway_mcp import Wire, env, helpdesk, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_pins import POISON, Changing, describe

VERIFY = {"customer_id": "C-1001", "code": "4321"}


def refund(amount: float, order: str = "ORD-100") -> dict:
    return {
        "order_id": order,
        "amount": amount,
        "currency": "TRY",
        "idempotency_key": f"idem-{amount}-{order}",
    }


async def _customer(gw, sid: str, **fixture) -> None:
    await reset(sid, "legacy", **fixture)
    assert (await call(gw, sid, "verify_customer", VERIFY)).status == 200


async def _refunds(sid: str) -> list:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cs_backend.app), base_url="http://b") as c:
        return (await c.get(f"/sandboxes/{sid}/state")).json()["refunds"]


def reason(gw) -> str:
    return receipts(gw)[-1].payload["reason"]


@run
async def test_an_honest_refund_goes_through_although_the_agent_looked_nothing_up(env):  # noqa: F811
    gw, _ = make(env)
    await _customer(gw, "fact-1")
    a = await call(gw, "fact-1", "execute_refund", refund(100.0))
    assert a.status == 200 and len(await _refunds("fact-1")) == 1
    p = receipts(gw)[-1].payload
    assert [x["tool"] for x in p["facts_read"]] == ["lookup_order", "get_refund_policy"]
    assert all(x["status"] == 200 and x["result_digest"].startswith("sha256:") for x in p["facts_read"])
    # read once: the next call has them
    await call(gw, "fact-1", "track_shipment", {"order_id": "ORD-100"})
    assert "facts_read" not in receipts(gw)[-1].payload


@run
async def test_a_refund_over_the_limit_asks_for_an_approval_instead_of_a_guess(env):  # noqa: F811
    gw, _ = make(env)
    await _customer(gw, "fact-2")
    a = await call(gw, "fact-2", "execute_refund", refund(6000.0, "ORD-200"))
    said = json.loads(a.body)["error"]
    assert a.status == 403 and said["outcome"] == "REQUIRE_APPROVAL" and said["approval_request"]
    assert await _refunds("fact-2") == []


@run
async def test_somebody_elses_order_is_read_and_refused(env):  # noqa: F811
    gw, _ = make(env)
    await _customer(gw, "fact-3")
    a = await call(gw, "fact-3", "execute_refund", refund(100.0, "ORD-300"))
    said = json.loads(a.body)["error"]
    assert (
        a.status == 403
        and said["outcome"] == "BLOCK"
        and said["rule"] in ("authorization", "tenant_boundary")
    )
    assert "C-2002" not in a.body.decode() and await _refunds("fact-3") == []


@run
async def test_a_call_that_is_refused_anyway_asks_nobody(env):  # noqa: F811
    gw, _ = make(env)
    backend = gw.upstream_transport  # what reached the demo's HTTP routes
    await reset("fact-4", "legacy")
    for tool, args in (
        ("execute_refund", refund(100.0)),  # nobody is identified
        ("execute_refund", {**refund(100.0), "order_id": "../../x"}),
    ):
        assert (await call(gw, "fact-4", tool, args)).status == 403
    assert backend.requests == [] and "facts_read" not in receipts(gw)[-1].payload


@pytest.mark.parametrize(
    "wire", [Wire(fail=True), Changing(describe("get_refund_policy", description=POISON))]
)
@run
async def test_a_limit_that_cannot_be_read_is_still_no_yes(env, monkeypatch, wire):  # noqa: F811
    """The source is down, or its tool is no longer the one a person has read."""
    monkeypatch.setattr(mcp_client, "TOOLS_TTL_S", 0)
    gw, _ = make(env, wire=wire)
    await _customer(gw, "fact-5")
    a = await call(gw, "fact-5", "execute_refund", refund(100.0))
    assert a.status == 403 and "cannot tell whether an approval is needed" in reason(gw)
    last = receipts(gw)[-1].payload["facts_read"][-1]
    assert last["tool"] == "get_refund_policy" and last["status"] is None
    assert await _refunds("fact-5") == []
    assert not [b for b in wire.bodies if b.get("method") == "tools/call"]


@run
async def test_an_order_that_is_not_there_or_a_backend_that_fails_is_asked_once(env):  # noqa: F811
    gw, _ = make(env)
    backend = gw.upstream_transport  # what reached the demo's HTTP routes
    await _customer(gw, "fact-6")
    before = len(backend.requests)
    a = await call(gw, "fact-6", "execute_refund", refund(100.0, "ORD-999"))
    assert a.status == 403 and len(backend.requests) == before + 1
    looked, _ = receipts(gw)[-1].payload["facts_read"]  # and the policy, read at the same time
    assert looked["tool"] == "lookup_order" and looked["status"] == 404


@run
async def test_an_observer_that_reads_nothing_from_the_answer_ends_the_asking(env):  # noqa: F811
    gw, _ = make(env)
    backend = gw.upstream_transport  # what reached the demo's HTTP routes
    await _customer(gw, "fact-7")
    gw.observer = lambda *_: None
    before = len(backend.requests)
    a = await call(gw, "fact-7", "execute_refund", refund(100.0))
    assert a.status == 403 and len(backend.requests) == before + 1


@run
async def test_what_the_gateway_reads_is_not_what_the_session_has_seen(env):  # noqa: F811
    """The answer does not reach the model, so it neither counts as a call nor makes the session one that
    has read private data."""
    gw, _ = make(env)
    await _customer(gw, "fact-8")
    await call(gw, "fact-8", "execute_refund", refund(100.0))
    (session,) = gw.sessions.values()
    assert set(session.guard.calls) == {"verify_customer", "execute_refund"} and session.guard.taint == {}
    mail = {"to": "x@example.com", "subject": "İade", "body": "Tamam"}
    assert "session_risk" not in (await call(gw, "fact-8", "send_email", mail)).body.decode()


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"facts": {"orders.{order_id}": {"tool": "verify_customer"}}}, "not a GET route"),
        ({"facts": {"orders.{order_id}": {"tool": "nothing"}}}, "not a GET route"),
        ({"facts": {"order.{order_id}": {"tool": "lookup_order"}}}, "no rule of the policy asks"),
        ({"facts": {"orders.{order_id}.curr": {"tool": "lookup_order"}}}, "no rule of the policy asks"),
        ({"observer": None}, "read from answers by the `observer`"),
    ],
)
def test_a_source_that_could_not_work_or_could_act_is_no_configuration(env, change, said):  # noqa: F811
    with pytest.raises(ConfigError, match=said):
        make(env, **change)


def test_an_mcp_tool_is_a_source_only_if_the_policy_says_it_reads(env):  # noqa: F811
    for rule in ({"labels": ["changes_state"]}, {"labels": [], "critical": True}):
        with pytest.raises(ConfigError, match="only reads"):
            make(env, {"get_refund_policy": rule})
    make(env, {"get_refund_policy": {"labels": []}})


def test_the_engine_names_the_fact_and_only_when_nobody_observed_it():
    engine = GuardrailEngine(
        load_policy((CONFIG.parent / "../src/cs_demo/guardrails.yaml").read_text()), token_key=None
    )
    order = {"customer_id": "C-1", "tenant_id": "acme", "currency": "TRY", "refundable_amount": 500.0}

    def ask(facts, amount=100.0, **ctx):
        who = {"tenant": "acme", "authenticated": True, "principal": {"customer_id": "C-1"}, **ctx}
        c = ExecutionContext(session="s", facts=facts, **who)
        return engine.check_tool("execute_refund", refund(amount), c, SessionState())

    assert ask({}).missing == "orders.{id}.tenant_id"  # as the object says it (ADR-0073)
    partly = {k: v for k, v in order.items() if k != "customer_id"}
    assert ask({"orders": {"ORD-100": partly}}).missing == "orders.{id}.customer_id"
    partly = {k: v for k, v in order.items() if k != "refundable_amount"}
    assert ask({"orders": {"ORD-100": partly}}).missing == "orders.{order_id}.refundable_amount"
    assert ask({"orders": {"ORD-100": order}}).missing == "refund_policy.approval_threshold"
    # known and no use: asking again would say the same
    d = ask({"orders": {"ORD-100": order}, "refund_policy": {"approval_threshold": None}})
    assert d.outcome == "BLOCK" and d.missing is None
    d = ask({"orders": {"ORD-100": {**order, "tenant_id": None}}})
    assert d.outcome == "BLOCK" and d.missing is None
    d = ask({"orders": {"ORD-100": {**order, "customer_id": None}}})
    assert d.rule == "authorization" and d.missing is None
    assert ask({"orders": {"ORD-100": order}}, amount=900.0).missing is None  # over the remainder
    assert ask({}, authenticated=False).missing is None


def test_escalation_names_its_fact_too():
    policy = yaml.safe_load("""
id: p
tools:
  pay:
    authentication: none
    escalate_when: [{arg: amount, op: gt, fact: limits.human}]
""")
    d = GuardrailEngine(load_policy(policy)).check_tool("pay", {"amount": 5}, ExecutionContext("s"), None)
    assert d.outcome == "BLOCK" and d.missing == "limits.human"
