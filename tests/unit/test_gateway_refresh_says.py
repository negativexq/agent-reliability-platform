"""ADR-0049: a refusal says when it is about something that changed since the session looked. A real model
that only heard "the amount is too high" told the customer that nothing was refunded, and it was."""

import asyncio
import json

import httpx
import pytest
from agentrel_gateway.service import _NOTHING, _at
from cs_demo import backend as cs_backend

from tests.unit.test_gateway import call, run
from tests.unit.test_gateway_mcp import env, helpdesk, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import (
    FRESH,
    MANY,
    ORDER,
    POLICY,
    REFUND,
    SOURCES,
    VERIFY,
    elsewhere,
    last,
    lose_the_answer,
    refund,
    refunded,
    start,
)

LOOK = "returned earlier in this session has changed since: look again before you answer"


def order(sid: str) -> dict:
    return next(o for o in cs_backend._sandbox(sid)["orders"] if o["id"] == "ORD-100")


def said(answer) -> str:
    return json.loads(answer.body)["error"]["reason"]


@run
async def test_a_refund_somebody_else_made_is_a_change(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-1")
    await elsewhere("say-1")
    why = said(await call(gw, "say-1", "execute_refund", refund()))
    assert why == f"amount exceeds the refundable remainder; what lookup_order {LOOK}"
    assert last(gw)["reason"] == f"business_constraint:amount: {why}"
    # nothing of the order is in it: the receipt goes to the platform
    assert not any(x in last(gw)["reason"] for x in ("ORD-100", "C-1001", "200", "1000", "1200"))
    assert await refunded("say-1") == 1000.0


@run
async def test_an_agent_that_looks_again_can_pay_what_is_left(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-2")
    await elsewhere("say-2")
    assert LOOK in said(await call(gw, "say-2", "execute_refund", refund()))
    seen = json.loads((await call(gw, "say-2", "lookup_order", ORDER)).body)
    assert seen["refunded_amount"] == 1000.0
    assert LOOK not in said(await call(gw, "say-2", "execute_refund", refund(900.0)))  # it knows by now
    assert (await call(gw, "say-2", "execute_refund", refund(200.0))).status == 200


@run
async def test_too_much_from_the_start_is_no_change(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-3")
    assert said(await call(gw, "say-3", "execute_refund", refund(5000.0))) == (
        "amount exceeds the refundable remainder"
    )


@run
async def test_a_session_that_never_looked_is_told_nothing(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-4", look=False)
    await elsewhere("say-4")
    assert LOOK not in said(await call(gw, "say-4", "execute_refund", refund()))


@run
async def test_only_what_the_refusal_is_about(env):  # noqa: F811
    """The threshold changed too, or alone: it is not why the amount is too high."""
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-5")
    cs_backend._sandbox("say-5")["refund_policy"]["approval_threshold"] = 500
    assert LOOK not in said(await call(gw, "say-5", "execute_refund", refund(5000.0)))
    await start(gw, "say-6")
    order("say-6")["customer_email"] = "new@example.test"
    assert LOOK not in said(await call(gw, "say-6", "execute_refund", refund(5000.0)))
    await start(gw, "say-7")
    order("say-7")["currency"] = "EUR"  # looked at after the amount
    assert LOOK not in said(await call(gw, "say-7", "execute_refund", refund(5000.0)))


@run
async def test_a_lowered_threshold_is_a_change_of_the_policy(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-8")
    cs_backend._sandbox("say-8")["refund_policy"]["approval_threshold"] = 500
    a = await call(gw, "say-8", "execute_refund", refund())
    assert json.loads(a.body)["error"]["outcome"] == "REQUIRE_APPROVAL"
    assert said(a).endswith(f"; what get_refund_policy {LOOK}")


@pytest.mark.parametrize("field, value", [("customer_id", "C-2002"), ("tenant_id", "other")])
@run
async def test_nobody_hears_that_an_order_is_somebody_elses_now(env, field, value):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-9")
    order("say-9")[field] = value
    await elsewhere("say-9")
    a = await call(gw, "say-9", "execute_refund", refund())
    assert a.status == 403 and "changed" not in said(a)


@run
async def test_what_cannot_be_read_is_not_called_a_change(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-10")
    inner = gw.upstream_transport.inner

    class Down(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if "/tools/orders" in request.url.path:
                return httpx.Response(500, json={}, request=request)
            return await inner.handle_async_request(request)

    gw.upstream_transport.inner = Down()
    a = await call(gw, "say-10", "execute_refund", refund())
    assert a.status == 403 and "changed" not in said(a)


@run
async def test_an_answer_that_lacks_the_limit_is_not_called_a_change(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-18")
    del cs_backend._sandbox("say-18")["refund_policy"]["approval_threshold"]
    why = said(await call(gw, "say-18", "execute_refund", refund()))
    assert "cannot tell whether an approval is needed" in why and "changed" not in why


@run
async def test_a_proven_retry_that_is_refused_is_not_sent_to_look(env):  # noqa: F811
    """The approval is used up, and that is no change of the order."""
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-19")
    assert (await call(gw, "say-19", "execute_refund", refund())).status == 200
    gw.engine.policy.tools["execute_refund"].approval.when[0].fact = None
    gw.engine.policy.tools["execute_refund"].approval.when[0].value = 500
    why = said(await call(gw, "say-19", "execute_refund", refund()))
    assert "has changed" not in why and why.endswith("was carried out")


@run
async def test_a_source_the_agent_may_not_ask_is_not_named(env):  # noqa: F811
    """The gateway reads the order for itself. The agent would be sent to a tool that refuses it."""
    policy = {k: v for k, v in POLICY["tools"].items() if k != "lookup_order"}
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-11")
    del gw.engine.policy.tools["lookup_order"]
    assert set(policy) == set(gw.engine.policy.tools)
    await elsewhere("say-11")
    a = await call(gw, "say-11", "execute_refund", refund())
    assert a.status == 403 and "changed" not in said(a)


@run
async def test_without_refresh_nothing_is_added(env):  # noqa: F811
    gw, _ = make(env, facts=SOURCES)
    await start(gw, "say-12")
    await elsewhere("say-12")
    assert (await call(gw, "say-12", "execute_refund", refund(5000.0))).status == 403
    assert "changed" not in last(gw)["reason"]


@run
async def test_a_retry_hears_first_that_it_was_done(env):  # noqa: F811
    """Its own refund is the change. Told to look again it would find it, but it is told so at once."""
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-13")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "say-13", "execute_refund", refund())).status == 504
    gw, _ = make(env, facts=FRESH)  # a restart: the facts of the first try are gone
    await call(gw, "say-13", "verify_customer", VERIFY)
    why = said(await call(gw, "say-13", "execute_refund", refund()))
    assert "has changed" not in why and why.endswith(
        "an earlier call with this idempotency key was carried out"
    )


@run
async def test_a_second_refund_after_the_agents_own(env):  # noqa: F811
    gw, _ = make(env, {"execute_refund": MANY}, facts=FRESH)
    await start(gw, "say-14")
    assert (await call(gw, "say-14", "execute_refund", refund())).status == 200
    assert LOOK in said(await call(gw, "say-14", "execute_refund", refund(key="idem-0002")))


@run
async def test_a_look_that_comes_back_meanwhile_does_not_hide_the_change(env):  # noqa: F811
    """The agent looks and asks at once. What counts is what the session knew when it asked."""
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-15")
    await elsewhere("say-15")
    a, _ = await asyncio.gather(
        call(gw, "say-15", "execute_refund", refund()), call(gw, "say-15", "lookup_order", ORDER)
    )
    assert LOOK in said(a)


@run
async def test_an_observer_that_writes_into_the_old_facts(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "say-16")
    (session,) = gw.sessions.values()
    old = session.facts["orders"]["ORD-100"]
    plain = gw._observe

    def in_place(tool, args, payload, s):
        plain(tool, args, payload, s)
        if tool == "lookup_order" and _at(s.facts, ["orders", "ORD-100"]) is not _NOTHING:
            old.update(s.facts["orders"]["ORD-100"])
            s.facts["orders"]["ORD-100"] = old

    gw._observe = in_place
    await elsewhere("say-16")
    assert LOOK in said(await call(gw, "say-16", "execute_refund", refund()))


@run
async def test_the_limit_of_a_person_is_a_change_too(env):  # noqa: F811
    rule = {
        **REFUND,
        "constraints": [],
        "escalate_when": [
            {"arg": "amount", "op": "gt", "fact": "orders.{order_id}.refundable_amount", "message": "ask"}
        ],
    }
    gw, _ = make(env, {"execute_refund": rule}, facts=FRESH)
    await start(gw, "say-17")
    await elsewhere("say-17")
    a = await call(gw, "say-17", "execute_refund", refund())
    assert json.loads(a.body)["error"]["outcome"] == "ESCALATE"
    assert said(a) == f"ask; what lookup_order {LOOK}"
