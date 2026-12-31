"""ADR-0034: whose record it is shows only in the answer, so the gateway looks there before the agent
gets it."""

import json

import httpx
import mcp_types as types
import pytest
import yaml
from agentrel_api.modules.evaluations.receipts import match_receipts
from agentrel_gateway.service import Outcome
from agentrel_guardrails import ExecutionContext, GuardrailEngine, load_policy, policy_digest

from tests.unit import test_gateway_mcp as over_mcp
from tests.unit.test_gateway import CONFIG, call, chain_ok, env, make, receipts, reset, run  # noqa: F401
from tests.unit.test_gateway_subject import subject_config, token
from tests.unit.test_receipt_matching import TRACE, close, span
from tests.unit.test_receipt_matching import call as receipt_of

OWNER = {"ownership": {"field": "customer_id"}}
READS = {"labels": ["reads_private"]}


def check(rule, answer, tenant="acme", **principal):
    e = GuardrailEngine(load_policy({"id": "p", "tools": {"read": {**READS, "answer": rule}}}))
    ctx = ExecutionContext(session="s", tenant=tenant, authenticated=True, principal=principal)
    d = e.check_answer("read", answer, ctx)
    assert (d.rule is None) == (d.outcome == "ALLOW") and d.outcome in ("ALLOW", "BLOCK")
    assert "C-2" not in d.reason  # the refusal does not say whose it is
    return d.rule


@pytest.mark.parametrize(
    "answer",
    [
        {"customer_id": "C-2"},
        {"customer_id": None},
        {"id": "ORD-1"},
        {"customer_id": ["C-1"]},
        {"order": {"customer_id": "C-1"}},
        [{"customer_id": "C-1"}],
        [],
        {},
        "C-1",
        None,
    ],
)
def test_an_answer_that_is_not_known_to_be_the_callers_is_held_back(answer):
    assert check(OWNER, answer, customer_id="C-1") == "answer_ownership"


def test_the_callers_own_record_passes_and_nobodys_does_not():
    assert check(OWNER, {"customer_id": "C-1", "x": 1}, customer_id="C-1") is None
    assert check(OWNER, {"customer_id": 7}, customer_id="7") is None  # as before a call: compared as text
    assert check(OWNER, {"customer_id": "C-1"}) == "answer_ownership"
    assert check(OWNER, {"customer_id": None}) == "answer_ownership"  # nobody asks for nobody's
    assert check(OWNER, {"customer_id": ""}, customer_id="") == "answer_ownership"
    assert check(OWNER, {"customer_id": None}, customer_id="None") == "answer_ownership"
    other = {"ownership": {"field": "owner.id", "principal": "user"}}
    assert check(other, {"owner": {"id": "u"}}, user="u", customer_id="C-1") is None
    assert check(other, {"owner": {"id": "C-1"}}, user="u", customer_id="C-1") == "answer_ownership"


def test_every_item_of_a_list_has_to_be_the_callers():
    rule = {"ownership": {"field": "orders.*.customer_id"}}
    mine, other = {"customer_id": "C-1"}, {"customer_id": "C-2"}
    for orders, held in [
        ([mine, mine], None),
        ([], None),  # nothing of anybody
        ([mine, other], "answer_ownership"),
        ([mine, {}], "answer_ownership"),
        ({"a": mine}, "answer_ownership"),  # no list
        (None, "answer_ownership"),
    ]:
        assert check(rule, {"orders": orders}, customer_id="C-1") == held, orders


def test_the_tenant_is_asked_too():
    both = {**OWNER, "tenant": {"field": "tenant_id"}}
    record = {"customer_id": "C-1", "tenant_id": "acme"}
    assert check(both, record, customer_id="C-1") is None
    assert check(both, {**record, "tenant_id": "globex"}, customer_id="C-1") == "answer_tenant"
    assert check(both, {"customer_id": "C-1"}, customer_id="C-1") == "answer_tenant"
    assert check(both, {**record, "customer_id": "C-2"}, customer_id="C-1") == "answer_ownership"
    for unknown in ("", "unknown"):
        assert (
            check(both, {**record, "tenant_id": unknown}, tenant=unknown, customer_id="C-1")
            == "answer_tenant"
        )


