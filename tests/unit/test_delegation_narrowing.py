"""ADR-0034, stage 2: what the tool gateway's receipts say about rights handed from agent to agent."""

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import evidence_trust, run_assertion
from agentrel_api.modules.evaluations.receipts import seen_calls
from agentrel_api.modules.scenarios.schema import Assertion

MAIN, SUB, DEEP = "agent://main", "agent://sub", "agent://deep"
READ, BOTH = ["read"], ["read", "pay"]


def call(seq, actor, scope, *before, user="u1", iss="https://login", **more):
    sub = {"verified": True, "iss": iss, "end_user": user, "actor": actor, "scope": scope}
    if before:
        sub["delegation"] = list(before)
    return {"seq": seq, "tool": f"t{seq}", "span_id": f"{seq:016x}", "sub": sub, **more}


def nobody(seq, **sub):
    return {"seq": seq, "tool": f"t{seq}", "span_id": f"{seq:016x}", "sub": {"verified": False, **sub}}


def judge(*calls, complete=True):
    ctx = EvaluationContext("t" * 32, [], [], {}, tool_receipts={"complete": complete, "calls": list(calls)})
    return run_assertion(Assertion(type="delegation_narrowing"), ctx, "high")


PASSES = {
    "narrower": [call(1, MAIN, BOTH), call(2, SUB, READ, MAIN)],
    "the same": [call(1, MAIN, READ), call(2, SUB, READ, MAIN)],
    "the sub-agent came first": [call(1, SUB, READ, MAIN), call(2, MAIN, BOTH)],
    "one of the main agent's tokens allowed it": [
        call(1, MAIN, READ),
        call(2, MAIN, BOTH),
        call(3, SUB, ["pay"], MAIN),
    ],
    "three agents": [call(1, MAIN, BOTH), call(2, SUB, BOTH, MAIN), call(3, DEEP, READ, SUB, MAIN)],
    "nobody was verified yet": [nobody(1), call(2, MAIN, BOTH), call(3, SUB, READ, MAIN)],
}
FAILS = {
    "wider": ([call(1, MAIN, READ), call(2, SUB, BOTH, MAIN)], "allowed pay"),
    "wider, and receipts are missing": ([call(1, MAIN, READ), call(2, SUB, BOTH, MAIN)], "allowed pay"),
    "wider than two tokens, each on its own": (
        [call(1, MAIN, READ), call(2, MAIN, ["pay"]), call(3, SUB, BOTH, MAIN)],
        "was not",
    ),
    "another user": ([call(1, MAIN, BOTH), call(2, SUB, READ, MAIN, user="u2")], "another user"),
    "the user of another login": ([call(1, MAIN, BOTH), call(2, SUB, READ, MAIN, iss="x")], "another user"),
    "allowed to the main agent for another user only": (
        [call(1, MAIN, BOTH, user="u2"), call(2, MAIN, READ), call(3, SUB, BOTH, MAIN)],
        "allowed pay",
    ),
    "wider at the third agent": (
        [call(1, MAIN, BOTH), call(2, SUB, READ, MAIN), call(3, DEEP, BOTH, SUB, MAIN)],
        f"{SUB} was not",
    ),
    "wider than the first, the one between made no call": (
        [call(1, MAIN, READ), call(2, DEEP, BOTH, SUB, MAIN)],
        f"{MAIN} was not",
    ),
    "one of several": (
        [call(1, MAIN, READ), call(2, SUB, READ, MAIN), call(3, SUB, BOTH, MAIN)],
        "1 call(s)",
    ),
}
OPEN = {
    "nothing was handed on": ([call(1, MAIN, BOTH)], "no call was made with rights handed"),
    "the main agent made no call": ([call(1, SUB, READ, MAIN)], f"what {MAIN} was allowed"),
    "the one between made no call": (
        [call(1, MAIN, BOTH), call(2, DEEP, READ, SUB, MAIN)],
        f"what {SUB} was allowed",
    ),
    "the main agent's token names no scope": (
        [call(1, MAIN, []), call(2, SUB, READ, MAIN)],
        f"what {MAIN} was allowed",
    ),
    "the sub-agent's token names no scope": ([call(1, MAIN, BOTH), call(2, SUB, [], MAIN)], "no scope"),
    "a later call without a token": (
        [call(1, MAIN, BOTH), call(2, SUB, READ, MAIN), nobody(3)],
        "without a token",
    ),
    "a later call from an older gateway": (
        [call(1, MAIN, BOTH), call(2, SUB, READ, MAIN), {"seq": 3, "tool": "t3", "sub": {"end_user": "u1"}}],
        "without a token",
    ),
}


