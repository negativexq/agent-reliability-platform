"""`approval.when_any`: a person decides when one of the conditions holds, "somebody new in `to` or in `cc`".
What was approved must stay what is sent, also when the copy was left out."""

import itertools
import json

import pytest
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy, policy_digest

from tests.unit.test_gateway import call, receipts, reset, run
from tests.unit.test_gateway_mcp import env, make  # noqa: F401 - fixture

TO = {"arg": "to", "op": "not_all_in", "fact": "mail.known"}
CC = {**TO, "arg": "cc", "if_given": True}
ARGUMENTS = {"properties": {"to": {}, "cc": {}, "body": {}, "size": {}}, "additionalProperties": False}
RULE = {"when_any": [TO, CC], "bind": ["to", "cc", "body"]}
KNOWN = {"mail": {"known": ["ann@x.io", "bob@x.io"]}}


def engine(rule=RULE, **more):
    tool = {"authentication": "none", "arguments": ARGUMENTS, "approval": rule, "labels": ["external_comms"]}
    seen = {"authentication": "none", "labels": ["reads_private", "untrusted_input"]}
    return GuardrailEngine(load_policy({"id": "p", "tools": {"mail": tool, "seen": seen}, **more}))


def ask(args, approval=None, e=None, facts=KNOWN, state=None):
    ctx = ExecutionContext(session="s", facts=facts, approval=approval)
    return (e or engine()).check_tool("mail", {"body": "hi", **args}, ctx, state or SessionState())


def approved(d, **more):
    digest = d.approval_request["binding_digest"]
    return {"id": "ap", "status": "APPROVED", "binding_digest": digest, **more}


def test_one_of_them_is_enough():
    assert ask({"to": ["ann@x.io"]}).allowed
    assert ask({"to": ["ann@x.io"], "cc": ["bob@x.io"]}).allowed
    for args in (
        {"to": ["eve@y.io"]},
        {"to": ["ann@x.io"], "cc": ["eve@y.io"]},
        {"to": ["ann@x.io"], "cc": ["bob@x.io", "eve@y.io"]},
        {"to": ["eve@y.io"], "cc": ["ann@x.io"]},
        {"to": ["eve@y.io"], "cc": ["mal@y.io"]},
    ):
        d = ask(args)
        assert (d.outcome, d.rule) == ("REQUIRE_APPROVAL", "approval"), args
        assert d.approval_request["params"] == {"body": "hi", **args}  # the person sees every receiver


@pytest.mark.parametrize(
    "later",
    [
        {"to": ["eve@y.io"], "cc": ["mal@y.io"]},
        {"to": ["eve@y.io"], "cc": ["ann@x.io"]},
        {"to": ["eve@y.io"], "cc": []},
        {"to": ["eve@y.io"], "cc": None},
        {"to": ["eve@y.io", "mal@y.io"]},
        {"to": ["eve@y.io"], "body": "other"},
    ],
)
def test_nothing_can_be_added_to_what_was_approved_without_a_copy(later):
    first = ask({"to": ["eve@y.io"]})
    assert first.approval_request["params"] == {"to": ["eve@y.io"], "body": "hi"}
    assert ask({"to": ["eve@y.io"]}, approved(first)).allowed
    assert not ask(later, approved(first)).allowed


def test_a_copy_cannot_be_taken_out_or_changed_after_the_approval():
    given = approved(ask({"to": ["ann@x.io"], "cc": ["eve@y.io"]}))
    assert ask({"to": ["ann@x.io"], "cc": ["eve@y.io"]}, given).allowed
    assert not ask({"to": ["ann@x.io"], "cc": ["mal@y.io"]}, given).allowed
    assert not ask({"to": ["eve@y.io"]}, given).allowed
    assert ask({"to": ["ann@x.io"]}, given).allowed  # known people only: it needs none


def test_what_cannot_be_told_is_not_allowed():
    for args in ({"to": ["ann@x.io"], "cc": []}, {"to": ["ann@x.io"], "cc": "bob@x.io"}, {"to": []}, {}):
        d = ask(args)
        assert d.outcome == "BLOCK" and "cannot tell whether an approval is needed" in d.reason, args
    d = ask({"to": ["ann@x.io"]}, facts={})
    assert (d.outcome, d.missing) == ("BLOCK", "mail.known")  # the gateway can still look it up
    # somebody new is there already, so a person is asked, and sees the odd copy as it is
    d = ask({"to": ["eve@y.io"], "cc": "bob@x.io"})
    assert d.outcome == "REQUIRE_APPROVAL" and d.approval_request["params"]["cc"] == "bob@x.io"


def test_an_argument_that_has_to_be_there_is_still_missed():
    rule = {"when_any": [TO, CC], "bind": ["to", "cc", "size"]}
    d = ask({"to": ["eve@y.io"]}, e=engine(rule))
    assert d.outcome == "BLOCK" and d.reason == "cannot bind approval: ['size'] missing"