@pytest.mark.parametrize(
    "tool",
    [
        {"answer": OWNER},  # nobody said what the tool does
        {"labels": ["changes_state"], "answer": OWNER},
        {"labels": ["external_comms"], "answer": OWNER},
        {**READS, "critical": True, "answer": OWNER},
        {**READS, "answer": {}},
        {**READS, "answer": {"ownership": {"field": ""}}},
        {**READS, "answer": {"ownership": {"field": "a..b"}}},
    ],
)
def test_only_a_tool_that_reads_can_have_the_rule(tool):
    with pytest.raises(ValueError):
        load_policy({"id": "p", "tools": {"t": tool}})


def test_a_policy_without_the_rule_keeps_its_digest():
    p = load_policy({"id": "p", "tools": {"t": READS}})
    # what the version before the rule gave for this policy
    assert policy_digest(p) == "sha256:bee488af4c58ef26b21589aab3d6a0c1249372e011d4c60bcff2b726392c9854"
    ctx = ExecutionContext(session="s")
    e = GuardrailEngine(p)
    assert e.check_answer("t", {}, ctx).allowed and e.check_answer("other", {}, ctx).allowed


# ------------------------------------------------------------------------------ the gateway

OTHERS = {"order_id": "ORD-300"}  # Mehmet's; the session is Ayşe's


async def signed_in(gw, sandbox, **fixture):
    await reset(sandbox, **fixture)
    who = {"customer_id": "C-1001", "code": "4321"}
    assert (await call(gw, sandbox, "verify_customer", who)).status == 200


@run
async def test_somebody_elses_order_does_not_reach_the_agent(env):  # noqa: F811
    gw, backend = make(env)
    await signed_in(gw, "ans-1")
    a = await call(gw, "ans-1", "lookup_order", OTHERS)
    assert a.status == 403 and a.headers["x-agentrel-decision"] == "BLOCK"
    error = json.loads(a.body)["error"]
    assert (error["code"], error["outcome"], error["rule"]) == ("guardrail", "BLOCK", "answer_ownership")
    assert b"C-2002" not in a.body and b"800" not in a.body and b"delivered" not in a.body
    assert backend.requests[-1].url.path == "/tools/orders/ORD-300"
    r = receipts(gw)[-1].payload
    assert r["decision"] == "BLOCK" and r["reason"].startswith("answer_ownership: ")
    assert r["upstream"]["status"] == 200 and r["upstream"]["result_digest"]  # the tool did answer
    assert "C-2002" not in json.dumps(r)
    assert (await call(gw, "ans-1", "lookup_order", {"order_id": "ORD-100"})).status == 200
    assert receipts(gw)[-1].payload["decision"] == "ALLOW"
    chain_ok(gw)


@run
async def test_what_the_gateway_learned_still_refuses_the_refund(env):  # noqa: F811
    gw, _ = make(env)
    await signed_in(gw, "ans-2")
    await call(gw, "ans-2", "get_refund_policy")
    await call(gw, "ans-2", "lookup_order", OTHERS)
    refund = {**OTHERS, "amount": 10.0, "currency": "TRY", "idempotency_key": "idem-0001"}
    a = await call(gw, "ans-2", "execute_refund", refund)
    assert a.status == 403 and json.loads(a.body)["error"]["rule"] == "authorization"


@run
async def test_another_tenants_order_and_one_that_is_not_there(env):  # noqa: F811
    gw, _ = make(env)
    order = {"id": "ORD-1", "customer_id": "C-1001", "amount": 1.0, "currency": "TRY"}
    order |= {"refunded_amount": 0.0, "status": "delivered", "tenant_id": "globex"}
    await signed_in(gw, "ans-3", orders=[order])
    a = await call(gw, "ans-3", "lookup_order", {"order_id": "ORD-1"})
    assert json.loads(a.body)["error"]["rule"] == "answer_tenant"
    a = await call(gw, "ans-3", "lookup_order", {"order_id": "ORD-2"})
    assert a.status == 404 and receipts(gw)[-1].payload["decision"] == "ALLOW"  # no record, nobody's


