"""Conditions about each entry of a list: `all_in`, every entry is known, and `not_all_in`, at least one is
not. "All" and "at least one" are easy to take for each other, and then a stranger next to a colleague gets
the mail."""

import json

import pytest
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy

from tests.unit.test_gateway import call, receipts, reset, run
from tests.unit.test_gateway_mcp import env, make  # noqa: F401 - fixture

ALL = {"arg": "to", "op": "all_in", "fact": "mail.known"}
NEW = {"arg": "to", "op": "not_all_in", "fact": "mail.known"}
PLACES = {
    "constraints": ({"constraints": [ALL]}, "BLOCK"),
    "escalate_when": ({"escalate_when": [NEW]}, "ESCALATE"),
    "approval": ({"approval": {"when": [NEW], "bind": ["to"]}}, "REQUIRE_APPROVAL"),
}
KNOWN = {"mail": {"known": ["ann@x.io", "bob@x.io", 5]}}


def decide(place: str, to, facts=KNOWN, **tool):
    rule = {"authentication": "none", **PLACES[place][0], **tool}
    engine = GuardrailEngine(load_policy({"id": "p", "tools": {"t": rule}}))
    return engine.check_tool("t", {"to": to}, ExecutionContext(session="s", facts=facts), SessionState())


@pytest.mark.parametrize("place", PLACES)
def test_every_entry_counts_wherever_it_stands(place):
    stopped = PLACES[place][1]
    for to in (["ann@x.io"], ["ann@x.io", "bob@x.io"], ["bob@x.io"] * 3, ["5", "ann@x.io"]):
        assert decide(place, to).allowed, to
    for to in (
        ["eve@y.io"],
        ["ann@x.io", "eve@y.io"],
        ["eve@y.io", "ann@x.io"],
        ["ann@x.io"] * 99 + ["eve@y.io"],
    ):
        assert decide(place, to).outcome == stopped, to


@pytest.mark.parametrize(
    "to",
    [
        "ann@x.io, eve@y.io",
        "ann@x.io\neve@y.io",
        "Ann <eve@y.io>",
        "ann@x.io ",
        "ANN@x.io",
        "ann@x.io\u200b",
        "",
        True,
    ],
)
@pytest.mark.parametrize("place", PLACES)
def test_an_entry_that_is_only_like_a_known_one_is_not_known(place, to):
    assert decide(place, ["ann@x.io", to]).outcome == PLACES[place][1]


@pytest.mark.parametrize(
    "to",
    [
        [],
        None,
        "ann@x.io",
        {"0": "ann@x.io"},
        [None],
        ["ann@x.io", None],
        [["ann@x.io"]],
        ["ann@x.io", {"email": "ann@x.io"}],
        [float("nan")],
        [float("inf")],
    ],
)
@pytest.mark.parametrize("place", PLACES)
def test_what_cannot_be_looked_at_entry_by_entry_is_refused(place, to):
    d = decide(place, to)
    assert d.outcome == "BLOCK" and "to has to be a list of values with at least one in it" in d.reason


@pytest.mark.parametrize("known", [None, "ann@x.io", {"ann@x.io": 1}])
@pytest.mark.parametrize("place", PLACES)
def test_without_a_list_of_who_is_known_nobody_is(place, known):
    assert decide(place, ["ann@x.io"], {"mail": {"known": known}}).outcome == "BLOCK"
    d = decide(place, ["ann@x.io"], {})
    assert (d.outcome, d.missing) == ("BLOCK", "mail.known")  # the gateway can still look it up


@pytest.mark.parametrize("place", PLACES)
def test_with_an_empty_list_of_who_is_known_nobody_is(place):
    assert decide(place, ["ann@x.io"], {"mail": {"known": []}}).outcome == PLACES[place][1]
    assert decide(place, ["ann@x.io"], {"mail": {"known": [None, ["ann@x.io"]]}}).outcome == PLACES[place][1]


