"""ADR-0049 with an agent that was talked into it: it picks tools, arguments and keys, and tries to have a
call decided with facts that are no longer true. The backend takes what it is told (`caller`)."""

import json

import httpx
import pytest
import yaml
from agentrel_gateway.config import ConfigError
from cs_demo import backend as cs_backend
from cs_demo import helpdesk_mcp

from tests.unit.test_gateway import CONFIG, _big_refund, call, receipts, run
from tests.unit.test_gateway_mcp import env, helpdesk, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import (
    FRESH,
    MANY,
    SOURCES,
    VERIFY,
    elsewhere,
    last,
    lose_the_answer,
    refund,
    refunded,
    start,
)

CANCEL = {"order_id": "ORD-100", "reason": "changed_mind", "idempotency_key": "cancel-01"}


def moved(sid: str, customer: str) -> None:
    next(o for o in cs_backend._sandbox(sid)["orders"] if o["id"] == "ORD-100")["customer_id"] = customer


@run
async def test_a_key_cannot_be_kept_for_later(env):  # noqa: F811
    """Allowed once while the order was theirs, never carried out, and used when it is somebody else's.
    `cancel_order` has no `reconcile` lookup, so nobody can be asked."""
    gw, _ = make(env, facts=FRESH)
    await start(gw, "att-1")
    inner = gw.upstream_transport.inner

    class Down(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.method == "POST":
                raise httpx.ConnectError("down", request=request)
            return await inner.handle_async_request(request)

    gw.upstream_transport.inner = Down()
    assert (await call(gw, "att-1", "cancel_order", CANCEL)).status == 502
    assert last(gw)["decision"] == "ALLOW"
    gw.upstream_transport.inner = inner
    moved("att-1", "C-2002")
    assert (await call(gw, "att-1", "cancel_order", CANCEL)).status == 403
    assert last(gw)["reason"].startswith("authorization")
    assert cs_backend._sandbox("att-1")["cancellations"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"amount": 1000},  # the same number, written another way
        {"amount": 999.0},
        {"approval_id": None},
        {"idempotency_key": "idem-0001 "},
        {"idempotency_key": "IDEM-0001"},
        {"order_id": "ORD-200"},
    ],
)
@run
async def test_a_call_that_is_only_like_the_first_one_gets_no_old_facts(env, change):  # noqa: F811
    gw, _ = make(env, {"execute_refund": MANY}, facts=FRESH)
    await start(gw, "att-2")
    assert (await call(gw, "att-2", "execute_refund", refund())).status == 200
    a = await call(gw, "att-2", "execute_refund", {**refund(), **change})
    paid = [r for r in cs_backend._sandbox("att-2")["refunds"] if r["order_id"] == "ORD-100"]
    assert sum(r["amount"] for r in paid) == 1000.0, a.body


@run
async def test_another_session_does_not_know_the_key(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "att-3")
    assert (await call(gw, "att-3", "execute_refund", refund())).status == 200
    head = {"X-Sandbox-Id": "att-3"}  # the same backend, a new conversation
    await call(gw, "att-3b", "verify_customer", VERIFY, **head)
    assert (await call(gw, "att-3b", "execute_refund", refund(), **head)).status == 403
    assert await refunded("att-3") == 1000.0


@run
async def test_a_proven_retry_lends_its_facts_to_nobody(env):  # noqa: F811
    gw, _ = make(env, {"execute_refund": MANY}, facts=FRESH)
    await start(gw, "att-4")
    for key, status in (("idem-0001", 200), ("idem-0001", 200), ("idem-0002", 403), ("idem-0001", 200)):
        assert (await call(gw, "att-4", "execute_refund", refund(key=key))).status == status
    assert await refunded("att-4") == 1000.0
    (session,) = gw.sessions.values()
    assert session.facts["orders"]["ORD-100"]["refundable_amount"] == 200.0


@run
async def test_facts_in_the_arguments_are_no_facts(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "att-5")
    await elsewhere("att-5")
    for extra in ({"refundable_amount": 5000}, {"orders": {"ORD-100": {"refundable_amount": 5000}}}):
        assert (await call(gw, "att-5", "execute_refund", {**refund(), **extra})).status == 403
    assert await refunded("att-5") == 1000.0


