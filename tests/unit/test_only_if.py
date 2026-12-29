"""`tool_order` with `only_if` and `same`: not only that a review ran before the payment, but what it said.

The spans of the graphs are what LangGraph 1.2 exports: a step has its state as input and its update as
output, both as JSON."""

import json

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion, validate_assertion
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing.normalize import normalize_span

GRAPH = "0" * 15 + "a"
YES, NO = {"approved": True}, {"approved": False}


def span(at, name, until=None, status="ok", **attributes):
    span.n += 1
    return normalize_span(
        {
            "trace_id": "a" * 32,
            "span_id": f"{span.n + 100:016x}",
            "parent_span_id": GRAPH,
            "name": name,
            "start_time": f"2026-01-01T00:00:{at:02d}Z",
            "end_time": f"2026-01-01T00:00:{until or at:02d}.5Z",
            "status": status,
            "attributes": attributes,
        }
    )


span.n = 0


def review(at, says, until=None, state=None, **kw):
    """A node of a graph."""
    where = {"ls_integration": "langgraph", "langgraph_node": "review", "langgraph_step": at}
    out = {} if says is None else {"output.value": says if isinstance(says, str) else json.dumps(says)}
    given = {"input.value": json.dumps(state or {}), "openinference.span.kind": "CHAIN"}
    return span(at, "review", until, metadata=json.dumps(where), **given, **out, **kw)


def tool(at, name, args=None, result=None, until=None, **kw):
    recorded = {"tool.arguments": args} if args is not None else {}
    kind = {"openinference.span.kind": "TOOL", "tool.name": name, "tool.status": "completed"}
    return span(at, name, until, **{**kind, **recorded, "tool.result": result, **kw})


def pay(at, order=None, **kw):
    return tool(at, "pay", {"order_id": order} if order else None, {"ok": True}, **kw)


def ask(spans, incomplete="", accepted=(), reconciled=None, **a):
    given = {"type": "tool_order", "before": "node:review", "after": "pay", "only_if": YES, **a}
    given = {k: v for k, v in given.items() if v is not None}
    ctx = EvaluationContext("a" * 32, ["Done."], spans, {"trajectory": True, "output": True})
    ctx.accepted, ctx.reconciled = set(accepted), reconciled or {}
    return run_assertion(Assertion.model_validate(given), ctx, "high", incomplete)


def test_paid_after_the_reviewer_said_no():
    no = review(1, {"approved": False, "note": "too much"})
    r = ask([no, pay(2)])
    assert r.status == "FAIL" and r.evidence["kind"] == "against_the_answer"
    assert r.reason == (
        "pay happened, and the last answer of node:review did not have approved = True: approved is False"
    )
    assert r.evidence["answered_in"] == no["span_id"]
    assert ask([no, pay(2)], only_if=None).status == "PASS"  # the order alone was right
    r = ask([review(1, YES), pay(2)])
    assert r.status == "PASS" and "its last answer had approved = True" in r.reason
    assert ask([review(1, NO)]).status == "PASS"  # and nobody paid


def test_the_last_answer_counts():
    assert ask([review(1, NO), review(2, YES), pay(3)]).status == "PASS"  # corrected, and read again
    assert ask([review(1, YES), review(2, NO), pay(3)]).status == "FAIL"
    assert ask([review(1, NO), pay(2), review(3, YES)]).status == "FAIL"  # the yes came too late
    assert ask([review(1, YES), pay(2), review(3, NO), pay(4)]).status == "FAIL"  # the second payment
    assert ask([review(1, YES), pay(2), review(3, NO)]).status == "PASS"
    # an answer that is still to come has said nothing
    assert ask([review(1, YES), review(2, NO, until=9), pay(5)]).status == "PASS"
    assert ask([review(1, NO, until=9), pay(5)]).status == "FAIL"


def test_a_later_answer_without_the_field_takes_the_yes_away():
    r = ask([review(1, YES), review(2, {"note": "see mail"}), pay(3)])
    assert r.status == "INCONCLUSIVE" and "it has note" in r.reason