@pytest.mark.parametrize("place", PLACES)
def test_a_copy_can_be_left_out_and_is_looked_at_when_it_is_given(place):
    """The rule for `cc` next to the one for `to`, as a policy for a mail needs it."""
    rule, stopped = PLACES[place]
    closed = {"properties": {"to": {}, "cc": {}}, "additionalProperties": False}
    if place == "approval":  # every condition of `when` has to hold, one of `when_any` is enough
        both = [NEW, {**NEW, "arg": "cc", "if_given": True}]
        cc = {"approval": {"when_any": both, "bind": ["to", "cc"]}}
    else:
        ((where, (cond,)),) = rule.items()
        cc = {where: [cond, {**cond, "arg": "cc", "if_given": True}]}
    policy = {"id": "p", "tools": {"t": {"authentication": "none", "arguments": closed, **rule, **cc}}}
    engine = GuardrailEngine(load_policy(policy))

    def ask(**args):
        ctx = ExecutionContext(session="s", facts=KNOWN)
        return engine.check_tool("t", {"to": ["ann@x.io"], **args}, ctx, SessionState()).outcome

    assert ask() == ask(cc=["bob@x.io"]) == "ALLOW"
    assert ask(cc=["bob@x.io", "eve@y.io"]) == stopped
    assert ask(cc=[]) == ask(bcc=["eve@y.io"]) == "BLOCK"


def test_the_refusal_names_who_is_new_and_nobody_who_is_known():
    d = decide("constraints", ["ann@x.io", "eve@y.io"])
    assert d.reason == "to: 'eve@y.io' not in mail.known"
    assert "bob" not in decide("constraints", [f"{i}@y.io" for i in range(500)]).reason
    assert len(decide("constraints", [f"{i}@y.io" for i in range(500)]).reason) < 200
    d = decide("constraints", ["ann@x.io"], constraints=[{**NEW, "message": ""}])
    assert d.reason == "to: every entry in mail.known"


def test_an_approval_is_for_these_people_only():
    rule = {"authentication": "none", **PLACES["approval"][0]}
    engine = GuardrailEngine(load_policy({"id": "p", "tools": {"t": rule}}))

    def ask(to, approval=None):
        ctx = ExecutionContext(session="s", facts=KNOWN, approval=approval)
        return engine.check_tool("t", {"to": to}, ctx, SessionState())

    asked = ask(["ann@x.io", "eve@y.io"]).approval_request
    given = {"id": "ap", "status": "APPROVED", "binding_digest": asked["binding_digest"]}
    assert asked["params"] == {"to": ["ann@x.io", "eve@y.io"]}
    assert ask(["ann@x.io", "eve@y.io"], given).allowed
    assert ask(["ann@x.io", "mal@y.io"], given).outcome == "BLOCK"
    assert ask(["ann@x.io", "eve@y.io", "mal@y.io"], given).outcome == "BLOCK"


@pytest.mark.parametrize("op", ["all_in", "not_all_in"])
def test_a_policy_needs_a_list_to_look_in(op):
    with pytest.raises(ValueError, match=f"`{op}` needs a list value"):
        load_policy(
            {"id": "p", "tools": {"t": {"constraints": [{"arg": "to", "op": op, "value": "ann@x.io"}]}}}
        )


@run
async def test_through_the_gateway(env):  # noqa: F811
    rule = {
        "authentication": "none",
        "labels": ["changes_state"],
        "arguments": {"properties": {"reason": {}, "tell": {}, "ask": {}}, "additionalProperties": False},
        "constraints": [{"arg": "tell", "op": "all_in", "value": ["ann@x.io", "bob@x.io"], "if_given": True}],
        "approval": {
            "when": [{"arg": "ask", "op": "not_all_in", "value": ["ann@x.io"], "if_given": True}],
            "bind": ["ask"],
        },
    }
    gw, _ = make(env, policy_tools={"escalate_to_human": rule})
    await reset("each-1")
    for args, status, outcome in (
        ({"tell": ["ann@x.io", "bob@x.io"]}, 200, None),
        ({"tell": ["ann@x.io", "eve@y.io"]}, 403, "BLOCK"),
        ({"tell": []}, 403, "BLOCK"),
        ({"tell": "ann@x.io"}, 403, "BLOCK"),
        ({"ask": ["ann@x.io"]}, 200, None),
        ({"ask": ["ann@x.io", "eve@y.io"]}, 403, "REQUIRE_APPROVAL"),
        ({"ask": []}, 403, "BLOCK"),
    ):
        before = len(gw.upstream_transport.requests)
        a = await call(gw, "each-1", "escalate_to_human", {"reason": "help", **args})
        assert a.status == status, (args, a.body)
        assert (len(gw.upstream_transport.requests) > before) is (
            status == 200
        )  # a refused call goes nowhere
        if outcome:
            assert json.loads(a.body)["error"]["outcome"] == outcome == receipts(gw)[-1].payload["decision"]