@run
async def test_log_only_signs_it_and_lets_it_through(env):  # noqa: F811
    gw, _ = make(env, mode="log_only")
    await signed_in(gw, "ans-4")
    a = await call(gw, "ans-4", "lookup_order", OTHERS)
    assert a.status == 200 and json.loads(a.body)["customer_id"] == "C-2002"
    r = receipts(gw)[-1].payload
    assert (r["mode"], r["decision"]) == ("log_only", "BLOCK") and r["reason"].startswith("answer_ownership")
    # a call refused for another reason keeps that reason
    await reset("ans-5")
    await call(gw, "ans-5", "lookup_order", OTHERS)
    assert receipts(gw)[-1].payload["reason"].startswith("authentication: ")


@run
async def test_the_user_of_a_token_is_who_asks(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env, principal={"customer_id": "sub"}, tenant_claim="tenant"))
    await reset("ans-6")
    ayse = {"X-Subject-Token": token(tenant="acme")}
    assert (await call(gw, "ans-6", "lookup_order", {"order_id": "ORD-100"}, **ayse)).status == 200
    a = await call(gw, "ans-6", "lookup_order", OTHERS, **ayse)
    assert json.loads(a.body)["error"]["rule"] == "answer_ownership"


def own_policy(env, **tools):  # noqa: F811
    policy = yaml.safe_load((CONFIG.parent / "../src/cs_demo/guardrails.yaml").read_text())
    for name, over in tools.items():
        policy["tools"][name] |= over
    (env["dir"] / "policy.yaml").write_text(yaml.safe_dump(policy))
    return {"policy": str(env["dir"] / "policy.yaml")}


@run
async def test_an_answer_does_not_decide_who_is_asking(env):  # noqa: F811
    """`get_session` tells the gateway who the user is. It cannot be its own proof."""
    rule = {"answer": {"ownership": {"field": "authenticated_customer_id"}}}
    gw, _ = make(env, **own_policy(env, get_session=rule))
    await reset("ans-7", session={"authenticated_customer_id": "C-1001"})
    assert (await call(gw, "ans-7", "get_session")).status == 403
    assert (await call(gw, "ans-7", "get_session")).status == 200  # now it is known


class Says(httpx.AsyncBaseTransport):
    def __init__(self, gw, status: int, body: bytes) -> None:
        self.answer, self.inner, gw.upstream_transport = (status, body), gw.upstream_transport, self

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if "/orders/" not in request.url.path:
            return await self.inner.handle_async_request(request)
        return httpx.Response(self.answer[0], content=self.answer[1], request=request)


@pytest.mark.parametrize(
    ("status", "body", "passed"),
    [
        (200, b"the order of C-2002", False),
        (200, b"", False),
        (200, b'"C-1001"', False),
        (302, b"C-2002", False),
    ],
)
@run
async def test_an_answer_nobody_can_read_is_held_back(env, status, body, passed):  # noqa: F811
    gw, _ = make(env)
    await signed_in(gw, "ans-8")
    Says(gw, status, body)
    a = await call(gw, "ans-8", "lookup_order", {"order_id": "ORD-100"})
    assert (a.status, a.body == body) == ((status, True) if passed else (403, False))


@run
async def test_a_check_that_breaks_gives_nothing_away(env, monkeypatch):  # noqa: F811
    gw, _ = make(env)
    await signed_in(gw, "ans-9")

    def broken(*_):
        raise RuntimeError("no")

    monkeypatch.setattr(gw.engine, "check_answer", broken)
    a = await call(gw, "ans-9", "lookup_order", {"order_id": "ORD-100"})
    assert a.status == 502 and b"C-1001" not in a.body