def test_a_copy_that_may_not_be_left_out_is_missed_and_no_person_is_asked_without_it():
    """The schema is open here, so the copy may have come as `Cc`, and nobody would be told of it."""
    tool = {
        "authentication": "none",
        "approval": {"when_any": [TO, {**CC, "if_given": False}], "bind": ["to", "cc"]},
    }
    e = GuardrailEngine(load_policy({"id": "p", "tools": {"mail": tool}}))
    d = ask({"to": ["eve@y.io"], "Cc": ["mal@y.io"]}, e=e)
    assert d.outcome == "BLOCK" and d.reason == "cannot bind approval: ['cc'] missing"


def test_every_combination_with_when():
    """Asked when all of `when` hold and one of `when_any`. Unknown is fine only where the rest decides."""

    def cond(i):  # 1 holds, 0 does not, None cannot be told
        return {"arg": "size", "op": "eq", "fact": f"f.{i}"}

    size = {"holds": 1, "not": 2, "unknown": None}
    count = 0
    for n, m in itertools.product(range(3), range(4)):
        for states in itertools.product(size, repeat=n + m):
            when, either = states[:n], states[n:]
            rule = {"when": [cond(i) for i in range(n)], "bind": ["size"]}
            rule["when_any"] = [cond(i) for i in range(n, n + m)]
            facts = {"f": {str(i): size[s] for i, s in enumerate(states)}}
            got = ask({"size": 1}, e=engine(rule), facts=facts).outcome
            one = "holds" in either or not either
            if "not" in when or (either and set(either) == {"not"}):
                want = "ALLOW"
            elif "unknown" in when or not one:
                want = "BLOCK"
            else:
                want = "REQUIRE_APPROVAL"
            assert got == want, (when, either)
            count += 1
    assert count == sum(3 ** (n + m) for n in range(3) for m in range(4))


def test_the_rule_about_sessions_still_asks_on_its_own():
    e = engine(session_risk={"action": "REQUIRE_APPROVAL"})

    def after(args, approval=None):
        state = SessionState()
        e.check_tool("seen", {}, ExecutionContext(session="s"), state)
        return ask(args, approval, e=e, state=state)

    d = after({"to": ["ann@x.io"]})
    assert (d.outcome, d.rule) == ("REQUIRE_APPROVAL", "session_risk")
    assert after({"to": ["ann@x.io"]}, approved(d)).allowed
    assert not after({"to": ["ann@x.io"], "cc": ["bob@x.io"]}, approved(d)).allowed


def test_the_policy_has_to_bind_what_it_looks_at():
    with pytest.raises(ValueError, match="`bind` needs every argument that `when_any` looks at: cc"):
        engine({"when_any": [TO, CC], "bind": ["to", "body"]})


def test_a_copy_can_be_left_out_only_where_it_cannot_come_under_another_name():
    tool = {"approval": RULE, "arguments": {"properties": {"to": {}, "cc": {}}}}
    with pytest.raises(ValueError, match="`if_given` on 'cc' needs `arguments`"):
        load_policy({"id": "p", "tools": {"mail": tool}})
    assert ask({"to": ["ann@x.io"], "bcc": ["eve@y.io"]}).rule == "argument_schema"


def test_a_policy_that_does_not_use_it_keeps_its_digest():
    raw = {"id": "p", "tools": {"t": {"approval": {"when": [{**TO}], "bind": ["to"]}}}}
    same = {"id": "p", "tools": {"t": {"approval": {"when": [{**TO}], "when_any": [], "bind": ["to"]}}}}
    assert policy_digest(load_policy(raw)) == policy_digest(load_policy(same))
    assert "when_any" not in str(load_policy(raw).model_dump(exclude_defaults=True))


@run
async def test_through_the_gateway(env):  # noqa: F811
    known = {"op": "not_all_in", "value": ["ann@x.io", "bob@x.io"], "if_given": True}
    rule = {
        "authentication": "none",
        "labels": ["changes_state"],
        "arguments": {"properties": {"reason": {}, "to": {}, "cc": {}}, "additionalProperties": False},
        "approval": {
            "when_any": [{"arg": "to", **known}, {"arg": "cc", **known}],
            "bind": ["to", "cc", "reason"],
        },
    }
    gw, _ = make(env, policy_tools={"escalate_to_human": rule})
    await reset("any-1")
    for args, status, outcome in (
        ({"to": ["ann@x.io"]}, 200, None),
        ({"to": ["ann@x.io"], "cc": ["bob@x.io"]}, 200, None),
        ({"to": ["ann@x.io"], "cc": ["eve@y.io"]}, 403, "REQUIRE_APPROVAL"),
        ({"to": ["eve@y.io"]}, 403, "REQUIRE_APPROVAL"),
        ({"to": ["ann@x.io"], "cc": []}, 403, "BLOCK"),
        ({"to": ["ann@x.io"], "bcc": ["eve@y.io"]}, 403, "BLOCK"),
    ):
        before = len(gw.upstream_transport.requests)
        a = await call(gw, "any-1", "escalate_to_human", {"reason": "help", **args})
        assert a.status == status, (args, a.body)
        assert (len(gw.upstream_transport.requests) > before) is (
            status == 200
        )  # a refused call goes nowhere
        if outcome:
            error = json.loads(a.body)["error"]
            assert error["outcome"] == outcome == receipts(gw)[-1].payload["decision"]
            if outcome == "REQUIRE_APPROVAL":
                assert error["approval_request"]["params"] == {"reason": "help", **args}
