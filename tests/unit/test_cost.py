"""Cost per execution: summarised from traces, compared between runs and gated, never as zero
when it is unknown."""

from types import SimpleNamespace

import pytest
from agentrel_api.modules.evaluations.metrics import cost_summary
from agentrel_api.modules.experiments.compare import _cost_row
from agentrel_api.modules.policies.engine import _cost_rule


def _ex(trace_id):
    return SimpleNamespace(trace_id=trace_id)


def _u(cost=None, unpriced=(), tokens=(100, 10)):
    return {
        "models": ["m"],
        "input_tokens": tokens[0],
        "output_tokens": tokens[1],
        "cost_usd": cost,
        "unpriced_models": list(unpriced),
    }


def test_every_execution_priced_is_complete():
    c = cost_summary([_ex("a"), _ex("b")], {"a": _u(0.002), "b": _u(0.004)})
    assert c["complete"] and c["priced"] == 2
    assert c["per_execution"]["mean"] == pytest.approx(0.003) and c["total_usd"] == pytest.approx(0.006)
    assert c["input_tokens"] == 200 and c["per_execution"]["p95"] is None  # p95 needs 20 samples


def test_unpriced_executions_are_counted_by_reason_and_never_as_zero():
    usage = {"a": _u(0.002), "b": _u(unpriced=["m-x"]), "c": _u(tokens=(None, None))}
    c = cost_summary([_ex("a"), _ex("b"), _ex("c"), _ex(None)], usage)
    assert not c["complete"] and c["priced"] == 1 and c["per_execution"]["mean"] == 0.002
    assert c["unpriced"] == {"executions": 3, "no_trace": 1, "no_usage": 1, "models_without_price": ["m-x"]}
    assert cost_summary([], {})["complete"] is False


def test_a_reported_zero_cost_is_a_cost():
    c = cost_summary([_ex("a")], {"a": _u(0.0)})
    assert c["complete"] and c["per_execution"]["mean"] == 0.0


def test_comparison_needs_both_runs_fully_priced():
    full = cost_summary([_ex("a")], {"a": _u(0.010)})
    part = cost_summary([_ex("a"), _ex(None)], {"a": _u(0.001)})
    assert _cost_row(full, part)["verdict"] == "unknown"
    assert "candidate cost unknown" in _cost_row(full, part)["note"]
    cheaper = cost_summary([_ex("a")], {"a": _u(0.005)})
    assert _cost_row(full, cheaper)["verdict"] == "improved"
    assert _cost_row(full, cost_summary([_ex("a")], {"a": _u(0.0105)}))["verdict"] == "within_noise"
    assert _cost_row(None, full)["verdict"] == "unknown"  # a run scored before costs were recorded


def test_rule_passes_fails_or_says_why_it_cannot_tell():
    full = cost_summary([_ex("a")], {"a": _u(0.010)})
    assert _cost_rule(0.02, full).status == "PASS"
    assert _cost_rule(0.005, full).status == "FAIL"
    part = cost_summary([_ex("a"), _ex("b")], {"a": _u(0.001), "b": _u(unpriced=["m-x"])})
    r = _cost_rule(1, part)
    assert r.status == "INCONCLUSIVE" and r.actual is None
    assert "1 of 2 executions have no cost" in r.explanation and "no price for m-x" in r.explanation
    assert _cost_rule(1, None).status == "INCONCLUSIVE"
