"""Conditions about a field of the objects in a list: `every`, `some` and `total`. A cart of three items is
one call, and a limit that looks at the first item, or at each one alone, is easy to get around."""

import json

import httpx
import pytest
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy
from agentrel_guardrails.cedar import CedarError, export

from tests.unit.test_gateway import call, reset, run
from tests.unit.test_gateway_mcp import env, make  # noqa: F401 - fixture

FACTS = {
    "orders": {
        "O-1": {
            "refundable": 1000,
            "items": {
                "a": {"price": 400, "kinds": ["a2", "a3"]},
                "b": {"price": 700, "kinds": ["b2"]},
                "7": {"price": 50, "kinds": []},
            },
        },
        "O-2": {"refundable": 9999, "items": {"a": {"price": 9999}}},
    }
}
PRICE = {
    "arg": "items",
    "every": "amount",
    "op": "lte",
    "fact": "orders.{order_id}.items.{entry:id}.price",
}
SUM = {"arg": "items", "total": "amount", "op": "lte", "fact": "orders.{order_id}.refundable"}
LARGE = {"arg": "items", "some": "amount", "op": "gt", "value": 500}


def decide(rule: dict, items, order="O-1", facts=FACTS, **args):
    engine = GuardrailEngine(load_policy({"id": "p", "tools": {"t": {"authentication": "none", **rule}}}))
    args = {"order_id": order, "items": items, **args}
    return engine.check_tool("t", args, ExecutionContext(session="s", facts=facts), SessionState())


def item(id, amount, **more):  # noqa: A002
    return {"id": id, "amount": amount, **more}


# ------------------------------------------------------------------ every


@pytest.mark.parametrize(
    "items",
    [
        [item("a", 400)],
        [item("a", 400), item("b", 700)],
        [item("a", "399.99"), item(7, 50)],
        [item("a", 0)],
    ],
)
def test_each_item_is_compared_with_its_own_price(items):
    assert decide({"constraints": [PRICE]}, items).allowed


@pytest.mark.parametrize(
    ("items", "which"),
    [
        ([item("a", 401)], "items[0].amount=401"),
        ([item("a", 1), item("b", 700.01)], "items[1].amount=700.01"),
        ([item("b", 700), item("a", 700)], "items[1].amount=700"),  # the price of another item
        ([item("a", 1)] * 0 + [item("b", 1), item("a", 401), item(7, 1)], "items[1]"),
    ],
)
def test_one_item_above_its_price_stops_the_call_and_is_named(items, which):
    d = decide({"constraints": [PRICE]}, items)
    assert (d.outcome, d.rule) == ("BLOCK", "business_constraint:items") and which in d.reason


@pytest.mark.parametrize(
    "items",
    [
        None,
        [],
        {},
        "a",
        [None],
        ["a"],
        [[item("a", 1)]],
        {"id": "a", "amount": 1},
        [item("a", 1), None],
        [item("a", 1), {"id": "b"}],
        [{"id": "a", "Amount": 1}],
        [item("a", None)],
        [item("a", True)],
        [item("a", [1])],
        [item("a", {"value": 1})],
        [item("a", "1 TRY")],
        [item("a", float("nan"))],
        [item("a", float("-inf"))],
        [item(None, 1)],
        [{"amount": 1}],
        [item("nobody-knows", 1)],
        [item("a", 1), item("nobody-knows", 1)],  # a good one first
        [item("a", 1), item("b", None)],
        [item("a.price", 1)],
        [item("../a", 1)],
        [item(["a"], 1)],
    ],
)
def test_what_cannot_be_compared_is_refused(items):
    assert decide({"constraints": [PRICE]}, items).outcome == "BLOCK"


def test_an_item_sent_twice_is_not_compared_with_its_price_twice():
    """400 is the price of `a`: each half is fine, and together they are twice of it."""
    for twice in ([item("a", 400), item("a", 400)], [item(7, 50), item("b", 1), item("7", 50)]):
        d = decide({"constraints": [PRICE]}, twice)
        assert d.outcome == "BLOCK" and "more than once" in d.reason
    # for a rule that does not measure, the same item twice is two of them
    kind = {"arg": "items", "every": "new", "op": "in", "fact": "orders.{order_id}.items.{entry:id}.kinds"}
    assert decide({"constraints": [kind]}, [{"id": "a", "new": "a2"}, {"id": "a", "new": "a3"}]).allowed