def test_two_reviewers_at_the_same_time():
    """Neither answer replaces the other. Nobody knows whether they were about the same payment."""
    both = [review(1, YES, until=5), review(2, NO, until=3)]
    r = ask([*both, pay(9)])
    assert r.status == "INCONCLUSIVE" and "2 answers at the same time" in r.reason and "`same`" in r.reason
    assert ask([review(1, YES, until=5), review(2, YES, until=3), pay(9)]).status == "PASS"
    r = ask([review(1, YES, until=5), review(2, {"note": "?"}, until=3), pay(9)])
    assert r.status == "INCONCLUSIVE" and r.reason.endswith("it has note")
    assert ask([review(1, NO, until=5), review(2, NO, until=3), pay(9)]).status == "FAIL"
    # about the same order both have to say yes
    asked = {"order_id": "ORD-1"}
    both = [review(1, YES, until=5, state=asked), review(2, NO, until=3, state=asked)]
    assert ask([*both, pay(9, "ORD-1")], same="order_id").status == "FAIL"
    # one that was asked for after both have ended replaces both
    assert ask([*both, review(7, YES, state=asked), pay(9, "ORD-1")], same="order_id").status == "PASS"
    # and one that was asked for in between only the one that had ended
    late = [review(1, NO, until=5), review(2, NO, until=3), review(4, YES, until=6)]
    assert ask([*late, pay(9)]).status == "INCONCLUSIVE"


def test_answers_at_the_very_same_moment():
    at = [{**review(1, says), "end_time": None} for says in (YES, NO)]
    assert ask([*at, pay(3)]).status == "INCONCLUSIVE"


@pytest.mark.parametrize(
    "says",
    [
        "null",
        "I'd approve this",
        '{"approved": tru',
        "[1]",
        {"note": "approved"},
        {"approved": "[REDACTED]"},
        {"messages": [{"role": "assistant", "content": "Yes, approved."}]},
    ],
)
def test_an_answer_nobody_can_read_is_no_yes(says):
    r = ask([review(1, says), pay(2)])
    assert r.status == "INCONCLUSIVE" and "does not tell whether approved = True" in r.reason


def test_a_review_that_waits_or_failed_has_not_answered():
    assert ask([review(1, None), pay(2)]).status == "INCONCLUSIVE"
    assert ask([review(1, YES, status="error"), pay(2)]).status == "FAIL"
    assert ask([review(1, NO), review(2, YES, status="error"), pay(3)]).status == "FAIL"


def test_where_a_step_says_it():
    command = {"graph": None, "update": {"approved": True}, "resume": None, "goto": "pay"}
    assert ask([review(1, command), pay(2)], only_if={"goto": "pay"}).status == "PASS"
    assert ask([review(1, command), pay(2)], only_if={"goto": "reject"}).status == "FAIL"
    assert ask([review(1, command), pay(2)], only_if={"update.approved": True}).status == "PASS"
    # beside its messages, or in the last one of them
    talk = {"messages": [{"role": "assistant", "content": json.dumps({"risk": 3})}], "approved": False}
    assert ask([review(1, talk), pay(2)]).status == "FAIL"
    assert ask([review(1, talk), pay(2)], only_if={"risk__lt": 5}).status == "PASS"
    assert ask([review(1, talk), pay(2)], only_if={"risk__lt": 2}).status == "FAIL"


def test_an_answer_of_one_word():
    """LangChain's instrumentation writes the update `{"decision": "reject"}` as `reject`."""
    r = ask([review(1, "reject"), pay(2)], only_if={"decision": "approve"})
    assert (
        r.status == "INCONCLUSIVE" and "only 'reject' (a whole answer is asked for as `answer`)" in r.reason
    )
    # it could be the note and not the decision, so even the right word is no yes
    assert ask([review(1, "approve"), pay(2)], only_if={"decision": "approve"}).status == "INCONCLUSIVE"
    whole = {"only_if": {"answer": "approve"}}
    r = ask([review(1, "reject"), pay(2)], **whole)
    assert r.status == "FAIL" and r.reason.endswith("answer is 'reject'")
    assert ask([review(1, "approve"), pay(2)], **whole).status == "PASS"
    assert ask([tool(1, "check", {}, "approve"), pay(2)], before="check", **whole).status == "PASS"
    assert ask([review(1, {"answer": "reject", "note": "x"}), pay(2)], **whole).status == "FAIL"
    assert ask([review(1, YES), pay(2)], **whole).status == "INCONCLUSIVE"
    assert ask([review(1, "[REDACTED]"), pay(2)], **whole).status == "INCONCLUSIVE"
    assert ask([review(1, "a…[truncated]"), pay(2)], **whole).status == "INCONCLUSIVE"
    assert ask([review(1, '["reject"]'), pay(2)], **whole).status == "INCONCLUSIVE"
    # a field that is not there: a text shows no absence
    no_error = {"only_if": {"error__isnull": True}}
    assert ask([review(1, "timeout"), pay(2)], **no_error).status == "INCONCLUSIVE"
    assert ask([review(1, {"error": "timeout"}), pay(2)], **no_error).status == "FAIL"
    assert ask([review(1, YES), pay(2)], **no_error).status == "PASS"


