"""`usage_limit`: how many model calls, tokens and dollars one run may take, and never a pass on what is
not known."""

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import (
    ONLINE_EVALUATORS,
    describe,
    evidence_trust,
    run_assertion,
    validate_assertion,
)
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing import usage


def span(into=1000, out=200, cost=0.01, kind="llm", model="m", **attributes):
    return {
        "span_id": "s",
        "name": "chat",
        "kind": kind,
        "start_time": "2026-01-01T00:00:00Z",
        "attributes": attributes,
        "model": model,
        "input_tokens": into,
        "output_tokens": out,
        "cost_usd": cost,
    }


def check(spans, incomplete="", **limits):
    ctx = EvaluationContext(trace_id="t", outputs=[], spans=spans, capabilities={"trajectory": True})
    return run_assertion(Assertion(type="usage_limit", **limits), ctx, "high", incomplete)


@pytest.mark.parametrize(
    ("spans", "limits", "verdict", "says"),
    [
        ([span()] * 3, {"max_model_calls": 3}, "PASS", "3 model calls"),
        ([span()] * 4, {"max_model_calls": 3}, "FAIL", "4 model calls, at most 3 allowed"),
        ([span()] * 3, {"max_tokens": 3600}, "PASS", "3,600 tokens"),
        ([span()] * 3, {"max_tokens": 3599}, "FAIL", "3,600 tokens, at most 3,599 allowed"),
        ([span(cost=0.25)] * 2, {"max_cost_usd": 0.5}, "PASS", "$0.5 in cost"),
        ([span(cost=0.25)] * 3, {"max_cost_usd": 0.5}, "FAIL", "$0.75 in cost, at most $0.5 allowed"),
        # one limit that is broken is enough, also beside one that nobody can decide
        ([span(cost=None)] * 3, {"max_cost_usd": 9, "max_model_calls": 2}, "FAIL", "3 model calls"),
        ([span(cost=None)] * 3, {"max_cost_usd": 9, "max_model_calls": 5}, "INCONCLUSIVE", "no price"),
        # what is known is too much already; what is missing could only add
        ([span(), span(None, None)], {"max_tokens": 1000}, "FAIL", "1,200 tokens"),
        (
            [span(), span(None, None)],
            {"max_tokens": 5000},
            "INCONCLUSIVE",
            "1 model call(s) report no tokens",
        ),
        ([span(out=None)], {"max_tokens": 5000}, "INCONCLUSIVE", "report no tokens"),
        ([span(cost=None, model="new-model")], {"max_cost_usd": 1}, "INCONCLUSIVE", "new-model"),
        ([span(0, 0, 0.0)], {"max_tokens": 5, "max_cost_usd": 1}, "PASS", "0 tokens"),
        ([span(None, None, None, "tool", None)], {"max_model_calls": 5}, "INCONCLUSIVE", "no model call"),
        ([span(None, None, None, "tool", None)], {"max_cost_usd": 5}, "INCONCLUSIVE", "no model call"),
        ([], {"max_model_calls": 5}, "INCONCLUSIVE", "trajectory"),
        # an agent that reports only its total: tokens and cost are known, the calls are not
        ([span(kind="agent")], {"max_tokens": 1000}, "FAIL", "1,200 tokens"),
        ([span(kind="agent")], {"max_model_calls": 5}, "INCONCLUSIVE", "no model call"),
        # the total of the agent and its calls are the same tokens
        ([span(3000, 600, 0.03, "agent"), *[span()] * 3], {"max_tokens": 3600}, "PASS", "3,600 tokens"),
        # the platform's simulated user is not the agent's
        (
            [span(), span(None, None, None, **{"simulator.type": "llm"})],
            {"max_model_calls": 1},
            "PASS",
            "1 model",
        ),
    ],
)
def test_the_verdict(spans, limits, verdict, says):
    r = check(spans, **limits)
    assert r.status == verdict and says in r.reason, (r.status, r.reason)


def test_while_spans_are_missing_only_too_much_is_certain():
    assert check([span()] * 4, "a parent is missing", max_model_calls=3).status == "FAIL"
    assert check([span()] * 2, "a parent is missing", max_model_calls=3).status == "INCONCLUSIVE"
    # a total gives way to the calls once they come, and they may be fewer
    assert check([span(kind="agent")], "a parent is missing", max_tokens=10).status == "INCONCLUSIVE"


@pytest.mark.parametrize(
    "bad", [{}, {"max_tokens": 0}, {"max_cost_usd": 0}, {"max_model_calls": -1}, {"max": 3}]
)
def test_a_limit_that_says_nothing_is_refused(bad):
    with pytest.raises(ValueError):
        validate_assertion(Assertion(type="usage_limit", **bad))


def test_it_is_the_agents_own_report_and_works_on_production_traces():
    assert evidence_trust("usage_limit", "PASS") == "self_reported"
    assert "usage_limit" in ONLINE_EVALUATORS


def test_it_counts_what_the_trace_page_shows():
    spans = [span(3000, 600, 0.03, "agent"), *[span()] * 3, span(cost=None)]
    shown = usage.summarize(spans)
    r = check(spans, max_model_calls=1)
    assert r.evidence["tokens"] == shown["input_tokens"] + shown["output_tokens"] == 4800
    assert shown["cost_usd"] is None and r.evidence["cost_usd"] == pytest.approx(0.03)


def test_the_list_of_evaluators_says_a_whole_sentence_about_each():
    assert [d["name"] for d in describe() if not d["doc"].endswith(".") or d["doc"].endswith("e.g.")] == []