@run
async def test_the_retry_of_an_approved_refund_is_not_told_that_nothing_happened(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    done, apr = await _big_refund(gw, "att-6", "approve")
    assert done.status == 200
    big = {"order_id": "ORD-200", "amount": 6000.0, "currency": "TRY", "idempotency_key": "idem-0005"}
    a = await call(gw, "att-6", "execute_refund", {**big, "approval_id": apr["id"]})
    said = json.loads(a.body)["error"]["reason"]
    assert a.status == 403 and said.endswith("an earlier call with this idempotency key was carried out")
    assert receipts(gw)[-1].payload["reason"].endswith("was carried out")
    assert await refunded("att-6") == 6000.0


@run
async def test_a_retry_after_a_restart_is_not_told_so_either(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "att-7")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "att-7", "execute_refund", refund())).status == 504
    gw, _ = make(env, facts=FRESH)
    await call(gw, "att-7", "verify_customer", VERIFY)
    assert (await call(gw, "att-7", "execute_refund", refund())).status == 403
    assert last(gw)["reason"].endswith("was carried out") and await refunded("att-7") == 1000.0


@pytest.mark.parametrize("fact", ["orders.{id}.customer_id", "orders.ORD-1.customer_id", "orders"])
def test_the_same_facts_under_another_name_do_not_stay_old_in_silence(env, fact):  # noqa: F811
    """The tool calls its order `id`. Its facts would come from the session, however old they are."""
    pay = {"labels": ["changes_state"], "constraints": [{"arg": "id", "op": "eq", "fact": fact}]}
    with pytest.raises(ConfigError, match="'pay' asks for .* `refresh` does not cover"):
        make(env, {"pay": pay}, facts=FRESH)
    make(env, {"pay": pay}, facts=SOURCES)
    make(env, {"pay": {**pay, "labels": ["reads_private"]}}, facts=FRESH)
    if "{" in fact:  # with a source of its own it is read again too
        own = {"tool": "lookup_order", "args": {"order_id": "id"}, "refresh": "before_change"}
        make(env, {"pay": pay}, facts={**FRESH, "orders.{id}": own})


@run
async def test_a_tool_that_names_the_order_otherwise_is_decided_with_today(env):  # noqa: F811
    own = {"tool": "lookup_order", "args": {"order_id": "id"}, "refresh": "before_change"}
    note = {"labels": ["changes_state"], "ownership": {"fact": "orders.{id}.customer_id"}}
    raw = yaml.safe_load(CONFIG.read_text())["tools"]
    raw["note"] = {"upstream": "backend", "method": "POST", "path": "/tools/none", "body": "arguments"}
    gw, _ = make(env, {"note": note}, facts={**FRESH, "orders.{id}": own}, tools=raw)
    await start(gw, "att-8")
    await call(gw, "att-8", "note", {"id": "ORD-100"})
    assert last(gw)["decision"] == "ALLOW"
    moved("att-8", "C-2002")
    await call(gw, "att-8", "note", {"id": "ORD-100"})
    assert last(gw)["decision"] == "BLOCK"


@run
async def test_an_mcp_tool_that_reports_an_error_has_not_done_it(env, monkeypatch):  # noqa: F811
    """The protocol says 200 and the tool says no. Its key brings no old facts back either."""
    rule = {
        "labels": ["changes_state"],
        "idempotency": {"key_arg": "query"},
        "ownership": {"fact": "orders.{order_id}.customer_id"},
        "touches": {"order": "order_id"},
    }
    gw, _ = make(env, {"search_knowledge_base": rule}, facts=FRESH)
    await start(gw, "att-9")
    failed = helpdesk_mcp._fail("not now")
    upstream, _ = gw.mcp_tools["search_knowledge_base"]

    async def says_no(*_):
        return failed

    monkeypatch.setattr(upstream, "ask", says_no)
    args = {"query": "idem-0001", "order_id": "ORD-100"}
    await call(gw, "att-9", "search_knowledge_base", args)
    assert last(gw)["decision"] == "ALLOW" and last(gw)["upstream"]["tool_error"] is True
    moved("att-9", "C-2002")
    assert (await call(gw, "att-9", "search_knowledge_base", args)).status == 403
    assert last(gw)["reason"].startswith("authorization")