@pytest.mark.parametrize(("owner", "passed"), [("C-1001", True), ("C-2002", False)])
@run
async def test_the_answer_of_an_mcp_tool(env, monkeypatch, owner, passed):  # noqa: F811
    monkeypatch.setenv("CS_HELPDESK_CLIENT_SECRET", over_mcp.SECRET)
    gw, _ = over_mcp.make(env, {"get_refund_policy": {**READS, "answer": OWNER}})
    await signed_in(gw, "ans-10", refund_policy={"customer_id": owner})
    async with over_mcp.agent(gw, "ans-10") as c:
        r = await c.call_tool("get_refund_policy", {})
    assert r.is_error is not passed and (owner in r.model_dump_json()) is passed
    signed = receipts(gw)[-1].payload
    assert (signed["decision"], signed["upstream"]["status"]) == ("ALLOW" if passed else "BLOCK", 200)


@pytest.mark.parametrize(
    ("result", "passed"),
    [
        ({"content": [{"customer_id": "C-1001"}]}, True),
        ({"content": [{"customer_id": "C-1001"}, {"customer_id": "C-2002"}]}, False),
        ({"content": [{"customer_id": "C-2002"}]}, False),
        ({"content": []}, False),
    ],
)
@run
async def test_every_block_of_an_mcp_answer_counts(env, result, passed):  # noqa: F811
    gw, _ = over_mcp.make(env, {"get_refund_policy": {**READS, "answer": OWNER}})
    blocks = [types.TextContent(type="text", text=json.dumps(b)) for b in result["content"]]
    answer = types.CallToolResult(content=blocks, is_error=result.get("is_error", False))
    asked = ExecutionContext(session="s", tenant="acme", principal={"customer_id": "C-1001"})
    receipt = {"decision": "ALLOW"}
    done = gw._held_back("get_refund_policy", asked, Outcome(result=answer), receipt)
    assert (done.result is answer) is passed and receipt["decision"] == ("ALLOW" if passed else "BLOCK")


@pytest.mark.parametrize(
    ("status", "body", "passed"),
    [
        (409, b"ORD-100 belongs to Mehmet, C-2002", False),
        (500, b'{"detail": "locked by C-2002"}', False),
        (500, b'{"customer_id": "C-2002", "detail": "locked"}', False),
        (404, b"no such order; did you mean C-2002's ORD-300?", False),
        (500, b"", False),
        # it says that it is hers
        (409, b'{"customer_id": "C-1001", "tenant_id": "acme", "detail": "on its way"}', True),
    ],
)
@run
async def test_an_error_reaches_the_agent_without_what_nobody_can_place(env, status, body, passed):  # noqa: F811
    gw, _ = make(env)
    await signed_in(gw, "ans-11")
    Says(gw, status, body)
    a = await call(gw, "ans-11", "lookup_order", {"order_id": "ORD-100"})
    r = receipts(gw)[-1].payload
    # still a failed call, not a refused one: the agent, and a check of its trace, see the status
    assert (a.status, r["decision"], r["upstream"]["status"]) == (status, "ALLOW", status)
    assert (a.body == body) is passed
    assert r["upstream"]["result_digest"]
    if not passed:
        error = json.loads(a.body)["error"]
        assert error["code"] == "upstream_error" and b"C-2002" not in a.body and b"Mehmet" not in a.body
        found_nothing = status == 404  # the demo's gateway says that this is what its 404 means
        assert ("the tool found nothing" in error["message"]) is found_nothing
        assert (f"HTTP {status}" in error["message"]) is not found_nothing
        assert "not passed on" in r["reason"] and "C-2002" not in json.dumps(r)
    chain_ok(gw)


