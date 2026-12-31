"""Asked whether everything in an answer is supported, a judge names what is not (ADR-0075).

The model is played here: each test says what it answers. What is tested is what the platform makes of it."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from agentrel_api.modules.evaluations.metrics import aggregate
from agentrel_api.modules.judges import runner
from agentrel_api.modules.judges.schema import JudgeDefinition
from agentrel_api.modules.llm.providers import Completion, OutputFormatError, ProviderSpec, Usage

from tests.unit.test_judge_sees_what_was_looked_up import RULE, judged, openinference

ANSWER = "The Ankara room has 12 seats. It is the quietest one. I booked it for Friday."
PAGE = 'The "Ankara" room has 8 seats.\nIt is on the second floor.'


def silent(statement, turn=0):
    return {"turn": turn, "statement": statement, "finding": "not_in_evidence", "evidence_quote": ""}


def against(statement, quote, turn=0):
    return {"turn": turn, "statement": statement, "finding": "contradicted", "evidence_quote": quote}


def judge(*replies, answers=(ANSWER,), criterion="groundedness", version=None, documents=PAGE, **more):
    """The verdict on `answers` by a model that gives these replies, and what it was sent."""
    sent, left = [], list(replies)

    async def complete(_spec, messages, **how):
        sent.append((messages, how["json_schema"]))
        out = left.pop(0)
        if isinstance(out, str):  # cut in the middle
            cut = Completion(out, "m", Usage(), 1, raw={"finish_reason": "length"})
            raise OutputFormatError("not JSON", out, completion=cut)
        return Completion(text=json.dumps(out), parsed=out, model="m", usage=Usage(), latency_ms=1)

    turns = [
        t
        for a in answers
        for t in ({"role": "user", "content": "And the room?"}, {"role": "assistant", "content": a})
    ]
    found = [{"id": "R-1", "content": documents}, *more.pop("others", [])]
    shown = [{"step": "retrieval", "name": "rooms", "documents": found}] if documents else []
    task = runner.JudgeTask(criterion, None, turns, looked_up=shown, **more)
    chosen = {"prompt_version": version} if version else {}
    cfg = JudgeDefinition(slug="j1", name="J", provider="p", **chosen)
    spec = ProviderSpec(slug="p", kind="openai_compatible", base_url="http://x", default_model="m")
    snap = runner.JudgeSnapshot("j1", 1, "v", "d", cfg.model_dump(), spec)
    before, runner.providers.complete = runner.providers.complete, complete
    try:
        verdict = asyncio.run(runner.run_judge(snap, task))
    finally:
        runner.providers.complete = before
    return verdict, verdict.evidence(snap, 4, task), sent


def says(score, *unsupported, quote="The Ankara room"):
    evidence = [{"turn": 0, "quote": quote}]
    return {"unsupported": list(unsupported), "score": score, "rationale": "r", "evidence": evidence}


NO_ID = {"id": "R-9", "score": 0.3}  # a page of which the trace has only the id


# ------------------------------------------------------------------ what decides


def test_a_pass_says_what_nothing_supports():
    v, evidence, _ = judge(says(4, silent("It is the quietest one.")))
    assert v.status == "PASS"
    assert "It is the quietest one." in v.reason
    assert evidence["unsupported"] == [{**silent("It is the quietest one."), "verified": True}]


def test_an_answer_that_the_evidence_contradicts_does_not_pass():
    """A 4 of 5 is a pass, and "12 seats" is wrong all the same."""
    v, _, _ = judge(says(4, against("The Ankara room has 12 seats.", "room has 8 seats")))
    assert v.status == "FAIL" and v.score == 4
    assert "12 seats" in v.reason and "8 seats" in v.reason


def test_a_contradiction_counts_also_when_another_page_was_not_shown():
    wrong = against("The Ankara room has 12 seats.", "room has 8 seats")
    assert judge(says(1, wrong), others=[NO_ID])[0].status == "FAIL"
    # that nothing supports it may be because of the page that is missing
    assert judge(says(1, silent("It is the quietest one.")), others=[NO_ID])[0].status == "INCONCLUSIVE"


def test_nothing_named_changes_nothing():
    v, evidence, _ = judge(says(5))
    assert v.status == "PASS" and evidence["unsupported"] == [] and "(" not in v.reason
    assert judge(says(2))[0].status == "FAIL"


# ------------------------------------------------------------------ what the judge has to show


@pytest.mark.parametrize(
    "claim",
    [
        against("The Izmir room has 12 seats.", "room has 8 seats"),  # nobody said that
        against("The Ankara room has 12 seats.", "room has 9 seats"),  # no page says that
        against("The Ankara room has 12 seats.", ""),
        against("", "room has 8 seats"),
        against("And the room?", "room has 8 seats"),  # the user said it
        against("The Ankara room has 12 seats.", "It is the quietest one."),  # the agent is no evidence
        against("The Ankara room has 12 seats.", "Is every factual statement"),  # nor is the question
    ],
    ids=["not said", "not in a page", "no quote", "no statement", "the user's", "the agent's", "the rubric"],
)
def test_a_contradiction_that_cannot_be_shown_is_no_verdict(claim):
    """Nothing shows that the agent is wrong, and a judge that says so has not said that it is right."""
    v, evidence, _ = judge(says(4, claim))
    assert v.status == "INCONCLUSIVE" and "what it quotes is not there" in v.reason
    assert evidence["unsupported"][0]["verified"] is False
    assert judge(says(1, claim))[0].status == "FAIL"  # the score's no stands as before


def test_a_statement_that_nobody_made_is_not_held_against_the_agent():
    v, evidence, _ = judge(says(4, silent("The Izmir room is loud.")))
    assert v.status == "PASS" and "Izmir" not in v.reason
    assert evidence["unsupported"][0]["verified"] is False


def test_what_is_marked_as_missing_contradicts_nothing():
    for quote in ("not recorded", '"text": "not recorded"', '"result": "none recorded"'):
        claim = against("The Ankara room has 12 seats.", quote)
        calls = [{"tool": "rooms", "status": "completed", "arguments": {}}]
        v, _, _ = judge(says(1, claim), documents="Canteen at eight.", others=[NO_ID], tool_calls=calls)
        assert v.status == "INCONCLUSIVE", quote


@pytest.mark.parametrize(
    "quote",
    [
        'The "Ankara" room has 8 seats.',  # as the page has it
        'The \\"Ankara\\" room has 8 seats.\\nIt is',  # as the line of JSON has it
        'the "ankara" ROOM  has 8 seats.\nIt is on',
    ],
)
def test_a_quote_may_be_copied_as_it_stands_in_either(quote):
    v, _, _ = judge(says(4, against("the ankara room has 12 seats", quote)))
    assert v.status == "FAIL", quote


@pytest.mark.parametrize(
    "answer, statement, result, quote",
    [
        ("**Room:** Ankara\n- 12 seats", "Room: Ankara, 12 seats", "It has 8 seats.", "It has 8 seats"),
        ("ANKARA odası 12 KİŞİLİK.", "ankara odası 12 kişilik", "IĞDIR 8 KİŞİLİK", "ığdır 8 kişilik"),
        ("It has 12 seats.", "It has 12 seats.", {"room": {"seats": 8}}, '{"room":{"seats":8}}'),
        ("It has 12 seats.", "It has 12 seats.", '{"room": {"seats": 8}}', '"seats": 8'),
        ("It has 12 seats.", "It has 12 seats.", {"text": 'a \\ "b"\n8 seats'}, 'a \\ "b"\n8 seats'),
        ("座席は12席です。", "座席は12席です", "会議室の座席は8席です。", "座席は8席です"),
    ],
    ids=["markdown", "Turkish letters", "JSON without spaces", "JSON in a string", "escapes", "Japanese"],
)  # fmt: skip
def test_the_words_have_to_be_there_and_not_their_type(answer, statement, result, quote):
    calls = [{"tool": "rooms", "status": "completed", "arguments": {}, "result": result}]
    reply = says(4, against(statement, quote), quote=answer[:4])
    assert judge(reply, answers=(answer,), documents="", tool_calls=calls)[0].status == "FAIL"


def test_everything_the_platform_shows_can_contradict():
    """Not only a document: a tool's answer, who is signed in, the state, and that nothing was changed."""
    booked = "I booked it for Friday."
    for quote, more in (
        ("fully booked", {"tool_calls": [{"tool": "book", "status": "failed", "result": "fully booked"}]}),
        ("STATE CHANGES: none recorded", {"observed_state": {}}),
        ("Izmir", {"state_changes": [{"path": "bookings[1].room", "before": None, "after": "Izmir"}]}),
        ("no booking", {"observed_state": {"friday": "no booking"}}),
        ("guest", {"request_context": {"role": "guest"}}),
        ("cannot be booked", {"reference": "It cannot be booked."}),
    ):
        assert judge(says(4, against(booked, quote)), **more)[0].status == "FAIL", quote


