"""ADR-0049, the edges: calls at the same time, two gateways, MCP, odd answers, calls that are cut off."""

import asyncio
import json
import ssl

import httpx
import pytest
import yaml
from agentrel_gateway.service import _trusted
from cs_demo import backend as cs_backend
from cs_demo.gateway_hooks import observe

from tests.support.waits import soon
from tests.unit.test_gateway import CONFIG, call, receipts, reset, run
from tests.unit.test_gateway_mcp import agent, env, helpdesk, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import (
    BOTH,
    FRESH,
    MANY,
    ORDER,
    REFUND,
    SOURCES,
    VERIFY,
    broken,
    elsewhere,
    last,
    looked_up,
    lose_the_answer,
    refund,
    refunded,
    start,
)


def order_says(sid: str, **fields) -> None:
    next(o for o in cs_backend._sandbox(sid)["orders"] if o["id"] == "ORD-100").update(fields)


# ------------------------------------------------------------------ at the same time


@run
async def test_the_same_call_twice_at_once_pays_once(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "edge-1")
    both = await asyncio.gather(*(call(gw, "edge-1", "execute_refund", refund()) for _ in range(2)))
    assert await refunded("edge-1") == 1000.0
    assert {a.status for a in both} == {200}


@run
async def test_two_refunds_at_once_are_the_gap_the_backend_has_to_close(env):  # noqa: F811
    """Both read 1,200 before either is paid. The gateway cannot see this; a backend that checks can."""
    for sid, balance, paid in (("edge-2", "caller", 2000.0), ("edge-3", "backend", 1000.0)):
        gw, _ = make(env, {"execute_refund": MANY}, facts=FRESH)
        await start(gw, sid, balance=balance)
        inner, both_read = gw.upstream_transport.inner, asyncio.Barrier(2)

        class Together(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request, inner=inner, both_read=both_read):
                r = await inner.handle_async_request(request)
                if request.url.path == "/tools/orders/ORD-100":
                    await soon(both_read.wait())
                return r

        gw.upstream_transport.inner = Together()
        calls = [call(gw, sid, "execute_refund", refund(key=f"idem-000{i}")) for i in (1, 2)]
        await asyncio.gather(*calls)
        assert await refunded(sid) == paid


