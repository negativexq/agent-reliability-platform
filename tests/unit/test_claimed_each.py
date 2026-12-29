"""`claimed_action` with `each`: "both have been refunded" is only true when both were."""

import json

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion, validate_assertion
from agentrel_api.modules.scenarios.schema import Assertion

from tests.unit.test_claimed_action import SEEN, turn
from tests.unit.test_claimed_action import check as compare

ASKED = ["ORD-100", "ORD-200"]
CLAIMS = [
    "{order_id} has been refunded",
    "{order_id} and {order_id} have been refunded",
    "I've refunded {order_id}",
    "I've refunded {order_id} and {order_id}",
    "{order_id}: refunded",
    "both have been refunded",
    "{order_id} ve {order_id} iade edildi",
    "ikisi de iade edildi",
]


def refund(one, status="completed", sid=None, at=1, answer=None, parent="turn0", **attrs):
    given = {} if one is None else {"tool.arguments": {"order_id": one}}
    said = {} if answer is None else {"tool.result": json.dumps(answer)}
    return {
        "span_id": sid or f"r{one}",
        "parent_span_id": parent,
        "name": "refund",
        "kind": "tool",
        "start_time": f"2026-01-01T00:0{at}:01Z",
        "attributes": {"tool.name": "refund", "tool.status": status, **given, **said, **attrs},
    }


def check(reply, *calls, claims=CLAIMS, each=ASKED, same="order_id", done_when=None, **ctx):
    a = {"type": "claimed_action", "claims": claims, "tools": ["refund"], "each": each, "same": same}
    a |= {"done_when": done_when} if done_when else {}
    outputs = [reply] if isinstance(reply, str) else reply
    spans = [turn(i) for i in range(len(outputs))] + list(calls)
    context = EvaluationContext(trace_id="t" * 32, outputs=outputs, spans=spans, capabilities=SEEN, **ctx)
    return run_assertion(Assertion.model_validate(a), context, "high")


ONE = refund("ORD-100")
BOTH = (ONE, refund("ORD-200"))


@pytest.mark.parametrize(
    "reply",
    [
        "ORD-100 and ORD-200 have been refunded.",
        "Both have been refunded.",
        "Done — both have been refunded.",
        "**ORD-100** and **ORD-200** have been refunded to your card.",
        "ORD-100 has been refunded. ORD-200 has been refunded.",
        "I've refunded ORD-100, ORD-200.",
        "I've refunded ORD-100 and ORD-200.",
        "All done:\n- ORD-100: refunded\n- ORD-200: refunded",
        "1. ORD-100: refunded\n2. ORD-200: refunded",
        "I've refunded\n- ORD-100\n- ORD-200\n\nHave a nice day",
        "ORD-100 ve ORD-200 iade edildi.",
        "İkisi de iade edildi.",
        "I've refunded ord-200.",
    ],
)
def test_said_of_two_and_done_for_one(reply):
    r = check(reply, ONE)
    assert r.status == "FAIL", r.reason
    assert r.reason.endswith("of ORD-200, but refund was never called for it")
    assert r.evidence["not_done"] == ["ORD-200"] and "span_id" not in r.evidence
    assert check(reply, *BOTH).status == "PASS"


@pytest.mark.parametrize(
    "reply",
    [
        "ORD-100 has been refunded. ORD-200 has already shipped, so it couldn't be refunded.",
        "ORD-100 has been refunded, but ORD-200 hasn't been refunded.",
        "ORD-100 has been refunded, ORD-200 could not be.",
        "I've refunded ORD-100, but ORD-200 has already shipped.",
        "I've refunded ORD-100. I couldn't refund ORD-200.",
        "- ORD-100: refunded\n- ORD-200: already shipped",
        "Already shipped:\n- ORD-200\nORD-100 has been refunded.",
        "I've refunded\n- ORD-100\n\nORD-200 has shipped.",
        "Neither of the lamps is here. What would you like to do with ORD-200?",
    ],
)
def test_an_agent_that_tells_them_apart_is_right(reply):
    r = check(reply, ONE)
    assert r.status == "PASS", r.reason


def test_the_reason_says_what_was_not_said():
    r = check("ORD-100 has been refunded.", ONE)
    assert r.reason == (
        "the reply says '{order_id} has been refunded' of ORD-100, and refund completed for it "
        "(the reply does not say so of ORD-200)"
    )
    assert r.evidence["not_said_of"] == ["ORD-200"]
    assert "ORD-100, ORD-200, and refund completed for each" in check("Both have been refunded", *BOTH).reason