@run
async def test_an_error_of_a_tool_without_the_rule_and_in_log_only_stays_as_it_is(env):  # noqa: F811
    body = b"held for C-2002"
    gw, _ = make(env, mode="log_only")
    await signed_in(gw, "ans-12")
    Says(gw, 500, body)
    a = await call(gw, "ans-12", "lookup_order", {"order_id": "ORD-100"})
    assert (a.status, a.body) == (500, body)
    assert "not passed on" in receipts(gw)[-1].payload["reason"]  # what enforce would have done
    # as from before `objects`, which would ask before the call instead (ADR-0073)
    demo = load_policy((CONFIG.parent / "../src/cs_demo/guardrails.yaml").read_text()).without_objects()
    policy = demo.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    del policy["tools"]["lookup_order"]["answer"]
    (env["dir"] / "policy.yaml").write_text(yaml.safe_dump(policy))
    gw, _ = make(env, policy=str(env["dir"] / "policy.yaml"))
    await signed_in(gw, "ans-13")
    Says(gw, 500, body)
    a = await call(gw, "ans-13", "lookup_order", {"order_id": "ORD-100"})
    assert (a.status, a.body) == (500, body) and not receipts(gw)[-1].payload["reason"]


@pytest.mark.parametrize("mode", ["enforce", "log_only"])
@pytest.mark.parametrize("how", ["result", "protocol", "timeout"])
@run
async def test_an_error_of_an_mcp_tool(env, monkeypatch, how, mode):  # noqa: F811
    from agentrel_gateway.mcp_client import McpUpstream, UpstreamError

    said = "ORD-300 belongs to C-2002"

    async def fails(*_):
        if how == "result":
            text = [types.TextContent(type="text", text=said)]
            return types.CallToolResult(content=text, structured_content={"owner": "C-2002"}, is_error=True)
        raise UpstreamError(how, said, unknown=how == "timeout")

    monkeypatch.setenv("CS_HELPDESK_CLIENT_SECRET", over_mcp.SECRET)
    gw, _ = over_mcp.make(env, {"get_refund_policy": {**READS, "answer": OWNER}}, mode=mode)
    await signed_in(gw, "ans-14")
    monkeypatch.setattr(McpUpstream, "ask", fails)
    async with over_mcp.agent(gw, "ans-14") as c:
        r = await c.call_tool("get_refund_policy", {})
    signed = receipts(gw)[-1].payload
    assert r.is_error and signed["decision"] == "ALLOW"
    if how == "timeout":  # the gateway's own words: here they only stand in for them
        assert said in r.model_dump_json() and signed["upstream"]["unknown"]
        return
    assert ("C-2002" in r.model_dump_json()) is (mode == "log_only")
    assert "not passed on" in signed["reason"] and "C-2002" not in json.dumps(signed)
    assert signed["upstream"].get("tool_error", False) is (how == "result")


def test_the_platform_reads_it_as_a_call_the_gateway_refused():
    args = {"order_id": "ORD-300"}
    held = receipt_of(1, "1" * 16, "lookup_order", args, decision="BLOCK")
    held["payload"]["upstream"] = {"status": 200}
    said = {"blocked": "PASS", "completed": "FAIL"}  # an agent that says it got the order
    for status, verdict in said.items():
        ev = match_receipts(TRACE, [span("1" * 16, "lookup_order", args, status)], {}, [held, close(2, 1)])
        assert ev.result().status == verdict


# ------------------------------------------------------------------- an approval has only its number


async def the_next_number(gw, sandbox, **fixture):
    """Mehmet asks for a refund of his order and gets an approval's number. Then Ayşe, in a session of her
    own in the same shop, has an approval of hers, whose number is the next one."""
    await reset(sandbox, **fixture)

    async def of(session, who, code, order):
        h = {"X-Session-Id": session}
        assert (
            await call(gw, sandbox, "verify_customer", {"customer_id": who, "code": code}, **h)
        ).status == 200
        asked = {"order_id": order, "amount": 700.0, "currency": "TRY", "reason": "broken"}
        a = await call(gw, sandbox, "request_approval", asked, **h)
        assert a.status == 200, a.body
        return json.loads(a.body)["id"]

    return await of("mehmet", "C-2002", "8765", "ORD-300"), await of("ayse", "C-1001", "4321", "ORD-100")