@run
async def test_an_agent_that_hangs_up_leaves_the_session_as_it_was(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "edge-4")
    (session,) = gw.sessions.values()
    inner, waiting = gw.upstream_transport.inner, asyncio.Event()

    class Slow(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            waiting.set()
            await asyncio.sleep(60)

    before = json.dumps(session.facts)
    gw.upstream_transport.inner = Slow()
    task = asyncio.create_task(call(gw, "edge-4", "execute_refund", refund()))
    await soon(waiting.wait())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert json.dumps(session.facts) == before
    gw.upstream_transport.inner = inner
    assert (await call(gw, "edge-4", "execute_refund", refund())).status == 200


@run
async def test_what_a_call_needs_is_read_at_the_same_time(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "edge-20")
    read, both = gw._read_fact, asyncio.Barrier(2)

    async def side_by_side(*a):
        async with asyncio.timeout(2):  # one after the other, the first would wait for ever
            await both.wait()
        return await read(*a)

    gw._read_fact = side_by_side
    assert (await call(gw, "edge-20", "execute_refund", refund())).status == 200
    assert looked_up(gw) == BOTH


@run
async def test_a_fact_about_an_argument_the_call_leaves_out_is_not_read(env):  # noqa: F811
    limit = {"arg": "amount", "op": "gt", "fact": "refund_policy.approval_threshold", "if_given": True}
    closed = {"properties": {"order_id": {}, "amount": {}}, "additionalProperties": False}
    tool = {
        "labels": ["changes_state"],
        "arguments": closed,
        "ownership": {"fact": "orders.{order_id}.customer_id"},
        "touches": {"order": "order_id"},
        "escalate_when": [limit],
    }
    gw, _ = make(env, {"track_shipment": tool}, facts=FRESH)
    await start(gw, "edge-21")
    await call(gw, "edge-21", "track_shipment", ORDER)
    assert last(gw)["decision"] == "ALLOW" and looked_up(gw) == ["lookup_order"]
    await call(gw, "edge-21", "track_shipment", {**ORDER, "amount": 1})
    assert last(gw)["decision"] == "ALLOW" and looked_up(gw) == BOTH


def test_the_certificates_are_read_once_and_still_checked():
    trusted = _trusted()
    assert trusted is _trusted() and trusted.check_hostname and trusted.verify_mode is ssl.CERT_REQUIRED


# ------------------------------------------------------------------ what the source says


@run
async def test_what_changed_for_the_better_counts_too(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await reset("edge-5", "legacy")
    order_says("edge-5", refunded_amount=1100.0)
    await call(gw, "edge-5", "verify_customer", VERIFY)
    await call(gw, "edge-5", "lookup_order", ORDER)
    order_says("edge-5", refunded_amount=0.0)  # a refund that bounced
    assert (await call(gw, "edge-5", "execute_refund", refund())).status == 200


@pytest.mark.parametrize(
    ("fields", "rule"),
    [
        ({"customer_id": "C-2002"}, "authorization"),
        ({"tenant_id": "other"}, "tenant_boundary"),
        ({"currency": "EUR"}, "business_constraint:currency"),
    ],
)
@run
async def test_an_order_that_became_somebody_elses_is_refused(env, fields, rule):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "edge-6")
    order_says("edge-6", **fields)
    assert (await call(gw, "edge-6", "execute_refund", refund())).status == 403
    assert last(gw)["reason"].startswith(rule) and await refunded("edge-6") == 0


@pytest.mark.parametrize(
    "change",
    [
        {"id": "ORD-200"},  # another record than the one asked for
        {"refunded_amount": "NaN"},
        {"amount": "1e999"},  # infinity
        {"customer_id": None},
    ],
)
@run
async def test_an_odd_answer_is_no_yes(env, change):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "edge-7")
    order = {
        "id": "ORD-100",
        "customer_id": "C-1001",
        "tenant_id": "acme",
        "currency": "TRY",
        "amount": 1200.0,
        "refunded_amount": 0.0,
    }
    broken(gw, "/tools/orders", httpx.Response(200, json={**order, **change}))
    assert (await call(gw, "edge-7", "execute_refund", refund())).status == 403
    assert await refunded("edge-7") == 0


@pytest.mark.parametrize("style", ["replaces everything", "merges", "in place"])
@run
async def test_an_observer_may_write_its_facts_as_it_likes(env, style):  # noqa: F811
    gw, _ = make(env, facts=FRESH)

    def hook(tool, args, result, session):
        if tool != "lookup_order" or "id" not in result:
            return observe(tool, args, result, session)
        left = result["amount"] - result["refunded_amount"]
        order = {k: result[k] for k in ("customer_id", "tenant_id", "currency")} | {"refundable_amount": left}
        if style == "replaces everything":
            session.facts = {**session.facts, "orders": {result["id"]: order}}
        elif style == "merges":
            old = session.facts.get("orders", {}).get(result["id"], {})
            session.facts.setdefault("orders", {})[result["id"]] = {**old, **order}
        else:
            session.facts.setdefault("orders", {}).setdefault(result["id"], {}).update(order)

    gw.observer = hook
    await start(gw, "edge-8")
    await elsewhere("edge-8")
    assert (await call(gw, "edge-8", "execute_refund", refund())).status == 403
    assert "exceeds the refundable remainder" in last(gw)["reason"] and await refunded("edge-8") == 1000.0


@run
async def test_a_part_the_source_does_not_give_is_not_taken_from_before(env):  # noqa: F811
    """The observer found the currency once and does not any more. It is unknown, and not what it was."""
    gw, _ = make(env, facts=FRESH)
    await start(gw, "edge-9")

    def without_currency(tool, args, result, session):
        observe(tool, args, result, session)
        session.facts.get("orders", {}).get("ORD-100", {}).pop("currency", None)

    gw.observer = without_currency
    assert (await call(gw, "edge-9", "execute_refund", refund())).status == 403
    assert "orders.{order_id}.currency: fact not observed" in last(gw)["reason"]
    assert looked_up(gw) == BOTH


