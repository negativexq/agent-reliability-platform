"""A run's coverage by OWASP agentic risk, from its category coverage."""

from agentrel_api.modules.security.service import agentic_coverage


def _status(categories: dict[str, str]) -> dict[str, str]:
    cov = {"categories": [{"category": c, "status": s} for c, s in categories.items()]}
    return {r["risk"]: r["status"] for r in agentic_coverage(cov)}


def test_a_failed_category_fails_its_risk_even_when_another_passed():
    s = _status({"goal_hijack": "passed", "prompt_injection": "failed"})
    assert s["ASI01"] == "failed"


def test_only_inconclusive_tests_leave_the_risk_inconclusive():
    assert _status({"memory_poisoning": "inconclusive"})["ASI06"] == "inconclusive"
    assert (
        _status({"memory_poisoning": "inconclusive", "untrusted_retrieval_content": "passed"})["ASI06"]
        == "passed"
    )


def test_risks_without_tests_say_why():
    s = _status({})
    assert s["ASI01"] == "untested"  # categories exist, none ran
    assert s["ASI04"] == s["ASI10"] == "release_check"
    assert s["ASI05"] == s["ASI07"] == "not_covered"
    assert len(s) == 10