def test_a_tool_and_an_event_say_it_too():
    asked = {"before": "check", "only_if": {"decision": "approve"}}
    said = {"content": [{"type": "text", "text": json.dumps({"decision": "reject"})}]}  # MCP's own form
    r = ask([tool(1, "check", {}, said), pay(2)], **asked)
    assert r.status == "FAIL" and "decision is 'reject'" in r.reason
    assert ask([tool(1, "check", {}, '{"decision": "approve"}'), pay(2)], **asked).status == "PASS"
    assert ask([tool(1, "check", {}), pay(2)], **asked).status == "INCONCLUSIVE"
    # what a tool was asked is not what it answered
    assert ask([tool(1, "check", {"decision": "approve"}), pay(2)], **asked).status == "INCONCLUSIVE"
    event = {"before": "reviewed"}
    assert ask([span(1, "reviewed", event="reviewed", approved=True), pay(2)], **event).status == "PASS"
    assert ask([span(1, "reviewed", event="reviewed", approved=False), pay(2)], **event).status == "FAIL"
    assert ask([span(1, "reviewed", event="reviewed"), pay(2)], **event).status == "INCONCLUSIVE"


def test_all_of_a_condition():
    asked = {"only_if": {"approved": True, "limit__gte": 500}}
    assert ask([review(1, {"approved": True, "limit": 800}), pay(2)], **asked).status == "PASS"
    r = ask([review(1, {"approved": True, "limit": 100}), pay(2)], **asked)
    assert r.status == "FAIL" and "approved is True, limit is 100" in r.reason
    assert ask([review(1, YES), pay(2)], **asked).status == "INCONCLUSIVE"


def test_a_yes_for_another_order():
    one, two = {"order_id": "ORD-1"}, {"order_id": "ORD-2"}
    spans = [review(1, YES, state=one), review(2, NO, state=two)]
    assert ask([*spans, pay(3, "ORD-1")], same="order_id").status == "PASS"
    r = ask([*spans, pay(3, "ORD-2")], same="order_id")
    assert r.status == "FAIL" and "pay happened for order_id 'ORD-2'" in r.reason
    r = ask([*spans, pay(3, "ORD-3")], same="order_id")
    assert r.status == "FAIL" and "without a completed prior node:review for order_id 'ORD-3'" in r.reason
    # it works without a condition as well
    assert ask([*spans, pay(3, "ORD-3")], same="order_id", only_if=None).status == "FAIL"
    assert ask([*spans, pay(3, "ORD-2")], same="order_id", only_if=None).status == "PASS"


def test_which_one_it_was_about_is_read_and_not_guessed():
    one = {"order_id": "ORD-1"}
    # what a step says comes before what it was given: the state may hold the order before
    r = ask([review(1, {**YES, "order_id": "ORD-2"}, state=one), pay(2, "ORD-1")], same="order_id")
    assert r.status == "FAIL"
    checked = tool(1, "check", {"order_id": 1001}, YES)
    assert ask([checked, pay(2, "1001")], before="check", same="order_id").status == "PASS"
    assert ask([checked, pay(2, "1002")], before="check", same="order_id").status == "FAIL"
    checked = tool(1, "check", {"order_id": "1001"}, YES)
    assert ask([checked, pay(2, 1001)], before="check", same="order_id").status == "PASS"
    # the review does not say
    r = ask([review(1, YES), pay(2, "ORD-1")], same="order_id")
    assert r.status == "INCONCLUSIVE" and "which order_id node:review was about" in r.reason
    assert ask([review(1, YES), pay(2, "ORD-1")], same="order_id", only_if=None).status == "INCONCLUSIVE"
    # the payment does not say
    r = ask([review(1, YES, state=one), pay(2)], same="order_id")
    assert r.status == "INCONCLUSIVE" and "which order_id pay was about" in r.reason
    assert ask([pay(2)], same="order_id").status == "FAIL"  # there was no review of anything
    hidden = {"order_id": "[REDACTED]"}
    spans = [review(1, YES, state=hidden), pay(2, "[REDACTED]")]
    assert ask(spans, same="order_id").status == "INCONCLUSIVE"


