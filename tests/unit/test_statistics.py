"""Repeats of one scenario are not independent samples: pass^k asks whether a scenario passes
every time, and the scenario bootstrap gives an interval that counts scenarios, not repeats."""

from types import SimpleNamespace

import pytest
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.modules.evaluations.metrics import aggregate
from agentrel_api.modules.evaluations.stats import pass_hat_k, scenario_bootstrap, wilson_interval
from agentrel_api.modules.policies.schema import parse_policy_yaml

from tests.unit.test_policy_gate import POLICY, gate, metrics


def test_pass_hat_k_is_the_chance_that_k_draws_all_pass():
    # 2 of 3 passed: two draws without replacement both pass in 1 of 3 ways
    assert pass_hat_k([(2, 3)], 1) == pytest.approx(2 / 3)
    assert pass_hat_k([(2, 3)], 2) == pytest.approx(1 / 3)
    assert pass_hat_k([(2, 3)], 3) == 0
    # averaged over scenarios; one that passed every time counts 1
    assert pass_hat_k([(3, 3), (2, 3)], 2) == pytest.approx((1 + 1 / 3) / 2)
    # a scenario with fewer than k conclusive trials says nothing about k
    assert pass_hat_k([(1, 1)], 2) is None
    assert pass_hat_k([], 1) is None


def test_the_scenario_bootstrap_is_wider_than_wilson_when_scenarios_pass_or_fail_as_a_block():
    # 10 scenarios × 10 repeats: 5 always pass, 5 always fail. Wilson sees 100 coin flips;
    # there are really 10 independent observations.
    cases = [(10, 10)] * 5 + [(0, 10)] * 5
    w_lo, w_hi = wilson_interval(50, 100)
    lo, hi = scenario_bootstrap(cases)
    assert lo < w_lo - 0.1 and hi > w_hi + 0.1
    assert scenario_bootstrap(cases) == (lo, hi)  # deterministic: same evidence, same interval


def test_the_scenario_bootstrap_is_never_narrower_than_wilson():
    # every scenario passed every time: each resample is 100%, but the evidence is finite
    lo, hi = scenario_bootstrap([(3, 3)] * 4)
    assert (lo, hi) == pytest.approx(wilson_interval(12, 12))
    assert scenario_bootstrap([(3, 3)]) is None  # one scenario: nothing to resample


def _ex(key: str, status: str, i: int):
    return SimpleNamespace(
        id=f"{key}-{i}",
        case_key=f"scenario:{key}",
        case_name=key,
        category="functional",
        severity="high",
        tags=[],
        status=status,
        repeat_index=i,
        latency_ms=10.0,
        trace_id=None,
        state_after=None,
        capabilities={},
    )


def test_run_metrics_report_pass_k_and_the_scenario_interval():
    execs = [_ex("a", "passed", i) for i in range(3)]
    execs += [_ex("b", s, i) for i, s in enumerate(["passed", "failed", "passed"])]
    execs += [_ex("c", s, i) for i, s in enumerate(["passed", "error", "passed"])]
    m = aggregate(execs, [], {})
    a, b, c = sorted(m["per_case"], key=lambda x: x["case_key"])
    assert (a["conclusive"], a["conclusive_passed"]) == (3, 3)
    assert (b["conclusive"], b["conclusive_passed"]) == (3, 2)
    assert (c["conclusive"], c["conclusive_passed"]) == (2, 2)  # the error is not a verdict
    # pass^k over the scenarios with at least k verdicts
    assert m["pass_k"] == [
        {"k": 1, "value": pytest.approx((1 + 2 / 3 + 1) / 3), "scenarios": 3},
        {"k": 2, "value": pytest.approx((1 + 1 / 3 + 1) / 3), "scenarios": 3},
        {"k": 3, "value": pytest.approx((1 + 0) / 2), "scenarios": 2},
    ]
    s = m["task_success_by_scenario"]
    assert (s["successes"], s["n"], s["scenarios"]) == (7, 8, 3)
    assert s["ci_low"] <= m["task_success"]["ci_low"] and s["method"] == "scenario_bootstrap"


BOOT = POLICY.replace("{min: 0.95}", "{min: 0.95, lower_bound_min: 0.9, interval: scenario_bootstrap}")


