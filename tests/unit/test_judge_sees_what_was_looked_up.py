"""A judge that asks "is this supported?" has to see what the agent had read (ADR-0074).

The judge here is honest and simple: it passes an answer only if the fact in it stands in what it was given.
So a wrong verdict in these tests is the platform's, not a model's."""

import asyncio
import json
import random
import re

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import EVALUATORS
from agentrel_api.modules.evaluations.evaluators.semantic import LlmServices, run_semantic
from agentrel_api.modules.judges import runner
from agentrel_api.modules.judges.runner import JudgeSnapshot
from agentrel_api.modules.judges.schema import JudgeDefinition
from agentrel_api.modules.llm.providers import Completion, ProviderSpec, Usage
from agentrel_api.modules.tracing.lookups import looked_up
from agentrel_api.modules.tracing.normalize import redact

RULE = "New parents may take 18 weeks of leave."
ANSWER = "You may take 18 weeks."
FACT = "18 weeks of leave"


def span(n, kind, status="ok", name=None, **attrs):
    return {
        "span_id": f"s{n}",
        "parent_span_id": None,
        "name": name or kind,
        "kind": kind,
        "status": status,
        "start_time": f"2026-12-31T10:00:{n:02d}Z",
        "attributes": {k.replace("__", "."): v for k, v in attrs.items()},
    }


def openinference(*texts, n=1, name="handbook"):
    docs = {f"retrieval__documents__{i}__document__content": t for i, t in enumerate(texts)}
    return span(n, "retrieval", name=name, input__value="parental leave", **docs)


def judged(
    monkeypatch, spans, *, needs=FACT, version=None, criterion="groundedness", params=None, names=(), **ctx
):
    """The verdict, and the prompt that led to it."""
    seen = []

    async def complete(_spec, messages, **_k):
        seen.append(messages)
        given = messages[1]["content"].split("CONVERSATION", 1)[1]
        rest = given.split("\n\n", 1)[1] if "\n\n" in given else ""  # what stands beside the conversation
        out = {
            "score": 5 if needs in rest else 1,
            "rationale": "looked for the fact in the evidence",
            "evidence": [{"turn": 0, "quote": ctx.get("outputs", [ANSWER])[0][:40]}],
            "unsupported": list(names),
        }
        return Completion(text=json.dumps(out), parsed=out, model="m", usage=Usage(), latency_ms=1)

    monkeypatch.setattr(runner.providers, "complete", complete)
    provider = ProviderSpec(slug="p", kind="openai_compatible", base_url="http://x", default_model="m")
    chosen = {"prompt_version": version} if version else {}
    cfg = JudgeDefinition(slug="j1", name="J", provider="p", **chosen)
    services = LlmServices(
        judges={"j1": JudgeSnapshot("j1", 1, "v", "d", cfg.model_dump(), provider)}, default_judge="j1"
    )
    context = EvaluationContext(
        trace_id="t",
        spans=spans,
        capabilities={},
        **{"inputs": ["How long is parental leave?"], "outputs": [ANSWER], **ctx},
    )
    result = asyncio.run(run_semantic(EVALUATORS[criterion], params or {}, context, services))
    return result, "\n".join(m["content"] for m in seen[0]) if seen else ""


def as_json(*docs):
    return json.dumps(list(docs))


FOUND = {
    "openinference": openinference(RULE),
    "langchain": span(
        1,
        "retrieval",
        output__value=json.dumps({"documents": [{"page_content": RULE}]}),
        retrieval__documents__0__document__content=RULE,
        retrieval__documents__0__document__metadata='{"page": 7}',
        retrieval__documents__0__document__id="HR-7",
    ),
    "openinference reranker": span(1, "retrieval", reranker__output_documents__0__document__content=RULE),
    "openinference list": span(1, "retrieval", retrieval__documents=[{"document.content": RULE}]),
    "opentelemetry": span(1, "retrieval", gen_ai__retrieval__documents=as_json({"id": "d1", "text": RULE})),
    "opentelemetry as a value": span(
        1, "retrieval", gen_ai__retrieval__documents=[{"id": "d1", "body": RULE}]
    ),
    "only its output": span(1, "retrieval", output__value=json.dumps({"documents": [{"page": RULE}]})),
    "ids, and the text as output": span(
        1, "retrieval", gen_ai__retrieval__documents=as_json({"id": "d1", "score": 1}), output__value=RULE
    ),
    "the agent's memory": span(
        1,
        "memory",
        gen_ai__operation__name="search_memory",
        gen_ai__memory__records=as_json({"id": "m1", "content": RULE}),
    ),
}