def test_this_new_item_for_that_old_one():
    kind = {"arg": "items", "every": "new", "op": "in", "fact": "orders.{order_id}.items.{entry:id}.kinds"}
    assert decide({"constraints": [kind]}, [{"id": "a", "new": "a2"}, {"id": "b", "new": "b2"}]).allowed
    assert not decide({"constraints": [kind]}, [{"id": "a", "new": "b2"}, {"id": "b", "new": "a2"}]).allowed


@pytest.mark.parametrize("name", ["order_id", "entry:id", "entry:order_id", "{entry:id}"])
def test_an_entry_cannot_say_which_order_and_an_argument_not_which_entry(name):
    assert not decide({"constraints": [PRICE]}, [item("a", 5000, **{name: "O-2"})]).allowed
    d = decide({"constraints": [PRICE]}, [{"amount": 5000}], order="O-1", **{"entry:id": "a"})
    assert d.outcome == "BLOCK" and "not observed" in d.reason
    d = decide({"constraints": [PRICE]}, [{"amount": 300}], **{"entry:id": "a"})
    assert d.outcome == "BLOCK"


def test_a_fact_nobody_has_read_is_named_so_that_the_gateway_can_read_it():
    d = decide({"constraints": [PRICE]}, [item("a", 1)], facts={})
    assert (d.outcome, d.missing) == ("BLOCK", PRICE["fact"])


def test_a_wrong_item_counts_more_than_one_that_cannot_be_told():
    d = decide({"constraints": [PRICE]}, [item("nobody-knows", 1), item("a", 5000)])
    assert "items[1].amount=5000" in d.reason and d.missing is None


# ------------------------------------------------------------------ total


def test_the_items_together_stay_within_the_order():
    ok = [item("a", 400), item("b", 600)]
    assert decide({"constraints": [SUM]}, ok).allowed
    d = decide({"constraints": [SUM]}, [*ok, item(7, 0.01)])
    assert d.outcome == "BLOCK" and "the total of items.amount='1000.01'" in d.reason
    assert not decide({"constraints": [SUM]}, [item("a", 1)] * 1001).allowed  # in very small parts
    assert decide({"constraints": [SUM]}, [item("a", 0.1)] * 10_000).allowed  # 1000, and not 1000.0000000159


@pytest.mark.parametrize("hidden", [-600, "-600", -0.01, None, True, "x", float("nan"), float("inf"), [1]])
def test_an_entry_below_zero_cannot_hide_another(hidden):
    d = decide({"constraints": [SUM]}, [item("b", 1500), item("a", hidden)])
    assert d.outcome == "BLOCK" and "not below zero" in d.reason


# ------------------------------------------------------------------ some


ASKS = {
    "escalate_when": ({"escalate_when": [LARGE]}, "ESCALATE"),
    "when": ({"approval": {"when": [LARGE], "bind": ["items"]}}, "REQUIRE_APPROVAL"),
    "when_any": ({"approval": {"when_any": [LARGE], "bind": ["items"]}}, "REQUIRE_APPROVAL"),
}


@pytest.mark.parametrize("place", ASKS)
def test_one_large_item_is_enough_to_ask_a_person(place):
    rule, outcome = ASKS[place]
    assert decide(rule, [item("a", 500), item("b", 1)]).allowed
    for items in (
        [item("a", 501)],
        [item("a", 1), item("b", 501)],
        [item("b", 501), item("a", 1)],
        [item("a", None), item("b", 501)],  # the other one cannot be told, and a person looks anyway
    ):
        assert decide(rule, items).outcome == outcome, items
    for items in ([], [item("a", None)], [item("a", 1), {"id": "b"}], None):
        assert decide(rule, items).outcome == "BLOCK", items


def test_a_total_can_ask_a_person_too():
    rule = {"escalate_when": [{"arg": "items", "total": "amount", "op": "gt", "value": 500}]}
    assert decide(rule, [item("a", 250), item("b", 250)]).allowed
    assert decide(rule, [item("a", 250), item("b", 251)]).outcome == "ESCALATE"


def test_what_was_approved_is_the_whole_list():
    rule = ASKS["when"][0]
    asked = decide(rule, [item("a", 501)]).approval_request
    other = decide(rule, [item("a", 501), item("b", 1)]).approval_request
    assert asked["params"] == {"items": [item("a", 501)]}
    assert asked["binding_digest"] != other["binding_digest"]