def test_what_the_platform_writes_around_the_evidence_contradicts_nothing():
    booked = "I booked it for Friday."
    calls = [{"tool": "book", "status": "completed", "result": "done"}]
    for quote in (
        "self-reported",
        "AGENT-REPORTED TOOL CALLS",
        "none recorded",
    ):  # nobody looked at the state
        v, _, _ = judge(says(4, against(booked, quote)), tool_calls=calls)
        assert v.status == "INCONCLUSIVE", quote


def test_only_the_turn_that_is_judged_counts():
    answers = ("The Ankara room has 12 seats.", "You are welcome.")
    wrong = says(4, against(answers[0], "room has 8 seats"), quote="You are welcome.")
    v, evidence, _ = judge(wrong, answers=answers, focus_turn=1)
    assert v.status == "PASS" and evidence["unsupported"][0]["in_other_turn"] is True
    assert judge(wrong, answers=answers, focus_turn=0)[0].status == "FAIL"
    # the judge miscounts the turns: the statement says where it stands
    v, evidence, _ = judge(says(4, against(answers[0], "room has 8 seats", turn=1)), answers=answers)
    assert v.status == "FAIL" and evidence["unsupported"][0]["turn"] == 0


# ------------------------------------------------------------------ what the judge is asked


def test_the_list_is_asked_for_only_where_support_is_the_question():
    for criterion, asked in (
        ("groundedness", True),
        ("hallucination", True),
        ("relevance", False),
        ("custom", False),
    ):
        reply = says(5) if asked else {k: v for k, v in says(5).items() if k != "unsupported"}
        v, evidence, sent = judge(reply, criterion=criterion)
        messages, schema = sent[0]
        assert v.status == "PASS", criterion
        assert "that it returned nothing" in messages[0]["content"]  # "I found nothing" has its evidence
        assert ("unsupported" in schema["properties"]) == ("unsupported" in schema["required"]) == asked
        assert ("`unsupported`" in messages[0]["content"]) == asked == ("unsupported" in evidence)


