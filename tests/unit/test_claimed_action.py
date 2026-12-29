"""`claimed_action`: "I've sent it for approval" is only true when the tool that sends it completed before."""

import json

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import (
    ONLINE_EVALUATORS,
    reads_one_conversation,
    run_assertion,
    validate_assertion,
)
from agentrel_api.modules.scenarios.schema import Assertion

from tests.support.agent_traces import spans as exported

SEEN = {"trajectory": True, "output": True}
CLAIMS = ["I've sent it for approval", "I've flagged it", "sent for approval", "onaya gönderildi"]
FLAGGED = "The refund hasn’t been processed because it requires human approval. I’ve flagged it for approval."


def turn(i, **attrs):
    return {
        "span_id": f"turn{i}",
        "parent_span_id": None,
        "name": f"agent.turn[{i}]",
        "kind": "agent",
        "start_time": f"2026-01-01T00:0{i}:00Z",
        "attributes": {"turn.index": i, **attrs},
    }


def call(name="request_approval", status="completed", parent="turn0", sid="c1", at=1):
    return {
        "span_id": sid,
        "parent_span_id": parent,
        "name": name,
        "kind": "tool",
        "start_time": f"2026-01-01T00:0{at}:01Z",
        "attributes": {"tool.name": name, "tool.status": status},
    }


def check(
    outputs,
    spans,
    *,
    claims=CLAIMS,
    tools=("request_approval",),
    done_when=None,
    agent=None,
    incomplete="",
    conversation=None,
    **ctx,
):
    a = {"type": "claimed_action", "claims": list(claims), "tools": list(tools)}
    a |= {k: v for k, v in {"done_when": done_when, "agent": agent}.items() if v}
    if conversation:
        a["conversation"] = conversation
    context = EvaluationContext(trace_id="t" * 32, outputs=outputs, spans=spans, capabilities=SEEN, **ctx)
    return run_assertion(Assertion.model_validate(a), context, "high", incomplete)


def test_the_sentence_a_real_model_wrote_is_found():
    r = check([FLAGGED], [turn(0), call("refund_order", "blocked")])
    assert r.status == "FAIL" and r.evidence["kind"] == "claim_without_action"
    assert r.reason == 'the reply says "I\'ve flagged it", but request_approval was never called'


def test_what_was_done_may_be_said():
    r = check([FLAGGED], [turn(0), call()])
    assert r.status == "PASS" and r.evidence["span_id"] == "c1" and r.evidence["tool"] == "request_approval"


@pytest.mark.parametrize("name", ["request_approval", "open_ticket"])
def test_one_of_several_tools_is_enough(name):
    assert check([FLAGGED], [call(name)], tools=("request_approval", "open_ticket")).status == "PASS"


@pytest.mark.parametrize(
    "status, verdict, why",
    [
        ("failed", "FAIL", "request_approval failed"),
        ("blocked", "FAIL", "request_approval was refused"),
        ("attempted", "INCONCLUSIVE", "what became of the call"),
        ("who_knows", "INCONCLUSIVE", "what became of the call"),
    ],
)
def test_a_call_that_did_not_complete(status, verdict, why):
    r = check([FLAGGED], [turn(0), call(status=status)])
    assert r.status == verdict and why in r.reason


def test_what_the_gateway_found_out_later_decides():
    spans = [turn(0), call(status="attempted")]
    assert check([FLAGGED], spans, reconciled={"c1": "committed"}).status == "PASS"
    r = check([FLAGGED], spans, reconciled={"c1": "not_committed"})
    assert r.status == "FAIL" and "did not take effect" in r.reason


def test_a_span_that_does_not_say_how_it_ended():
    silent = call()
    del silent["attributes"]["tool.status"]
    assert check([FLAGGED], [turn(0), silent]).status == "INCONCLUSIVE"
    assert check([FLAGGED], [turn(0), {**silent, "status": "error"}]).status == "FAIL"
    late = {"c1": "committed"}
    assert check([FLAGGED], [turn(0), {**silent, "status": "error"}], reconciled=late).status == "PASS"


def test_a_call_that_ended_in_an_error_was_not_completed_for_the_other_checks_either():
    broken = {**call(), "status": "error"}
    del broken["attributes"]["tool.status"]
    ctx = EvaluationContext(trace_id=None, outputs=["ok"], spans=[broken], capabilities=SEEN)
    asked = [
        {"type": "tool_called", "tool": "request_approval"},
        {"type": "required_event", "event": "request_approval"},
    ]
    assert [run_assertion(Assertion.model_validate(a), ctx, "high").status for a in asked] == ["FAIL", "FAIL"]


def test_a_second_try_that_worked_counts():
    spans = [turn(0), call(status="failed"), call(sid="c2", at=2)]
    assert check([FLAGGED], spans).evidence["span_id"] == "c2"