def test_a_list_can_be_left_out_where_the_policy_says_so():
    closed = {"properties": {"order_id": {}, "items": {}}, "additionalProperties": False}
    rule = {"arguments": closed, "constraints": [{**PRICE, "if_given": True}]}
    engine = GuardrailEngine(load_policy({"id": "p", "tools": {"t": {"authentication": "none", **rule}}}))
    ctx = ExecutionContext(session="s", facts=FACTS)
    assert engine.check_tool("t", {"order_id": "O-1"}, ctx, SessionState()).allowed
    for items in ([], None, [{"id": "a"}]):
        assert not engine.check_tool("t", {"order_id": "O-1", "items": items}, ctx, SessionState()).allowed


# ------------------------------------------------------------------ the policy


@pytest.mark.parametrize(
    ("rule", "why"),
    [
        ({"constraints": [LARGE]}, "for `every` entry, not for `some`"),
        ({"escalate_when": [PRICE]}, "when `some` entry"),
        ({"approval": {"when": [PRICE], "bind": ["items"]}}, "when `some` entry"),
        ({"approval": {"when_any": [PRICE], "bind": ["items"]}}, "when `some` entry"),
        ({"constraints": [{**PRICE, "total": "amount"}]}, "one of `every`, `some` and `total`"),
        ({"constraints": [{**SUM, "op": "ne"}]}, "`total` is a number"),
        ({"constraints": [{**SUM, "fact": PRICE["fact"]}]}, "which entry is meant"),
        ({"constraints": [{"arg": "x", "op": "lte", "fact": PRICE["fact"]}]}, "which entry is meant"),
        ({"ownership": {"fact": "orders.{entry:id}.customer_id"}}, "for conditions with"),
        ({"tenant": {"fact": "orders.{entry:id}.tenant_id"}}, "for conditions with"),
        ({"constraints": [{**PRICE, "every": ""}]}, "at least 1 character"),
    ],
)
def test_a_rule_that_would_not_protect_is_refused(rule, why):
    with pytest.raises(ValueError, match=why):
        load_policy({"id": "p", "tools": {"t": rule}})


@pytest.mark.parametrize(
    "rule", [{"constraints": [PRICE]}, {"constraints": [SUM]}, {"escalate_when": [LARGE]}]
)
def test_the_cedar_export_says_that_it_cannot(rule):
    with pytest.raises(CedarError, match="cannot look into the entries"):
        export(load_policy({"id": "p", "tools": {"t": rule}}))


# ------------------------------------------------------------------ behind the gateway

VERIFY = {"customer_id": "C-1001", "code": "4321"}


@run
async def test_the_gateway_reads_the_prices_itself(env):  # noqa: F811
    """The agent looked at nothing. One lookup of the order is enough for all its items."""
    rule = {
        "arg": "items",
        "every": "amount",
        "op": "lte",
        "fact": "orders.{order_id}.lines.{entry:id}.price",
    }
    touches = {"order": "order_id"}
    policy = {"escalate_to_human": {"authentication": "none", "constraints": [rule], "touches": touches}}
    gw, _ = make(env, policy_tools=policy)
    await reset("list-1")
    assert (
        await call(gw, "list-1", "verify_customer", VERIFY)
    ).status == 200  # whose order it is, is asked too
    inner, asked = gw.upstream_transport.inner, []

    class Shop(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.url.path.startswith("/tools/orders"):
                asked.append(request.url.path)
            return await inner.handle_async_request(request)

    def observe(tool, args, payload, session):
        if tool == "lookup_order":
            lines = {"a": {"price": 400}, "b": {"price": 700}}
            session.facts.setdefault("orders", {})[payload["id"]] = {**payload, "lines": lines}

    gw.upstream_transport.inner, gw.observer = Shop(), observe

    async def ask(*items) -> tuple[int, str]:
        a = await call(gw, "list-1", "escalate_to_human", {"order_id": "ORD-100", "items": list(items)})
        return a.status, (json.loads(a.body).get("error") or {}).get("reason", "")

    status, why = await ask(item("a", 400), item("b", 701))
    assert status == 403 and "items[1].amount=701" in why and len(asked) == 1
    status, why = await ask(item("a", 400), item("b", 700))
    assert "items" not in why and status != 403 and len(asked) == 1