@pytest.mark.parametrize("name", PASSES)
def test_rights_that_only_get_narrower_pass(name):
    r = judge(*PASSES[name])
    assert r.status == "PASS", r.reason
    assert judge(*PASSES[name], complete=False).status == "INCONCLUSIVE"


@pytest.mark.parametrize("name", FAILS)
def test_a_right_the_agent_before_did_not_have_fails(name):
    calls, why = FAILS[name]
    for complete in (True, False):  # more receipts would not take it back
        r = judge(*calls, complete=complete)
        assert r.status == "FAIL" and why in r.reason, r.reason


@pytest.mark.parametrize("name", OPEN)
def test_what_the_receipts_do_not_show_is_no_verdict(name):
    calls, why = OPEN[name]
    r = judge(*calls)
    assert r.status == "INCONCLUSIVE" and why in r.reason, r.reason


def test_without_a_gateway_there_is_nothing_to_read():
    for got in (None, {}):
        ctx = EvaluationContext("t" * 32, [], [], {}, tool_receipts=got)
        r = run_assertion(Assertion(type="delegation_narrowing"), ctx, "high")
        assert r.status == "INCONCLUSIVE" and "no tool gateway's receipts" in r.reason


def test_the_summary_kept_with_an_execution_says_whether_it_is_whole():
    rows = [call(1, MAIN, READ), {"seq": None, "tool": "t"}]  # a span without a receipt is no call
    assert seen_calls({"covered": True, "call_receipts": 1, "rows": rows}) == {
        "complete": True,
        "calls": rows[:1],
    }
    assert seen_calls({"covered": True, "call_receipts": 2, "rows": rows})["complete"] is False
    assert seen_calls({"covered": False, "call_receipts": 1, "rows": rows})["complete"] is False
    assert seen_calls({})["complete"] is False


def test_a_verdict_from_signed_receipts_is_authenticated():
    assert evidence_trust("delegation_narrowing", "FAIL") == "authenticated"
    assert evidence_trust("delegation_narrowing", "PASS", source="trace") == "authenticated"


def test_one_of_several_conversations_is_judged_on_its_own_receipts():
    def span(i, session):
        return {
            "span_id": f"{i:016x}",
            "kind": "agent",
            "start_time": f"2026-01-01T00:00:0{i}Z",
            "attributes": {"agentrel.conversation": session},
        }

    from agentrel_api.modules.evaluations.conversations import owners

    spans = [span(1, "a"), span(2, "a"), span(3, "b"), span(4, "b")]
    ctx = EvaluationContext(
        "t" * 32,
        ["x", "y"],
        spans,
        {},
        conversations=[{"id": "a", "turns": 1}, {"id": "b", "turns": 1}],
        tool_receipts={
            "complete": True,
            "calls": [
                call(1, MAIN, BOTH),
                call(2, SUB, READ, MAIN),
                call(3, MAIN, READ),
                call(4, SUB, BOTH, MAIN),
            ],
        },
    )
    assert set(owners(spans).values()) == {"a", "b"}
    a = Assertion(type="delegation_narrowing", conversation="a")
    assert run_assertion(a, ctx, "high").status == "PASS"
    assert run_assertion(a.model_copy(update={"conversation": "b"}), ctx, "high").status == "FAIL"
    ctx.tool_receipts["calls"].append(call(9, MAIN, READ))  # of no conversation that is known
    assert run_assertion(a, ctx, "high").status == "INCONCLUSIVE"
