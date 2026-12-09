"""A review task asks the assertion's rubric, else the criterion's, never the judge's reason:
the reason carries the verdict and score, and the review is blind until the label is in."""

from types import SimpleNamespace

from agentrel_api.modules.annotations.service import criterion_question


def _ex(*assertions):
    return SimpleNamespace(case_snapshot={"assertions": list(assertions)})


def _result(evaluator, index, reason="groundedness: score 5 ≥ threshold 4 — supported"):
    return SimpleNamespace(evaluator=evaluator, assertion_index=index, reason=reason)


def test_the_assertion_rubric_is_asked():
    ex = _ex({"type": "tool_called"}, {"type": "llm_judge", "rubric": "Offers a next step."})
    assert criterion_question(ex, _result("llm_judge", 1)) == "Offers a next step."


def test_a_criterion_without_rubric_asks_the_criterion():
    q = criterion_question(_ex({"type": "groundedness"}), _result("groundedness", 0))
    assert q.startswith("Groundedness: ") and "threshold" not in q


def test_the_judge_verdict_never_leaks():
    r = _result("llm_judge", 0, reason="custom: score 2 < threshold 4 — no alternative")
    assert "threshold" not in criterion_question(_ex({"type": "llm_judge"}), r)