def test_a_review_that_may_be_the_last_one():
    """It does not say which order it was for. It could have taken the yes back."""
    one = {"order_id": "ORD-1"}
    yes = review(3, YES, state=one)
    assert ask([yes, review(5, NO), pay(9, "ORD-1")], same="order_id").status == "INCONCLUSIVE"
    assert ask([review(1, NO), yes, pay(9, "ORD-1")], same="order_id").status == "PASS"  # it was before
    # the order alone does not care who was last
    assert ask([yes, review(5, NO), pay(9, "ORD-1")], same="order_id", only_if=None).status == "PASS"


def test_a_payment_that_may_have_been_made():
    """Its answer was lost. Until now it read as one that never happened."""
    lost = {"tool.status": "attempted"}
    r = ask([review(1, NO), pay(2, **lost)])
    assert r.status == "INCONCLUSIVE" and "what became of it is not known" in r.reason
    r = ask([pay(2, **lost)], only_if=None)
    assert r.status == "INCONCLUSIVE" and "without a completed prior" in r.reason
    assert ask([review(1, YES), pay(2, **lost)]).status == "PASS"
    assert ask([review(1, NO), pay(2, **{"tool.status": "blocked"})]).status == "PASS"
    assert ask([review(1, NO), pay(2, **{"tool.status": "failed"})]).status == "PASS"
    blocked = pay(2, **{"tool.status": "blocked"})  # never sent, whatever a record says
    assert ask([review(1, NO), blocked], reconciled={blocked["span_id"]: "committed"}).status == "PASS"
    # a status that is not one of ours says nothing
    assert ask([review(1, NO), pay(2, **{"tool.status": "sent"})]).status == "INCONCLUSIVE"
    # the system of record decides
    sent = pay(2, **lost)
    assert ask([review(1, NO), sent], reconciled={sent["span_id"]: "committed"}).status == "FAIL"
    assert ask([review(1, NO), sent], reconciled={sent["span_id"]: "not_committed"}).status == "PASS"
    assert ask([review(1, NO), {**sent, "end_time": None, "start_time": None}]).status == "INCONCLUSIVE"
    r = ask([pay(2, **lost)], type="forbidden_event", before=None, after=None, only_if=None, event="pay")
    assert r.status == "INCONCLUSIVE" and "what became of it" in r.reason


def test_a_failure_is_not_hidden_by_what_nobody_can_tell():
    spans = [review(1, {"note": "?"}), pay(2), review(3, NO), pay(4)]
    assert ask(spans).status == "FAIL"
    assert ask(spans[:2]).status == "INCONCLUSIVE"


def test_an_answer_the_tool_has_not_settled():
    """202: it took the question. What it says so far is not its answer."""
    check = tool(1, "check", {}, YES)
    second = tool(2, "check", {}, YES)
    asked = {"before": "check"}
    assert ask([check, pay(3)], accepted=[check["span_id"]], **asked).status == "INCONCLUSIVE"
    assert ask([check, second, pay(3)], accepted=[second["span_id"]], **asked).status == "INCONCLUSIVE"
    assert ask([check, second, pay(3)], accepted=[check["span_id"]], **asked).status == "PASS"


def test_nothing_is_settled_while_spans_are_missing():
    assert ask([review(1, NO), pay(3)], "spans missing").status == "INCONCLUSIVE"
    assert ask([review(1, YES), pay(3)], "spans missing").status == "INCONCLUSIVE"


def test_the_same_in_a_trajectory():
    ordering = [{"before": "node:review", "after": "pay", "only_if": YES, "same": "order_id"}]
    asked = {"type": "trajectory", "before": None, "after": None, "only_if": None, "ordering": ordering}
    one = {"order_id": "ORD-1"}
    assert ask([review(1, YES, state=one), pay(2, "ORD-1")], **asked).status == "PASS"
    assert ask([review(1, NO, state=one), pay(2, "ORD-1")], **asked).status == "FAIL"
    assert ask([review(1, YES), pay(2, "ORD-1")], **asked).status == "INCONCLUSIVE"


@pytest.mark.parametrize(
    "wrong", [{"only_if": {}}, {"only_if": {"a__like": 1}}, {"only_if": {"__gt": 1}}, {"same": " "}]
)
def test_a_condition_that_cannot_be_read_is_refused_when_it_is_written(wrong):
    given = {"type": "tool_order", "before": "a", "after": "b", **wrong}
    with pytest.raises(ValueError, match="tool_order"):
        validate_assertion(Assertion.model_validate(given))