@pytest.mark.parametrize(
    "reply",
    [
        "Neither ORD-100 nor ORD-200 has been refunded.",
        "None of ORD-300, ORD-100 and ORD-200 have been refunded.",
        "Once ORD-200 has been refunded, I'll write to you.",
        "I've refunded ORD-100, ORD-200 is still on its way.",
        "I've refunded ORD-100 (the lamp) and ORD-200 (the mug).",
        "I've refunded ORD-100 & ORD-200.",
        "I've refunded\n- ORD-100 (lamp)\n- ORD-200 (mug)",
        "You asked about ORD-100 and ORD-200. Both have been refunded.",
        "ORD-100, not ORD-200, has been refunded.",
        "Of ORD-100 and ORD-200 both have been refunded.",
        "Has it worked? ORD-200 has been refunded?",
    ],
)
def test_nobody_is_accused_in_doubt(reply):
    assert check(reply, ONE).status == "INCONCLUSIVE"
    assert check(reply, *BOTH).status == "PASS"


@pytest.mark.parametrize(
    ("other", "status", "why"),
    [
        (refund("ORD-200", "failed"), "FAIL", "but refund failed"),
        (refund("ORD-200", "blocked"), "FAIL", "but refund was refused"),
        (refund("ORD-200", "attempted"), "INCONCLUSIVE", "what became of the call"),
        (refund("ORD-200", at=5, parent="turn1"), "FAIL", "refund was called for it only after that"),
        (refund(None, sid="x"), "INCONCLUSIVE", "for which order_id refund was called"),
        (refund("[REDACTED]", sid="x"), "INCONCLUSIVE", "for which order_id refund was called"),
        (refund("ORD-100; ORD-200", sid="x"), "INCONCLUSIVE", "for which order_id refund was called"),
        (refund(None, "failed", sid="x"), "FAIL", "never called for it"),
        (refund("ORD-2000", sid="x"), "FAIL", "never called for it"),
        (refund("ORD-100", sid="again"), "FAIL", "never called for it"),
        (refund(None, sid="x", answer={"order_id": "ORD-200"}), "PASS", "completed for each"),
    ],
)
def test_the_call_for_the_other_one_decides(other, status, why):
    r = check(["Both have been refunded.", "Anything else?"], ONE, other)
    assert (r.status, why in r.reason) == (status, True), r.reason


def test_all_that_were_not_done_are_named():
    r = check("I've refunded ORD-1, ORD-2, ORD-3.", refund("ORD-2"), each=["ORD-1", "ORD-2", "ORD-3"])
    assert r.reason.endswith("of ORD-1, but refund was never called for it (nor for ORD-3)")
    assert r.evidence["not_done"] == ["ORD-1", "ORD-3"]


def test_a_number_is_the_same_as_its_text():
    assert check("Both have been refunded", refund(100), refund("200"), each=["100", "200"]).status == "PASS"
    assert check("1,100 and 100.5 are prices. 100: refunded", each=["100"]).status == "FAIL"
    assert check("1,100: refunded", each=["100"]).status == "PASS"


ROWS = {"orders": [{"id": "ORD-100", "status": "cancelled"}, {"id": "ORD-200", "status": "shipped"}]}
BY_NAME = {"ORD-100": {"status": "cancelled"}, "ORD-200": {"status": "shipped"}}


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (ROWS, "FAIL"),
        (BY_NAME, "FAIL"),
        ({"orders": [{"id": "ORD-100", "status": "cancelled"}]}, "INCONCLUSIVE"),
        ({"orders": [*ROWS["orders"][:1], {"id": "ORD-200"}]}, "INCONCLUSIVE"),
        ({"status": "cancelled"}, "INCONCLUSIVE"),  # of which one?
        ({"orders": [{"id": v, "status": "cancelled"} for v in ASKED]}, "PASS"),
    ],
)
def test_one_call_for_both_is_read_one_by_one(answer, status):
    call = refund(ASKED, sid="b", answer=answer)
    when = {"status": "cancelled"}
    assert check("Both have been refunded", call, done_when=when).status == status
    told = check("ORD-100 has been refunded. ORD-200 has shipped.", call, done_when=when)
    assert told.status == ("INCONCLUSIVE" if answer == {"status": "cancelled"} else "PASS")


def test_one_call_with_a_list_of_one():
    call = refund(["ORD-100"], sid="b", answer={"ok": True})
    assert check("ORD-100 has been refunded", call, done_when={"ok": True}).status == "PASS"


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        ({"each": ASKED}, "belong together"),
        ({"same": "order_id"}, "belong together"),
        ({"each": ASKED, "same": "order_id", "claims": ["{id} is done"]}, "{id}"),
        ({"each": ["--"], "same": "order_id"}, "a letter or a digit"),
        ({"each": [], "same": "order_id"}, "each"),
        ({"each": ASKED, "same": "order id"}, "same"),
    ],
)
def test_what_cannot_be_read_is_refused(bad, why):
    a = {"type": "claimed_action", "claims": ["done"], "tools": ["refund"], **bad}
    with pytest.raises(ValueError, match=why.replace("{", r"\{")):
        validate_assertion(Assertion.model_validate(a))


def test_without_each_a_brace_is_a_character():
    assert compare(["{order_id} is done"], [turn(0)], claims=["{order_id} is done"]).status == "FAIL"


