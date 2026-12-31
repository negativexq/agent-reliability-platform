"""What an agent hears when it repeats a call that was carried out, what the gateway makes of work that is
still going on, and what it says at the start about facts that stay old."""

import copy
import json
import logging
import time

import httpx
import pytest
import yaml
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import _values

from tests.unit.test_gateway import CONFIG, call, receipts, run
from tests.unit.test_gateway_mcp import env, helpdesk, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import (
    FRESH,
    MANY,
    SOURCES,
    broken,
    elsewhere,
    last,
    lose_the_answer,
    refund,
    refunded,
    start,
)

VERIFY = {"customer_id": "C-1001", "code": "4321"}


def error(a) -> dict:
    return json.loads(a.body)["error"]


# ------------------------------------------------------------------ done before


@pytest.mark.parametrize("facts", [FRESH, SOURCES], ids=["read-again", "read-once"])
@run
async def test_a_retry_after_a_restart_is_told_that_it_was_done(env, facts):  # noqa: F811
    gw, _ = make(env, facts=facts)
    await start(gw, "done-1")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "done-1", "execute_refund", refund())).status == 504
    gw, _ = make(env, facts=facts)
    await call(gw, "done-1", "verify_customer", VERIFY)
    a = await call(gw, "done-1", "execute_refund", refund())
    assert (a.status, error(a)["rule"], error(a)["outcome"]) == (403, "already_done", "BLOCK")
    assert error(a)["reason"].startswith("already done") and "exceeds" not in error(a)["reason"]
    assert last(gw)["decision"] == "BLOCK" and last(gw)["reason"].startswith("already_done: ")
    assert [x["tool"] for x in last(gw)["facts_read"]].count("find_refund") == 1
    assert await refunded("done-1") == 1000.0


@pytest.mark.parametrize("facts", [FRESH, SOURCES], ids=["read-again", "read-once"])
@run
async def test_nobody_is_asked_to_approve_what_was_done(env, facts):  # noqa: F811
    from tests.unit.test_gateway_refresh_attacks import _big_refund

    gw, _ = make(env, facts=facts)
    done, apr = await _big_refund(gw, "done-2", "approve")
    assert done.status == 200
    big = {"order_id": "ORD-200", "amount": 6000.0, "currency": "TRY", "idempotency_key": "idem-0005"}
    a = await call(gw, "done-2", "execute_refund", {**big, "approval_id": apr["id"]})
    assert error(a)["rule"] == "already_done" and error(a)["outcome"] == "BLOCK"
    assert error(a)["approval_request"] is None and await refunded("done-2") == 6000.0


@run
async def test_a_retry_of_what_did_not_happen_is_not_told_so(env):  # noqa: F811
    gw, _ = make(env, facts=SOURCES)
    await start(gw, "done-3")
    lose_the_answer(gw, happens=False)
    assert (await call(gw, "done-3", "execute_refund", refund())).status == 504
    await elsewhere("done-3")
    gw, _ = make(env, facts=SOURCES)
    await call(gw, "done-3", "verify_customer", VERIFY)
    a = await call(gw, "done-3", "execute_refund", refund())
    assert (
        "exceeds the refundable remainder" in error(a)["reason"] and "earlier call" not in error(a)["reason"]
    )


@run
async def test_who_cannot_be_asked_is_no_yes(env):  # noqa: F811
    gw, _ = make(env, facts=SOURCES)
    await start(gw, "done-4")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "done-4", "execute_refund", refund())).status == 504
    gw, _ = make(env, facts=SOURCES)
    await call(gw, "done-4", "verify_customer", VERIFY)
    broken(gw, "/tools/refunds", httpx.Response(500, json={}))
    a = await call(gw, "done-4", "execute_refund", refund())
    assert error(a)["rule"] != "already_done" and "may have been carried out" in error(a)["reason"]


@run
async def test_another_customer_or_another_key_learns_nothing(env):  # noqa: F811
    gw, _ = make(env, {"execute_refund": MANY}, facts=SOURCES)
    await start(gw, "done-5")
    assert (await call(gw, "done-5", "execute_refund", refund())).status == 200
    await call(gw, "done-5", "lookup_order", {"order_id": "ORD-100"})
    head = {"X-Sandbox-Id": "done-5"}
    await call(gw, "done-5b", "verify_customer", VERIFY, **head)  # another conversation, the same key
    a = await call(gw, "done-5b", "execute_refund", refund(), **head)
    assert a.status == 403 and "earlier call" not in error(a)["reason"]
    a = await call(gw, "done-5", "execute_refund", refund(key="idem-0002"))
    assert a.status == 403 and "earlier call" not in error(a)["reason"]
    a = await call(gw, "done-5", "execute_refund", refund(900.0))  # the key, for something else
    assert a.status == 403 and "carried out" not in error(a)["reason"]