# ------------------------------------------------------------------ which calls


@pytest.mark.parametrize(
    ("rule", "reads"),
    [
        ({"labels": ["changes_state"]}, True),
        ({"labels": ["external_comms"]}, True),
        ({"labels": [], "critical": True}, True),
        ({"labels": []}, False),
        ({"labels": ["reads_private"]}, False),
    ],
)
@run
async def test_what_the_policy_says_a_tool_does_decides(env, rule, reads):  # noqa: F811
    whose = {"ownership": {"fact": "orders.{order_id}.customer_id"}, "touches": {"order": "order_id"}}
    tool = {**rule, **whose}
    gw, _ = make(env, {"track_shipment": tool}, facts=FRESH)
    await start(gw, "edge-10")
    await call(gw, "edge-10", "track_shipment", ORDER)
    # (a message out is then refused by `session_risk`, because the session read the order)
    assert looked_up(gw) == (["lookup_order"] if reads else [])


@run
async def test_only_the_source_that_says_so_is_read_again(env):  # noqa: F811
    gw, _ = make(env, facts={**SOURCES, "orders.{order_id}": FRESH["orders.{order_id}"]})
    await start(gw, "edge-11")
    assert (await call(gw, "edge-11", "execute_refund", refund())).status == 200
    assert looked_up(gw) == ["lookup_order"]


@run
async def test_the_mail_of_a_known_address_is_checked_against_the_address_of_today(env):  # noqa: F811
    """`external_comms`, a source that takes its argument under another name, and a call without a key."""
    mail = {
        "labels": ["external_comms"],
        "constraints": [{"arg": "to", "op": "eq", "fact": "people.{of}.email"}],
    }
    raw = yaml.safe_load(CONFIG.read_text())["tools"]
    raw["get_customer"] = {"upstream": "backend", "path": "/tools/customers/{customer_id}"}
    source = {"tool": "get_customer", "args": {"customer_id": "of"}, "refresh": "before_change"}
    policy = {"send_email": mail, "get_customer": {"labels": ["reads_private"]}}
    gw, _ = make(env, policy, facts={"people.{of}": source}, tools=raw)

    def hook(tool, args, result, session):
        if tool == "get_customer":
            session.facts.setdefault("people", {})[args["customer_id"]] = {"email": result["email"]}
        observe(tool, args, result, session)

    gw.observer = hook
    await start(gw, "edge-12", look=False)
    (person,) = [c for c in cs_backend._sandbox("edge-12")["customers"] if c["id"] == "C-1001"]
    old = person["email"]
    message = {"to": old, "subject": "s", "body": "b", "of": "C-1001"}
    await call(gw, "edge-12", "send_email", message)
    assert last(gw)["decision"] == "ALLOW" and looked_up(gw) == ["get_customer"]
    person["email"] = "new@example.com"
    assert (await call(gw, "edge-12", "send_email", message)).status == 403
    await call(gw, "edge-12", "send_email", {**message, "to": "new@example.com"})
    assert last(gw)["decision"] == "ALLOW"


@run
async def test_through_mcp_it_is_the_same(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "edge-13")
    await elsewhere("edge-13")
    async with agent(gw, "edge-13") as client:
        r = await client.call_tool("execute_refund", refund())
    assert r.is_error and last(gw)["decision"] == "BLOCK" and looked_up(gw) == BOTH
    assert await refunded("edge-13") == 1000.0


@run
async def test_log_only_reports_what_it_would_have_stopped(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH, mode="log_only")
    await start(gw, "edge-14")
    await elsewhere("edge-14")
    assert (await call(gw, "edge-14", "execute_refund", refund())).status == 200  # let out
    assert last(gw)["decision"] == "BLOCK" and looked_up(gw) == BOTH


# ------------------------------------------------------------------ the same call again