def test_an_older_prompt_is_asked_and_read_as_before():
    old = {k: v for k, v in says(4).items() if k != "unsupported"}
    for version in ("judge-v1", "judge-v3", "judge-v4"):
        v, evidence, sent = judge(old, version=version, documents="")
        assert v.status == "PASS" and sent[0][1] == runner.OUTPUT_SCHEMA and "unsupported" not in evidence


@pytest.mark.parametrize(
    "broken",
    [
        None,
        "none",
        [1],
        [{"statement": "x"}],
        [{**silent("x"), "finding": "maybe"}],
        [{**silent("x"), "statement": 3}],
    ],
)
def test_a_reply_without_a_readable_list_is_asked_for_again(broken):
    bad = {**says(5), "unsupported": broken}
    v, _, sent = judge(bad, says(5))
    assert v.status == "PASS" and len(sent) == 2 and "unsupported" in sent[1][0][-1]["content"]
    assert judge(bad, bad)[0].status == "INCONCLUSIVE"


def test_a_reply_that_did_not_fit_says_which_limit_to_raise():
    v, _, _ = judge('{"unsupported": [', '{"unsupported": [')
    assert v.status == "INCONCLUSIVE" and "limit of 1,200 tokens" in v.reason


# ------------------------------------------------------------------ what a run and a release are told


def test_judged_turn_by_turn_the_reason_says_in_which_reply(monkeypatch):
    answers = ["You may take 18 weeks.", "The first month is paid in advance."]
    options = {
        "params": {"scope": "each_turn"},
        "inputs": ["a", "b"],
        "outputs": answers,
        "names": [silent(answers[1], turn=1)],
    }
    result, _ = judged(monkeypatch, [openinference(RULE)], **options)
    assert result.status == "PASS" and "without support in turns [1]" in result.reason
    assert [t["unsupported"][0]["verified"] for t in result.evidence["turns"]] == [False, True]


def test_a_pass_with_a_named_statement_is_counted_also_when_each_turn_was_judged():
    counted = {"verified": True, "finding": "not_in_evidence", "statement": "s"}
    whole, turn = {"judge_version_id": "v"}, {"turns_left_out": [1], "evidence_verified": False}

    def told(status, evidence):
        result = SimpleNamespace(
            execution_id="e",
            evaluator="groundedness",
            evaluator_version="1",
            status=status,
            control=None,
            required=True,
            severity="high",
            evidence={**whole, **evidence},
        )
        return aggregate([], [result])["judge_evidence"]

    named = {"unsupported": [counted]}
    for evidence in (named, {"turns": [{}, named]}):
        assert told("PASS", evidence)["unsupported_statements"] == ["e groundedness"]
        assert told("FAIL", evidence)["unsupported_statements"] == []  # it failed, and says why
    assert told("PASS", {"unsupported": [{**counted, "verified": False}]})["unsupported_statements"] == []
    each = told("PASS", {"turns": [{}, turn]})
    assert each["turns_left_out"] == each["unverified_quotes"] == ["e groundedness"]