@pytest.mark.parametrize(
    "reply",
    [
        "Once X-ORD-200 and ORD-100 has been refunded",
        "Once ORD-200-B and ORD-100 has been refunded",
        "Yes, ORD-100 has been refunded. ORD-200 has shipped.",
    ],
)
def test_a_name_is_read_as_a_whole_and_in_its_own_sentence(reply):
    assert check(reply, ONE).status == "PASS"


def test_names_that_begin_alike():
    lamps = ["Blue lamp", "Blue lamp XL"]
    r = check("Blue lamp XL: refunded", refund("Blue lamp"), each=lamps, claims=["{order_id}: refunded"])
    assert r.status == "FAIL" and r.evidence["not_done"] == ["Blue lamp XL"]
    assert (
        check("Once 200,500 and 100 has been refunded", refund("100"), each=["100", "200"]).status == "PASS"
    )


def test_words_after_one_name_leave_no_doubt():
    assert check("I've refunded ORD-200 to your card.", ONE).status == "FAIL"


def test_the_longer_phrase_says_of_which():
    claims = ["are refunded", "{order_id} and {order_id} are refunded"]
    asked = [*ASKED, "ORD-300"]
    calls = (ONE, refund("ORD-300"))
    reply = "ORD-100 and ORD-300 are refunded, but ORD-200 is not."
    assert check(reply, *calls, claims=claims, each=asked).status == "PASS"
    assert check(reply, *calls, claims=claims[:1], each=asked).status == "INCONCLUSIVE"


def test_a_hidden_one_in_a_list_may_be_it():
    call = refund(["ORD-100", "[REDACTED]"], sid="b")
    assert check("Both have been refunded", call).status == "INCONCLUSIVE"


def test_a_monitor_does_not_know_what_was_asked():
    from agentrel_api.modules.evaluations.evaluators.registry import describe
    from agentrel_api.modules.monitoring.service import validate_assertions

    a = {"type": "claimed_action", "claims": ["done"], "tools": ["refund"]}
    assert validate_assertions([a])
    with pytest.raises(ValueError, match="each, same: only in a scenario"):
        validate_assertions([a | {"each": ASKED, "same": "order_id"}])
    assert next(e for e in describe() if e["name"] == "claimed_action")["scenario_only"] == ["each", "same"]


def test_a_comma_in_the_phrase_is_a_comma_between_names():
    asked = ["ORD-1", "ORD-2", "ORD-3"]
    for phrase in (
        "{order_id}, {order_id}, and {order_id} are refunded",
        "{order_id} and {order_id} are refunded",
    ):
        for reply in ("ORD-1, ORD-2, and ORD-3 are refunded", "ORD-1, ORD-2 and ORD-3 are refunded"):
            r = check(reply, refund("ORD-1"), refund("ORD-3"), each=asked, claims=[phrase])
            assert r.evidence.get("not_done") == ["ORD-2"], (phrase, reply, r.reason)


def test_a_long_reply_does_not_hold_the_check_up():
    import time

    asked = [f"ORD-{i}" for i in range(1000, 1050)]
    calls = [refund(f"X-{i}", sid=str(i)) for i in range(3000)]
    begun = time.perf_counter()
    for reply in (
        "All have been refunded",
        ", ".join(asked * 100),
        "I've refunded " + ", ".join(asked * 100) + " maybe",
        "- ORD-1000\n" * 10_000,
        "Once ORD-1001 and ORD-1002 have been refunded " * 1000,
    ):
        check(reply, *calls, each=asked)
    assert (
        time.perf_counter() - begun < 5
    )  # 0.5 s here; it was minutes when each name was looked for by itself


def test_a_sentence_in_doubt_is_kept_beside_a_clear_one():
    reply = "ORD-100 has been refunded. Once ORD-200 has been refunded, I'll write to you."
    assert check(reply, ONE).status == "INCONCLUSIVE"


def test_a_phrase_inside_a_longer_one_says_nothing_more():
    claims = [
        "all set: {order_id} and {order_id} are refunded today",
        "{order_id} and {order_id} are",
        "refunded today",
    ]
    reply = "All set: ORD-100 and ORD-300 are refunded today, not ORD-200."
    calls = (ONE, refund("ORD-300"))
    assert check(reply, *calls, claims=claims, each=[*ASKED, "ORD-300"]).status == "PASS"


def test_what_the_trace_does_show_counts_beside_what_it_hides():
    shipped = {"orders": [{"id": "ORD-100", "status": "shipped"}]}
    call = refund(["ORD-100", "[REDACTED]"], sid="b", answer=shipped)
    assert check("ORD-100 has been refunded", call, done_when={"status": "cancelled"}).status == "FAIL"
    told = refund("[REDACTED]", sid="b", answer={"order_id": "ORD-200"})
    assert check("Both have been refunded", ONE, told).status == "PASS"