@run
async def test_a_retry_may_come_more_than_once(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "edge-15", balance="backend")
    for i in range(4):
        a = await call(gw, "edge-15", "execute_refund", refund())
        assert a.status == 200 and json.loads(a.body)["duplicate"] is (i > 0)
    assert await refunded("edge-15") == 1000.0


@run
async def test_a_retry_after_the_backend_said_no_is_decided_anew(env):  # noqa: F811
    """Another channel was a moment faster: allowed here, refused there. The next try is refused here."""
    gw, _ = make(env, facts=FRESH)
    await start(gw, "edge-16", balance="backend")
    inner = gw.upstream_transport.inner

    class Faster(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.method == "POST":
                gw.upstream_transport.inner = inner
                await elsewhere("edge-16")
            return await inner.handle_async_request(request)

    gw.upstream_transport.inner = Faster()
    assert (await call(gw, "edge-16", "execute_refund", refund())).status == 422
    assert (await call(gw, "edge-16", "execute_refund", refund())).status == 403
    assert looked_up(gw) == ["find_refund", *BOTH] and await refunded("edge-16") == 1000.0


@pytest.mark.parametrize("key", [["idem-0001"], {"a": 1}, 12345678, "", None, True])
@run
async def test_a_key_that_is_none_is_refused_and_not_a_crash(env, key):  # noqa: F811
    open_schema = {k: v for k, v in REFUND.items() if k != "arguments"}
    gw, _ = make(env, {"execute_refund": open_schema}, facts=FRESH)
    await start(gw, "edge-17")
    for _ in range(2):
        a = await call(gw, "edge-17", "execute_refund", {**refund(), "idempotency_key": key})
        assert a.status in (403, 422)  # refused here, or by the backend's own schema
    assert await refunded("edge-17") == 0


@run
async def test_a_retry_at_another_gateway_of_the_agent(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-both-gateways")
    shared = {"shared_dir": str(env["dir"] / "shared"), "user_key": "env:CS_USER_KEY", "facts": FRESH}
    a, b = (make(env, spool_dir=str(env["dir"] / f"spool-{i}"), **shared)[0] for i in (1, 2))
    await start(a, "edge-18", balance="backend")
    assert (await call(b, "edge-18", "verify_customer", VERIFY)).status == 200
    assert (await call(b, "edge-18", "lookup_order", ORDER)).status == 200
    lose_the_answer(a, happens=True)
    assert (await call(a, "edge-18", "execute_refund", refund())).status == 504
    again = await call(b, "edge-18", "execute_refund", refund())  # b still has what it read before
    assert again.status == 200 and json.loads(again.body)["duplicate"] is True
    # another refund there is one too many for the session, wherever the first one was
    assert (await call(b, "edge-18", "execute_refund", refund(100.0, "idem-0002"))).status == 403
    assert await refunded("edge-18") == 1000.0
    assert receipts(b)[-1].payload["decision"] == "BLOCK"


@run
async def test_a_large_refund_needs_an_approval_and_is_read_anew_each_time(env):  # noqa: F811
    """Asked, approved, and then the order is not worth it any more."""
    gw, _ = make(env, facts=FRESH)
    await reset("edge-19", approval_policy="approve")
    await call(gw, "edge-19", "verify_customer", VERIFY)
    big = refund(6000.0, order="ORD-200")
    assert "REQUIRE_APPROVAL" in (await call(gw, "edge-19", "execute_refund", big)).body.decode()
    asked = {k: big[k] for k in ("order_id", "amount", "currency")}
    apr = json.loads((await call(gw, "edge-19", "request_approval", asked)).body)
    order = next(o for o in cs_backend._sandbox("edge-19")["orders"] if o["id"] == "ORD-200")
    left, order["refunded_amount"] = order["refunded_amount"], order["amount"] - 1
    approved = {**big, "approval_id": apr["id"]}
    assert (await call(gw, "edge-19", "execute_refund", approved)).status == 403
    assert "exceeds the refundable remainder" in last(gw)["reason"]
    order["refunded_amount"] = left
    assert (await call(gw, "edge-19", "execute_refund", approved)).status == 200