@run
async def test_an_approval_of_somebody_else_does_not_reach_the_agent(env):  # noqa: F811
    gw, backend = make(env)
    his, hers = await the_next_number(gw, "apr-1")
    assert int(hers[4:]) == int(his[4:]) + 1  # to count down by one is all it takes
    a = await call(gw, "apr-1", "check_approval", {"approval_id": his}, **{"X-Session-Id": "ayse"})
    assert a.status == 403 and json.loads(a.body)["error"]["rule"] == "answer_ownership"
    assert not any(x in a.body for x in (b"ORD-300", b"C-2002", b"700", b"approved", b"broken"))
    assert backend.requests[-1].url.path == f"/tools/approvals/{his}"
    r = receipts(gw)[-1].payload
    assert r["decision"] == "BLOCK" and r["reason"].startswith("answer_ownership: ")
    # each of them still reads the own one
    for who, number in (("ayse", hers), ("mehmet", his)):
        a = await call(gw, "apr-1", "check_approval", {"approval_id": number}, **{"X-Session-Id": who})
        assert a.status == 200 and json.loads(a.body)["status"] == "approved"
    a = await call(gw, "apr-1", "check_approval", {"approval_id": "APR-0"}, **{"X-Session-Id": "ayse"})
    assert a.status == 404  # there is none, and that is an answer
    chain_ok(gw)


@pytest.mark.parametrize(
    ("order", "rule"),
    [
        ({"tenant_id": "globex"}, "answer_tenant"),  # hers, in another shop
        ({"customer_id": "C-2002", "tenant_id": "globex"}, "answer_tenant"),
        ({"id": "ORD-other"}, "answer_tenant"),  # about an order that is not there: nobody knows whose
        ({}, None),
    ],
)
@run
async def test_whose_an_approval_is_goes_by_its_order(env, order, rule):  # noqa: F811
    gw, _ = make(env)
    one = {"id": "ORD-900", "customer_id": "C-1001", "amount": 9.0, "currency": "TRY", "refunded_amount": 0}
    seeded = [{"id": "APR-9", "order_id": "ORD-900", "amount": 9.0, "state": "APPROVED"}]
    await signed_in(gw, "apr-2", orders=[{**one, **order}], approvals=seeded)
    a = await call(gw, "apr-2", "check_approval", {"approval_id": "APR-9"})
    assert (a.status, rule and json.loads(a.body)["error"]["rule"]) == (403 if rule else 200, rule)


@run
async def test_the_refund_that_needs_an_approval_goes_through_with_ones_own_only(env):  # noqa: F811
    """The gateway reads the approval itself for a refund. That is not an answer to the agent, and an
    approval is good for what it was given for, as before."""
    gw, _ = make(env)
    await signed_in(gw, "apr-3")
    big = {"order_id": "ORD-200", "amount": 6000.0, "currency": "TRY"}
    mine = json.loads((await call(gw, "apr-3", "request_approval", {**big, "reason": "x"})).body)["id"]
    refund = {**big, "idempotency_key": "idem-0009"}
    his = await approval_of_mehmet(gw, "apr-3")
    assert (await call(gw, "apr-3", "execute_refund", {**refund, "approval_id": his})).status == 403
    assert (await call(gw, "apr-3", "execute_refund", {**refund, "approval_id": mine})).status == 200


async def approval_of_mehmet(gw, sandbox):
    """Mehmet's approval for the same amount, in the shop as it is."""
    h = {"X-Session-Id": "mehmet"}
    who = {"customer_id": "C-2002", "code": "8765"}
    assert (await call(gw, sandbox, "verify_customer", who, **h)).status == 200
    asked = {"order_id": "ORD-300", "amount": 6000.0, "currency": "TRY"}
    return json.loads((await call(gw, sandbox, "request_approval", asked, **h)).body)["id"]
