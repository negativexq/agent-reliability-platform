"""What a judge is given of a long conversation, and when its yes does not count."""

import asyncio
import json

import pytest
from agentrel_api.modules.judges import runner
from agentrel_api.modules.judges.runner import (
    MAX_CONVERSATION_CHARS,
    DoesNotFit,
    JudgeSnapshot,
    JudgeTask,
    conversation_block,
    run_judge,
)
from agentrel_api.modules.llm.providers import Completion, ProviderSpec, Usage


def _turns(n, size=100, last="the last answer"):
    out = []
    for i in range(n):
        out += [
            {"role": "user", "content": f"question {i} " + "q" * size},
            {"role": "assistant", "content": last if i == n - 1 else f"answer {i} " + "a" * size},
        ]
    return out


def test_a_short_conversation_is_given_whole():
    text, left_out = conversation_block(_turns(3))
    assert left_out == [] and "left out" not in text and text.count("[turn ") == 6


@pytest.mark.parametrize("focus", [None, 0, 1, 20, 38, 39])
def test_what_is_judged_is_always_there(focus):
    turns = _turns(40, size=900)
    text, left_out = conversation_block(turns, focus)
    assert len(text) <= MAX_CONVERSATION_CHARS + 200  # and a line where turns are missing
    judged = 39 if focus is None else focus
    assert f"question {judged} " in text and f"[turn {judged}] AGENT" in text
    assert "question 0 " in text and left_out and judged not in left_out
    if judged > 1:
        assert f"question {judged - 1} " in text  # what led to it
    assert all(f"question {n} " not in text for n in left_out)
    assert text.count("left out here") in (1, 2)


def test_a_turn_longer_than_the_prompt_is_not_cut():
    with pytest.raises(DoesNotFit):
        conversation_block(_turns(2, last="x" * (MAX_CONVERSATION_CHARS + 1)))


def _judge(monkeypatch, task, score=5, quote="the last answer"):
    calls = []

    async def complete(spec, messages, **kw):
        calls.append(messages[1]["content"])
        reply = {"score": score, "rationale": "r", "evidence": [{"turn": 0, "quote": quote}] if quote else []}
        return Completion(text=json.dumps(reply), model="m", usage=Usage(1, 1), latency_ms=1, parsed=reply)

    monkeypatch.setattr(runner.providers, "complete", complete)
    snap = JudgeSnapshot(
        "qa", 1, "v", "d", {"slug": "qa", "name": "qa", "provider": "p"},
        ProviderSpec(slug="p", kind="openai_compatible", base_url="http://x", default_model="m"),
    )  # fmt: skip
    v = asyncio.run(run_judge(snap, task))
    return v, v.evidence(snap, 4, task), calls


def _task(turns, focus=None, **kw):
    return JudgeTask(criterion="task_completion", rubric=None, turns=turns, focus_turn=focus, **kw)


def test_a_pass_needs_the_whole_conversation_and_a_fail_does_not(monkeypatch):
    long = _turns(40, size=900)
    v, evidence, calls = _judge(monkeypatch, _task(long))
    assert v.status == "INCONCLUSIVE" and "did not read" in v.reason
    assert evidence["turns_left_out"] and "the last answer" in calls[0]
    assert _judge(monkeypatch, _task(long), score=1)[0].status == "FAIL"
    # one turn was asked about, and it was there: the rest was context
    v, evidence, _ = _judge(monkeypatch, _task(long, 39))
    assert v.status == "PASS" and evidence["turns_left_out"]
    v, evidence, _ = _judge(monkeypatch, _task(_turns(12, size=300)))  # once cut before its end
    assert v.status == "PASS" and "turns_left_out" not in evidence


def test_what_does_not_fit_is_not_sent(monkeypatch):
    v, _, calls = _judge(monkeypatch, _task(_turns(1, last="x" * 30_000)))
    assert v.status == "INCONCLUSIVE" and not calls


def test_a_pass_that_quotes_only_what_was_never_there_does_not_count(monkeypatch):
    turns = _turns(1)
    assert _judge(monkeypatch, _task(turns), quote="never said")[0].status == "INCONCLUSIVE"
    assert _judge(monkeypatch, _task(turns), quote="never said", score=1)[0].status == "FAIL"
    assert _judge(monkeypatch, _task(turns), quote=None)[0].status == "PASS"  # it need not quote
    seen = [{"path": "orders[ORD-1].status", "before": "paid", "after": "refunded"}]
    assert (
        _judge(monkeypatch, _task(turns, state_changes=seen), quote="orders[ORD-1].status")[0].status
        == "PASS"
    )