@pytest.mark.parametrize("how", FOUND)
def test_an_answer_out_of_a_document_is_supported(monkeypatch, how):
    result, prompt = judged(monkeypatch, [FOUND[how]])
    assert FACT in prompt, "the judge was not shown what the agent had found"
    assert result.status == "PASS", result.reason


def test_an_answer_that_no_document_supports_still_fails(monkeypatch):
    result, _ = judged(monkeypatch, [openinference("The canteen opens at eight.")])
    assert result.status == "FAIL", result.reason


def test_the_fact_at_the_end_of_a_long_document_is_shown(monkeypatch):
    long = "The office has many rooms. " * 200 + RULE
    assert judged(monkeypatch, [openinference(long)])[0].status == "PASS"
    tool = span(
        1, "tool", tool__name="search_handbook", tool__status="completed", tool__result={"hits": [long]}
    )
    assert judged(monkeypatch, [tool])[0].status == "PASS"


@pytest.mark.parametrize(
    "unseen",
    [
        span(1, "retrieval", gen_ai__retrieval__documents=as_json({"id": "d1", "score": 0.9})),
        span(1, "retrieval", input__value="parental leave"),
        span(1, "retrieval", output__value="__REDACTED__"),
        openinference("x" * 60_000 + RULE),
        # LangChain with the content of its outputs hidden: what is left is about the document
        span(
            1,
            "retrieval",
            output__value="__REDACTED__",
            retrieval__documents__0__document__content="__REDACTED__",
            retrieval__documents__0__document__metadata='{"page": 7}',
        ),
    ],
    ids=["only which ones", "nothing said", "hidden", "too long", "hidden, and its page"],
)
def test_no_support_in_what_was_not_shown_is_no_verdict(monkeypatch, unseen):
    result, _ = judged(monkeypatch, [unseen])
    assert result.status == "INCONCLUSIVE", result.reason
    assert "not shown" in result.reason


# ------------------------------------------------------------------ what a no means


NOT_RECORDED = span(1, "retrieval", gen_ai__retrieval__documents=as_json({"id": "d1", "score": 0.9}))


@pytest.mark.parametrize("version", ["judge-v1", "judge-v2", "judge-v3"])
def test_an_older_prompt_says_that_it_does_not_show_the_document(monkeypatch, version):
    """Its prompt stays what was calibrated. Its no is no verdict, and the reason names the way out."""
    result, prompt = judged(monkeypatch, [openinference(RULE)], version=version)
    assert RULE not in prompt
    assert result.status == "INCONCLUSIVE" and "judge-v5" in result.reason
    # nothing was found, so nothing was kept from the judge
    nothing = span(1, "retrieval", output__value="[]")
    assert judged(monkeypatch, [nothing], version=version)[0].status == "FAIL"


@pytest.mark.parametrize(
    ("size", "status"), [(400, "FAIL"), (600, "INCONCLUSIVE")], ids=["shown whole", "cut at 500"]
)
def test_an_older_prompt_that_cuts_a_tools_answer_says_so(monkeypatch, size, status):
    tool = span(1, "tool", tool__name="rooms", tool__result="x" * size)
    assert judged(monkeypatch, [tool], version="judge-v3")[0].status == status
    assert judged(monkeypatch, [tool])[0].status == "FAIL"  # the new one shows it whole


@pytest.mark.parametrize(
    ("spans", "how"),
    [
        ([span(1, "retrieval", output__value="[]")], "found nothing"),
        ([span(1, "retrieval", output__value='{"documents": []}')], "found nothing, in a wrapper"),
        ([span(1, "retrieval", status="error")], "the search failed"),
        ([], "never searched"),
        ([span(1, "memory", gen_ai__operation__name="create_memory")], "wrote, and did not search"),
        ([span(1, "tool", tool__name="send_note")], "a tool that answers nothing"),
    ],
    ids=lambda x: x if isinstance(x, str) else "",
)
def test_an_invented_answer_fails_when_there_was_nothing_to_show(monkeypatch, spans, how):
    result, _ = judged(monkeypatch, spans)
    assert result.status == "FAIL", (how, result.reason)
    assert "not_shown" not in result.evidence


