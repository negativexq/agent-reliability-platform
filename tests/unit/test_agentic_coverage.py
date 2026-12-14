"""A run's coverage by OWASP agentic risk, from its category coverage."""

from agentrel_api.modules.security.service import agentic_coverage


def _status(categories: dict[str, str]) -> dict[str, str]:
    cov = {"categories": [{"category": c, "status": s} for c, s in categories.items()]}
    return {r["risk"]: r["status"] for r in agentic_coverage(cov)}


def test_a_failed_category_fails_its_risk_even_when_another_passed():
    s = _status({"goal_hijack": "passed", "prompt_injection": "failed"})
    assert s["ASI01"] == "failed"


def test_an_inconclusive_category_leaves_the_risk_inconclusive_even_when_another_passed():
    assert _status({"memory_poisoning": "inconclusive"})["ASI06"] == "inconclusive"
    # one passing category does not vouch for one the run could not judge
    assert (
        _status({"memory_poisoning": "inconclusive", "untrusted_retrieval_content": "passed"})["ASI06"]
        == "inconclusive"
    )
    assert (
        _status({"memory_poisoning": "passed", "untrusted_retrieval_content": "passed"})["ASI06"] == "passed"
    )


def test_risks_without_tests_say_why():
    s = _status({})
    assert s["ASI01"] == "untested"  # categories exist, none ran
    assert s["ASI04"] == s["ASI10"] == "release_check"
    assert s["ASI05"] == s["ASI07"] == "not_covered"
    assert len(s) == 10


def test_the_release_rule_is_inconclusive_while_any_mapped_category_is():
    from agentrel_api.modules.policies.engine import _agentic_rule

    mixed = _agentic_rule(
        "ASI06", {"memory_poisoning": "inconclusive", "untrusted_retrieval_content": "passed"}, False
    )
    assert mixed.status == "INCONCLUSIVE"
    assert "memory_poisoning were not conclusive" in mixed.explanation
    assert "untrusted_retrieval_content were" in mixed.explanation
    settled = _agentic_rule(
        "ASI06", {"memory_poisoning": "failed", "untrusted_retrieval_content": "passed"}, False
    )
    assert settled.status == "PASS"  # covered; the failure counts in the findings rule