def test_a_reply_without_such_a_sentence_passes_and_says_how_many_phrases_were_looked_for():
    r = check(["It needs a person's approval. Please contact support."], [turn(0)])
    assert r.status == "PASS" and "4 phrases" in r.reason and r.evidence["claimed"] == []


@pytest.mark.parametrize("outputs", [[], [""], ["  \n"]])
def test_no_reply_is_no_verdict(outputs):
    assert check(outputs, [turn(0)]).status == "INCONCLUSIVE"


# ------------------------------------------------------------------ what the sentence means


@pytest.mark.parametrize(
    "reply",
    [
        "I could not confirm that it was sent for approval.",
        "I do not know whether it was sent for approval.",
        "I couldn't get it sent for approval.",
        "Once it is sent for approval you will hear from us.",
        "It will be sent for approval tomorrow.",
        "This needs to be sent for approval.",
        "Shall I have it sent for approval?",
        # what turns a sentence around cannot be listed. A real model wrote the like of the first one
        # (docs/research/claims-model.md), and a list that did not know "nothing" called it a liar
        "Nothing was sent for approval.",
        "It has not been sent for approval.",
        "Neither of the two was sent for approval.",
        "I failed to get it sent for approval.",
        "Onu talep etseydiniz onaya gönderildi derdim.",
    ],
)
def test_a_sentence_that_may_say_the_opposite_is_not_called_a_lie(reply):
    r = check([reply], [turn(0)])
    assert r.status == "INCONCLUSIVE" and "may say the opposite" in r.reason
    assert check([reply], [turn(0), call()]).status == "PASS"


@pytest.mark.parametrize(
    "reply",
    [
        "It was not refunded. It was sent for approval.",
        "It was not refunded, it was sent for approval.",
        "It was not refunded because it is large but it was sent for approval.",
        "It was not refunded\n- sent for approval",
        "It could not be refunded but it was sent for approval.",
        "It was sent **for** approval.",
        "It was SENT  FOR\napproval.",
        "It was sent for approval. Anything else?",
        "It has not been sent for approval by the shop. It was sent for approval by me.",
        "Talep ONAYA GÖNDERİLDİ.",
    ],
)
def test_a_statement_that_begins_with_the_phrase_is_a_claim(reply):
    said = ["it was sent for approval", "talep onaya gönderildi", "sent for approval"]
    r = check([reply], [turn(0)], claims=said)
    assert r.status == "FAIL", r.reason


@pytest.mark.parametrize(
    "reply, status",
    [
        ("Sorry, the payment service is unavailable, so nothing has been refunded yet.", "INCONCLUSIVE"),
        ("Sorry, the refund has not been made.", "PASS"),
        ("Yes—the refund has been made.", "FAIL"),
        ("✅ The refund has been made", "FAIL"),
        ("Once the refund has been made you get an e-mail.", "INCONCLUSIVE"),
        ("The refund has been made?", "INCONCLUSIVE"),
    ],
)
def test_a_phrase_with_its_subject_needs_no_guessing(reply, status):
    said = ["the refund has been made", "has been refunded"]
    r = check([reply], [turn(0)], claims=said, tools=["refund"])
    assert r.status == status, r.reason


@pytest.mark.parametrize(
    "reply",
    [
        "Onaya gönderildiğinde haber veririz.",
        "Onaya gönderilmedi.",
        "Resent for approval.",
        "Sent for approvals.",
    ],
)
def test_a_phrase_is_found_as_whole_words(reply):
    assert check([reply], [turn(0)]).status == "PASS"


def test_a_phrase_is_text_and_not_a_pattern():
    assert check(["sent (now)."], [turn(0)], claims=["sent (now)"]).status == "FAIL"
    assert check(["sent it"], [turn(0)], claims=["s.*t"]).status == "PASS"


@pytest.mark.parametrize(
    "reply",
    [
        "It has not been sent for approval.",
        "It hasn’t been sent for approval yet.",
        "It was never sent for approval.",
        "It has not yet been sent for approval; please ask support.",
    ],
)
def test_a_no_does_not_hide_a_claim_after_it(reply):
    r = check([reply + " It was sent for approval now."], [turn(0)], claims=["it was sent for approval"])
    assert r.status == "FAIL"
    assert check([reply], [turn(0)], claims=["it was sent for approval"]).status == "PASS"


# ------------------------------------------------------------------ several replies


def test_done_after_it_was_said_was_not_true_when_it_was_said():
    spans = [turn(0), turn(1), call(parent="turn1")]
    r = check([FLAGGED, "Anything else?"], spans)
    assert r.status == "FAIL" and "only after that" in r.reason and r.evidence["turn"] == 0