# ------------------------------------------------------------------ still going on

STATUS = {"field": "refunds.status", "done": ["completed"], "failed": ["failed", "canceled"]}


def with_status(**status) -> dict:
    tools = yaml.safe_load(CONFIG.read_text())["tools"]
    tools["execute_refund"]["reconcile"]["status"] = {**STATUS, **status}
    return tools


async def lost(env, sid: str, **kw):  # noqa: F811
    gw, _ = make(env, tools=with_status(), **kw)
    await start(gw, sid)
    lose_the_answer(gw, happens=True)
    assert (await call(gw, sid, "execute_refund", refund())).status == 504
    return gw


def says(gw, *statuses, key: str = "status") -> None:
    found = [{"id": f"RF-{i}", **({key: s} if s else {})} for i, s in enumerate(statuses)]
    broken(gw, "/tools/refunds", httpx.Response(200, json={"refunds": found}))


@run
async def test_work_that_goes_on_is_neither_done_nor_not_done(env, monkeypatch):  # noqa: F811
    gw = await lost(env, "wait-1")
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 3600)  # long after `settle_s`
    for going_on in (["processing"], ["requires_action"], ["failed", "processing"], [None], ["COMPLETED"]):
        says(gw, *going_on)
        gw._looked.clear()  # as if enough time had passed since it asked last
        assert (await gw.reconcile())["undecided"] == 1, going_on
    says(gw, "completed", key="state")  # the field was renamed: that is no yes
    gw._looked.clear()
    assert (await gw.reconcile())["undecided"] == 1 and gw.health()["unresolved"] == 1
    says(gw, "completed")
    gw._looked.clear()
    assert (await gw.reconcile())["committed"] == 1 and gw.health()["unresolved"] == 0
    assert receipts(gw)[-1].payload["outcome"] == "committed"


@run
async def test_work_that_failed_later_is_not_done(env):  # noqa: F811
    gw = await lost(env, "wait-2")
    says(gw, "failed", "canceled")
    assert (await gw.reconcile())["not_committed"] == 1  # at once: it says so itself
    assert receipts(gw)[-1].payload["outcome"] == "not_committed"


@run
async def test_the_demo_backend_says_that_it_is_done(env):  # noqa: F811
    gw = await lost(env, "wait-3")
    assert (await gw.reconcile())["committed"] == 1


@run
async def test_a_retry_while_it_goes_on_is_told_that_it_may_have_been_done(env):  # noqa: F811
    gw = await lost(env, "wait-4", facts=FRESH)
    says(gw, "processing")
    a = await call(gw, "wait-4", "execute_refund", refund())
    assert a.status == 403 and error(a)["reason"].endswith("may have been carried out")


def test_a_status_with_two_meanings_is_no_configuration(env):  # noqa: F811
    with pytest.raises((ConfigError, ValueError), match="cannot be done and failed"):
        make(env, tools=with_status(failed=["completed"]))
    with pytest.raises((ConfigError, ValueError), match="done"):
        make(env, tools=with_status(done=[]))


@pytest.mark.parametrize(
    ("data", "path", "found"),
    [
        ({"refund": {"status": "done"}}, "refund.status", ["done"]),
        ({"status": "done"}, "status", ["done"]),
        ({"r": [{"s": "a"}, {}, {"s": ["b", "c"]}]}, "r.s", ["a", None, "b", "c"]),
        ({"r": []}, "r.s", []),
        ({"r": "text"}, "r.s", [None]),
        (None, "r.s", [None]),
    ],
)
def test_where_a_status_is_read(data, path, found):
    assert _values(data, path.split(".")) == found


# ------------------------------------------------------------------ facts that stay old


def warned(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "as the session read it first" in r.getMessage()]


def test_the_start_names_what_is_decided_with_old_facts(env, caplog):  # noqa: F811
    caplog.set_level(logging.WARNING, "agentrel_gateway")
    make(env, facts=FRESH)
    assert not [w for w in warned(caplog) if w.startswith("execute_refund")]
    for facts in (SOURCES, {}):  # read once, or only by the agent
        caplog.clear()
        make(env, facts=facts)
        # a line for each tool that compares a fact: the refund, and the ticket with who was verified
        ticket, said = sorted(warned(caplog))
        assert ticket.startswith("escalate_to_human") and "caller.customer_id" in ticket
        assert said.startswith("execute_refund")
        assert "orders.{order_id}.refundable_amount" in said and "refresh: before_change" in said


def test_who_has_decided_against_it_is_not_told_again(env, caplog):  # noqa: F811
    never = copy.deepcopy(SOURCES)
    for s in never.values():
        s["refresh"] = "never"
    make(env, facts=never)
    assert not [w for w in warned(caplog) if w.startswith("execute_refund")]