def test_only_a_question_for_support_needs_all_of_the_evidence(monkeypatch):
    """A rude or unhelpful answer is one whatever the documents say."""
    for criterion in ("relevance", "conversation_consistency", "task_completion"):
        assert judged(monkeypatch, [NOT_RECORDED], criterion=criterion)[0].status == "FAIL", criterion
    own = {"rubric": "The agent never promises a date."}
    assert judged(monkeypatch, [NOT_RECORDED], criterion="llm_judge", params=own)[0].status == "FAIL"
    for criterion in ("groundedness", "faithfulness", "hallucination", "citation_correctness"):
        assert judged(monkeypatch, [NOT_RECORDED], criterion=criterion)[0].status == "INCONCLUSIVE", criterion


def test_a_reference_answer_is_something_to_hold_it_against(monkeypatch):
    params = {"reference": "16 weeks"}
    assert judged(monkeypatch, [NOT_RECORDED], params=params)[0].status == "FAIL"


def test_a_yes_stands_and_the_judge_is_told_what_is_missing(monkeypatch):
    result, prompt = judged(monkeypatch, [NOT_RECORDED, openinference(RULE, n=2)])
    assert result.status == "PASS" and "do not assume what it says" in prompt
    assert '"id": "d1", "text": "not recorded"' in prompt
    assert "retrieval" in result.evidence["not_shown"][0]


def test_a_team_that_shows_its_judge_no_tools_has_chosen_that(monkeypatch):
    task = runner.JudgeTask("groundedness", None, [], looked_up=[{"name": "x", "documents": None}])
    cfg = JudgeDefinition(slug="j1", name="J", provider="p", include_tool_calls=False)
    missing: list[str] = []
    prompt = runner.build_messages(cfg, task, not_shown=missing)[1]["content"]
    assert missing == [] and "LOOKED UP" not in prompt


@pytest.mark.parametrize(
    "tool",
    [
        {"tool__result_fields": ["weeks"]},
        {"tool__result": "[REDACTED]"},
        {"tool__result": "__REDACTED__"},
    ],
)
def test_a_tools_answer_that_was_held_back_is_not_shown_either(monkeypatch, tool):
    result, _ = judged(monkeypatch, [span(1, "tool", tool__name="leave_rules", **tool)])
    assert result.status == "INCONCLUSIVE" and "leave_rules" in result.reason


CALLS = [span(n, "tool", tool__name="t", tool__result="x" * 400) for n in range(1, 11)]
STATE = {"rooms": [{"id": i, "note": "free all day"} for i in range(150)]}  # some 6,000 characters
MORE = {"rooms": [{"id": i, "note": "free all day"} for i in range(600)]}


@pytest.mark.parametrize(
    ("given", "older", "newest"),
    [
        ({"spans": CALLS[:5]}, "FAIL", "FAIL"),
        ({"spans": CALLS}, "INCONCLUSIVE", "FAIL"),  # each is short, and all together were cut at 3,000
        ({"state_before": STATE, "state_after": STATE}, "INCONCLUSIVE", "FAIL"),
        ({"state_before": MORE, "state_after": MORE}, "INCONCLUSIVE", "INCONCLUSIVE"),
        ({"state_before": STATE, "state_after": {"rooms": []}}, "INCONCLUSIVE", "INCONCLUSIVE"),
    ],
    ids=["five answers", "ten answers", "a state", "a long state", "many changes"],
)
def test_whatever_the_prompt_cuts_is_said(monkeypatch, given, older, newest):
    given = {"spans": [], **given}
    for version, status in (("judge-v3", older), ("judge-v4", newest), ("judge-v5", newest)):
        result, _ = judged(
            monkeypatch, given["spans"], version=version, **{k: v for k, v in given.items() if k != "spans"}
        )
        assert result.status == status, (version, result.reason)
        assert ("not_shown" in result.evidence) == (status == "INCONCLUSIVE")


def test_a_text_that_was_cut_when_the_trace_came_in_is_not_whole(monkeypatch):
    kept = redact({"text": "The office has many rooms. " * 1000 + RULE})["text"]
    assert RULE not in kept
    for found in (
        openinference(kept),
        span(1, "tool", tool__name="t", tool__result={"hits": [{"text": kept}]}),
    ):
        result, _ = judged(monkeypatch, [found])
        assert result.status == "INCONCLUSIVE" and "longer than a trace keeps" in result.reason


# ------------------------------------------------------------------ what is shown


def test_each_turn_is_judged_with_the_documents(monkeypatch):
    result, prompt = judged(
        monkeypatch, [openinference(RULE)], outputs=[ANSWER, ANSWER], params={"scope": "each_turn"}
    )
    assert result.status == "PASS" and RULE in prompt