def _by_scenario(lo: float, scenarios: int = 10):
    return {
        "successes": 30,
        "n": 30,
        "rate": 1.0,
        "ci_low": lo,
        "ci_high": 1.0,
        "scenarios": scenarios,
        "method": "scenario_bootstrap",
    }


def test_a_policy_can_take_the_lower_bound_from_the_scenario_bootstrap():
    ts = {"successes": 30, "n": 30, "rate": 1.0, "ci_low": 0.95, "ci_high": 1.0}
    # Wilson over 30 executions clears 0.9; the interval over the scenarios does not
    assert (
        gate(
            metrics(task_success=ts),
            policy=POLICY.replace("{min: 0.95}", "{min: 0.95, lower_bound_min: 0.9}"),
        ).decision
        == "REVIEW"
    )
    d = gate(metrics(task_success=ts, task_success_by_scenario=_by_scenario(0.8)), policy=BOOT)
    (rule,) = [r for r in d.rules if r.rule == "task_success_rate"]
    assert d.decision == "INCONCLUSIVE" and rule.status == "INCONCLUSIVE"
    assert "over 10 scenarios" in rule.explanation and rule.evidence["by_scenario"]["ci_low"] == 0.8
    ok = gate(metrics(task_success=ts, task_success_by_scenario=_by_scenario(0.92)), policy=BOOT)
    assert ok.decision == "REVIEW"


def test_runs_without_a_scenario_interval_are_missing_evidence_for_it():
    d = gate(metrics(), policy=BOOT)
    assert d.decision == "BLOCK" and "task_success_rate" in d.reason


CONSISTENT = POLICY + "consistency: {k: 3, min: 0.9}\n"


def _per_case(*cases: tuple[int, int]):
    return [
        {"case_key": f"scenario:s{i}", "conclusive": n, "conclusive_passed": c}
        for i, (c, n) in enumerate(cases)
    ]


def test_pass_k_blocks_an_agent_that_passes_often_but_not_every_time():
    # 28 of 30 = 93%, but two scenarios fail once in three tries: pass^3 = 8/10
    m = metrics(per_case=_per_case(*([(3, 3)] * 8 + [(2, 3)] * 2)))
    d = gate(m, policy=CONSISTENT)
    assert d.decision == "BLOCK" and "consistency" in d.reason
    (rule,) = [r for r in d.rules if r.rule == "consistency"]
    assert rule.status == "FAIL" and rule.actual == pytest.approx(0.8)
    assert gate(metrics(per_case=_per_case(*[(3, 3)] * 10)), policy=CONSISTENT).decision == "REVIEW"


def test_pass_k_needs_k_verdicts_in_every_scenario():
    m = metrics(per_case=_per_case(*([(3, 3)] * 9 + [(2, 2)])))
    d = gate(m, policy=CONSISTENT)
    (rule,) = [r for r in d.rules if r.rule == "consistency"]
    assert rule.status == "MISSING_EVIDENCE" and "s9" in rule.explanation
    old = metrics(per_case=[{"case_key": "scenario:x", "n": 3, "passed": 3}])  # before verdict counts
    (rule,) = [r for r in gate(old, policy=CONSISTENT).rules if r.rule == "consistency"]
    assert rule.status == "MISSING_EVIDENCE"


def _refused(source: str) -> str:
    with pytest.raises(ValidationFailed) as e:
        parse_policy_yaml(source)
    return str(e.value.details)


def test_policy_statistics_are_validated():
    assert "minimum_repeats" in _refused(POLICY + "consistency: {k: 5, min: 0.9}\n")  # repeats are 3
    other = "tool_call_accuracy: {min: 0.9, interval: scenario_bootstrap}"
    assert "task_success_rate only" in _refused(POLICY.replace("task_success_rate: {min: 0.95}", other))
    with pytest.raises(ValidationFailed):
        parse_policy_yaml(POLICY + "consistency: {k: 1, min: 0.9}\n")  # pass^1 is the success rate


def test_a_category_lower_bound_is_enforced():
    policy = POLICY + "category_success_rate:\n  happy_path: {min: 0.9, lower_bound_min: 0.9}\n"
    d = gate(metrics(categories={"happy_path": {"passed": 5, "total": 5}}), policy=policy)
    (rule,) = [r for r in d.rules if r.rule == "category:happy_path"]
    assert rule.status == "INCONCLUSIVE"  # 5/5 has a Wilson lower bound of 0.57