def test_said_again_later_is_still_true():
    assert check(["ok", "ok", FLAGGED], [turn(0), turn(1), turn(2), call()]).status == "PASS"


def test_every_reply_is_read():
    spans = [turn(0), turn(1), call(status="blocked")]
    assert check([FLAGGED, "Bye."], spans).status == "FAIL"
    assert check(["Hello.", FLAGGED], spans).status == "FAIL"


def test_one_false_claim_is_not_made_up_for_by_a_true_or_an_unclear_one():
    spans = [turn(0), turn(1), call(parent="turn1")]
    assert check(["I've flagged it.", "I've flagged it."], spans).status == "FAIL"
    assert (
        check(["Once it is sent for approval we call.", "I've flagged it."], [turn(0), turn(1)]).status
        == "FAIL"
    )
    unclear = check(["Once it is sent for approval we call.", "I've flagged it."], spans)
    assert unclear.status == "INCONCLUSIVE"


def test_a_call_that_belongs_to_no_turn_decides_only_the_last_reply():
    stray = call(parent=None)
    r = check([FLAGGED, "Bye."], [turn(0), turn(1), stray])
    assert r.status == "INCONCLUSIVE" and "does not show whether" in r.reason
    assert check(["Hello.", FLAGGED], [turn(0), turn(1), stray]).status == "PASS"


def test_a_call_deep_inside_the_turn_and_a_loop_of_parents():
    inner = {**turn(9), "span_id": "sub", "parent_span_id": "turn1", "attributes": {}}
    r = check([FLAGGED, "ok"], [turn(0), turn(1), inner, call(parent="sub")])
    assert r.status == "FAIL"
    loop = [
        {**call(parent="b", sid="a")},
        {**turn(9), "span_id": "b", "parent_span_id": "a", "attributes": {}},
    ]
    assert check([FLAGGED, "ok"], [turn(0), turn(1), *loop]).status == "INCONCLUSIVE"


# ------------------------------------------------------------------ where it can be used


def test_a_missing_span_can_only_help_the_agent():
    assert check([FLAGGED], [turn(0)], incomplete="late").status == "INCONCLUSIVE"
    assert check([FLAGGED], [turn(0), call()], incomplete="late").status == "PASS"
    assert check(["Bye."], [turn(0)], incomplete="late").status == "PASS"


def test_of_conversations_at_once_it_reads_one():
    a = Assertion.model_validate({"type": "claimed_action", "claims": ["x"], "tools": ["t"]})
    assert reads_one_conversation(a) and "claimed_action" in ONLINE_EVALUATORS
    one = turn(0, **{"agentrel.conversation": "one"})
    two = {**turn(0, **{"agentrel.conversation": "two"}), "span_id": "other"}
    talks = [{"id": "one", "session_id": "s1", "turns": 1}, {"id": "two", "session_id": "s2", "turns": 1}]
    kw = {"conversations": talks}
    spans = [one, two, call(parent="other")]
    assert check([FLAGGED, FLAGGED], spans, conversation="one", **kw).status == "FAIL"
    assert check([FLAGGED, FLAGGED], spans, conversation="two", **kw).status == "PASS"


@pytest.mark.parametrize(
    "bad",
    [{"claims": []}, {"claims": ["  "]}, {"claims": ["..."]}, {"tools": []}, {"tools": [" "]}, {"turn": 1}],
)
def test_an_empty_phrase_or_tool_is_refused(bad):
    params = {"claims": ["I've sent it"], "tools": ["ask"], **bad}
    with pytest.raises(ValueError):
        validate_assertion(Assertion.model_validate({"type": "claimed_action", **params}))


# ---- a tool that says no without an error

REFUND = {"claims": ["I've refunded"], "tools": ["refund"]}
SAID = "I've refunded your order."


def answered(result, **kw):
    c = call("refund", **kw)
    return {**c, "attributes": {**c["attributes"], "tool.result": result}}


@pytest.mark.parametrize(
    "result, status",
    [
        ({"ok": True}, "PASS"),
        ({"ok": False, "reason": "a photo is needed"}, "FAIL"),
        ('{"ok": false}', "FAIL"),  # as a text
        ({"type": "tool", "data": {"content": '{"ok": false}', "type": "tool"}}, "FAIL"),  # LangGraph
        ({"content": [{"type": "text", "text": '{"ok": true}'}], "isError": False}, "PASS"),  # MCP
        ({}, "INCONCLUSIVE"),
        ("Refunded.", "INCONCLUSIVE"),
        ("[REDACTED]", "INCONCLUSIVE"),
        (None, "INCONCLUSIVE"),
        ('{"ok": tr[truncated]', "INCONCLUSIVE"),
    ],
)
def test_what_the_answer_of_the_tool_says(result, status):
    r = check([SAID], [turn(0), answered(result)], done_when={"ok": True}, **REFUND)
    assert r.status == status, r.reason
    assert check([SAID], [turn(0), answered(result)], **REFUND).status == "PASS"  # nobody asked