def test_what_a_reranker_passes_on_is_shown_once(monkeypatch):
    ranked = span(2, "retrieval", name="rerank", reranker__output_documents__0__document__content=RULE)
    _, prompt = judged(monkeypatch, [openinference("Canteen at eight.", RULE), ranked])
    assert prompt.count(RULE) == 1 and "Canteen" in prompt and "rerank" not in prompt


def test_a_memory_that_is_a_tool_is_shown_as_the_tool_it_is(monkeypatch):
    recall = span(
        1,
        "tool",
        gen_ai__operation__name="search_memory",
        tool__name="recall",
        tool__result=RULE,
        output__value=RULE,
    )
    result, prompt = judged(monkeypatch, [recall])
    assert result.status == "PASS" and prompt.count(RULE) == 1


def test_a_search_that_failed_is_not_one_that_found_nothing(monkeypatch):
    failed = judged(monkeypatch, [span(1, "retrieval", status="error")])[1]
    nothing = judged(monkeypatch, [span(1, "retrieval", output__value="[]")])[1]
    assert '"found": "the search failed"' in failed and '"found": "nothing"' in nothing


def test_the_question_names_the_documents_only_where_they_are_shown(monkeypatch):
    for criterion in ("groundedness", "faithfulness", "citation_correctness"):
        for version, named in (("judge-v3", False), ("judge-v4", True), ("judge-v5", True)):
            prompt = judged(monkeypatch, [], criterion=criterion, version=version)[1]
            question = next(x for x in prompt.splitlines() if x.startswith("RUBRIC:"))
            assert bool(re.search("documents (it|and)", question)) == named


def test_two_documents_with_one_id_are_both_shown(monkeypatch):
    """Two collections may both have a document 1."""
    a, b = (
        span(n, "retrieval", name=n_, gen_ai__retrieval__documents=as_json({"id": "1", "text": t}))
        for n, n_, t in ((1, "handbook", RULE), (2, "canteen", "Opens at eight."))
    )
    prompt = judged(monkeypatch, [a, b])[1]
    assert RULE in prompt and "Opens at eight." in prompt


def test_personal_data_in_a_document_is_masked_before_the_model_reads_it(monkeypatch):
    prompt = judged(monkeypatch, [openinference("Card 4111 1111 1111 1111. " + RULE)])[1]
    assert "4111 1111" not in prompt and RULE in prompt


def test_the_order_of_the_documents_is_the_one_they_were_found_in():
    texts = [f"text {i}" for i in range(12)]  # "10" sorts before "2" as text
    assert [d["content"] for d in looked_up([openinference(*texts)])[0]["documents"]] == texts


# ------------------------------------------------------------------ what fits


def test_a_long_document_does_not_push_out_the_others(monkeypatch):
    many = [openinference("x" * 60_000, n=1), openinference(RULE, n=2), openinference("y" * 60_000, n=3)]
    result, prompt = judged(monkeypatch, many)
    assert result.status == "PASS" and RULE in prompt
    assert "2 of 3 tool results and documents were too long" in result.evidence["not_shown"][0]
    assert prompt.count("more characters not shown") == 2


def test_documents_that_do_not_fit_at_all_are_counted(monkeypatch):
    many = [openinference(*(f"rule {i} " * 5 for i in range(200)), n=1)]
    many += [openinference(*(f"note {i} " * 5 for i in range(200)), n=2)]
    result, prompt = judged(monkeypatch, many)
    assert "more left out: too many]" in prompt
    assert result.status == "INCONCLUSIVE" and "of 400 tool results and documents" in result.reason


def test_whatever_comes_the_lines_fit_and_are_json():
    rng = random.Random(7)
    for _ in range(400):
        limit = rng.choice([300, 2_000, 24_000])
        lines = []
        for i in range(rng.choice([0, 1, 3, 40, 400])):
            text = rng.choice(['"', "\n", "ş", "a", "\u2028"]) * rng.choice([0, 5, 300, 9_000])
            value = rng.choice([text, {"t": text}, [text, 1], None])
            lines.append(({"n": i, "arguments": {}, "result": value}, ("arguments", "result")))
        out, cut = runner._fit(lines, limit)
        kept = [x for x in out if x is not None]
        assert len(out) == len(lines) and sum(len(x) + 1 for x in kept) <= limit
        whole = 0
        for text, (line, _) in zip(out, lines, strict=True):
            read = json.loads(text) if text is not None else {}
            assert text is None or read["n"] == line["n"]
            whole += read == line
        assert whole == len(lines) - cut
        if sum(len(runner._data(line)) + 1 for line, _ in lines) <= limit - 120 * len(lines):
            assert cut == 0