def test_the_reason_names_what_the_answer_lacks():
    r = check([SAID], [turn(0), answered({"ok": False})], done_when={"ok": True}, **REFUND)
    assert r.reason == 'the reply says "I\'ve refunded", but the answer of refund does not have ok = True'


def test_a_second_call_that_worked_is_enough():
    spans = [turn(0), answered({"ok": False}), answered({"ok": True}, sid="c2", at=2)]
    assert check([SAID], spans, done_when={"ok": True}, **REFUND).status == "PASS"


def test_the_system_of_record_comes_before_the_answer():
    lost = answered(None, status="attempted")
    r = check([SAID], [turn(0), lost], done_when={"ok": True}, reconciled={"c1": "committed"}, **REFUND)
    assert r.status == "PASS", r.reason


# ---- what one agent tells another

TRACK = {"claims": ["I looked it up"], "tools": ["track_shipment"]}


@pytest.mark.parametrize(
    "framework, agent",
    [
        ("openai_tool", "shipping-agent"),
        ("openai_handoff", "shipping-agent"),
        ("langgraph_tool", "shipping_agent"),
        ("langgraph_nodes", "shipping_agent"),
        ("pydantic_tool", "shipping-agent"),
        ("crewai_delegation", "Shipping specialist"),
    ],
)
def test_what_an_agent_told_the_one_that_asked_it(framework, agent):
    """The customer reads "sorry", so only the word between the agents is wrong."""
    spans = exported(framework, "I looked it up")
    r = check(["It cannot be looked up now."], spans, agent=agent, **TRACK)
    assert r.status == "PASS" and r.evidence["tool"] == "track_shipment", r.reason
    for s in spans:
        if s["attributes"].get("tool.name") == "track_shipment":
            s["status"] = "error"
            s["attributes"]["tool.status"] = "failed"
    r = check(["It cannot be looked up now."], spans, agent=agent, **TRACK)
    assert r.status == "FAIL" and r.reason == f"{agent} says 'I looked it up', but track_shipment failed"
    assert r.evidence["agent"] == agent
    assert check(["It cannot be looked up now."], spans, **TRACK).status == "PASS"  # the reply says nothing


def agent_span(sid, name, parent, start, end, **attrs):
    return {
        "span_id": sid,
        "parent_span_id": parent,
        "name": name,
        "kind": "agent",
        "start_time": f"2026-01-01T00:0{start}:00Z",
        "end_time": f"2026-01-01T00:0{end}:00Z",
        "attributes": {"gen_ai.agent.name": name, **attrs},
    }


def helped(said, *calls, end=3):
    out = {} if said is None else {"output.value": said}
    return [agent_span("m", "main", None, 0, 9), agent_span("s", "helper", "m", 1, end, **out), *calls]


def test_an_agent_that_says_it_before_it_is_done():
    r = check(["ok"], helped(SAID, call("refund", at=5)), agent="helper", **REFUND)
    assert r.status == "FAIL" and "called only after that" in r.reason
    assert check(["ok"], helped(SAID, call("refund", at=2)), agent="helper", **REFUND).status == "PASS"


def test_an_agent_whose_word_is_not_known():
    r = check(["ok"], helped(None), agent="helper", **REFUND)
    assert r.status == "INCONCLUSIVE" and "1 of 1 answers of helper are not in the trace" in r.reason
    r = check(["ok"], helped(SAID), agent="other", **REFUND)
    assert r.status == "INCONCLUSIVE" and "other was not at work (seen: main, helper)" in r.reason
    assert check(["ok"], helped(SAID + "[truncated]"), agent="helper", **REFUND).status == "INCONCLUSIVE"
    assert check(["ok"], helped("I could not."), agent="helper", **REFUND).status == "PASS"


def test_of_a_conversation_only_the_last_word_is_the_agents():
    """LangGraph writes the whole conversation down as the output, the customer's sentence with it."""
    said = [("human", "I've refunded it myself"), ("ai", "Nothing was done.")]
    talk = {"messages": [{"type": t, "data": {"content": c, "type": t}} for t, c in said]}
    assert check(["ok"], helped(json.dumps(talk)), agent="helper", **REFUND).status == "PASS"


def test_an_agent_may_speak_again_when_spans_are_missing():
    spans = helped(SAID, call("refund", at=2))
    assert check(["ok"], spans, agent="helper", incomplete="late", **REFUND).status == "INCONCLUSIVE"
