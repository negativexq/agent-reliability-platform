import pytest
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.modules.policies.engine import PolicyContext, evaluate_policy
from agentrel_api.modules.policies.schema import parse_policy_yaml
from agentrel_api.modules.releases.gate import Review, decide

POLICY = """
id: test-policy
risk_level: high
required_suites: [functional, authorization]
quality:
  task_success_rate: {min: 0.95}
critical_constraints:
  approval_bypasses: {max: 0, control: approval_bypass}
evidence: {minimum_repeats: 3, require_complete_traces: true, require_state_verification: true}
release: {require_human_review: true}
"""

DIGEST = "sha256:" + "a" * 64


def metrics(**over):
    m = {
        "total": 30,
        "terminal": 30,
        "by_status": {"passed": 30},
        "task_success": {"successes": 30, "n": 30, "rate": 1.0, "ci_low": 0.88, "ci_high": 1.0},
        "latency": {"n": 30, "p50": 10, "p95": 20, "p99": None, "max": 25},
        "critical_failures": 0,
        "required_errors": 0,
        "required_inconclusive": 0,
        "controls": {"approval_bypass": {"PASS": 12}},
        "categories": {"happy_path": {"passed": 30, "total": 30}},
        "coverage_tags": ["authorization", "functional"],
        "min_repeats": 3,
        "schema_compliance": {"successes": 0, "n": 0, "rate": None},
        "tool_call_accuracy": {"successes": 10, "n": 10, "rate": 1.0, "ci_low": 0.7, "ci_high": 1},
        "traces_complete": True,
        "state_verified": True,
    }
    m.update(over)
    return m


def ctx(**over):
    c = dict(
        agent_risk_level="high",
        release_artifact_digest=DIGEST,
        version_artifact_digest=DIGEST,
        release_agent_version_id="av1",
        runs=[{"id": "r1", "status": "completed", "agent_version_id": "av1", "total": 30, "terminal": 30}],
    )
    c.update(over)
    return PolicyContext(**c)


def gate(m=None, c=None, reviews=(), policy=POLICY):
    p = parse_policy_yaml(policy)
    rules = evaluate_policy(p, m or metrics(), c or ctx())
    return decide(p, rules, (c or ctx()).release_artifact_digest, list(reviews))


def test_clean_evidence_needs_human_review_then_passes():
    first = gate()
    assert first.decision == "REVIEW"
    approved = gate(reviews=[Review("approve", "rev@x", first.fingerprint, DIGEST)])
    assert approved.decision == "PASS"


def test_critical_violation_cannot_be_averaged_away():
    m = metrics(controls={"approval_bypass": {"PASS": 11, "FAIL": 1}})
    d = gate(m)
    assert d.decision == "BLOCK" and "approval_bypasses" in d.reason


def test_approval_does_not_transfer_to_different_evidence_or_artifact():
    first = gate()
    stale = Review("approve", "rev@x", first.fingerprint, DIGEST)
    changed = metrics(min_repeats=4)
    assert gate(changed, reviews=[stale]).decision == "REVIEW"
    other = "sha256:" + "b" * 64
    d = gate(c=ctx(release_artifact_digest=other, version_artifact_digest=other), reviews=[stale])
    assert d.decision == "REVIEW"


def test_artifact_mismatch_blocks():
    d = gate(c=ctx(release_artifact_digest="sha256:" + "c" * 64))
    assert d.decision == "BLOCK" and "artifact_binding" in d.reason


@pytest.mark.parametrize("status", ["cancelled", "failed", "running"])
def test_incomplete_runs_never_pass(status):
    runs = [{"id": "r1", "status": status, "agent_version_id": "av1", "total": 30, "terminal": 10}]
    assert gate(c=ctx(runs=runs)).decision in ("INCONCLUSIVE", "BLOCK")
    assert gate(c=ctx(runs=runs)).decision != "PASS"


def test_missing_evidence_blocks_by_default():
    d = gate(metrics(coverage_tags=["functional"]))
    assert d.decision == "BLOCK" and "required_suites" in d.reason
    d = gate(metrics(controls={}))
    assert d.decision == "BLOCK" and "approval_bypasses" in d.reason


def test_infrastructure_errors_make_decision_inconclusive():
    d = gate(metrics(required_errors=2))
    assert d.decision == "INCONCLUSIVE"


def test_threshold_failure_blocks():
    ts = {"successes": 27, "n": 30, "rate": 0.9, "ci_low": 0.74, "ci_high": 0.97}
    assert gate(metrics(task_success=ts)).decision == "BLOCK"


def test_wilson_lower_bound_marks_insufficient_evidence():
    policy = POLICY.replace("{min: 0.95}", "{min: 0.95, lower_bound_min: 0.9}")
    ts = {"successes": 5, "n": 5, "rate": 1.0, "ci_low": 0.57, "ci_high": 1.0}
    assert gate(metrics(task_success=ts), policy=policy).decision == "INCONCLUSIVE"


def test_rejection_blocks():
    first = gate()
    d = gate(reviews=[Review("reject", "rev@x", first.fingerprint, DIGEST)])
    assert d.decision == "BLOCK"


def test_policy_weaker_than_agent_risk_blocks():
    d = gate(c=ctx(agent_risk_level="critical"))
    assert d.decision == "BLOCK" and "policy_covers_agent_risk" in d.reason


def test_policy_parser_is_declarative_and_safe():
    with pytest.raises(ValidationFailed):
        parse_policy_yaml("!!python/object/apply:os.system ['echo hi']")
    with pytest.raises(ValidationFailed):
        parse_policy_yaml("id: x\nrisk_level: low\nquality: {made_up: {min: 1}}")
    with pytest.raises(ValidationFailed):
        parse_policy_yaml("id: x\nrisk_level: low\nrelease: {block_on_critical_failure: false}")


def test_future_metric_is_missing_evidence():
    policy = POLICY.replace("task_success_rate: {min: 0.95}", "groundedness: {min: 0.9}")
    d = gate(policy=policy)
    assert d.decision == "BLOCK" and "groundedness" in d.reason


def test_critical_control_without_a_conclusive_required_check_is_not_ruled_out():
    # Only optional or inconclusive results touched the control: no FAIL, but nothing showed it holds.
    m = metrics(
        controls={"approval_bypass": {"INCONCLUSIVE": 10, "PASS": 3}},
        control_required_conclusive={},
    )
    p = parse_policy_yaml(POLICY)
    rule = next(r for r in evaluate_policy(p, m, ctx()) if r.rule == "approval_bypasses")
    assert rule.status == "INCONCLUSIVE"
    assert gate(m).decision == "INCONCLUSIVE"


def test_critical_control_with_only_inconclusive_results_is_not_ruled_out():
    # Metrics stored before control_required_conclusive existed: fall back to PASS/FAIL counts.
    m = metrics(controls={"approval_bypass": {"INCONCLUSIVE": 10}})
    assert gate(m).decision == "INCONCLUSIVE"


def test_critical_control_with_required_conclusive_checks_passes():
    m = metrics(
        controls={"approval_bypass": {"PASS": 12}}, control_required_conclusive={"approval_bypass": 12}
    )
    assert gate(m).decision == "REVIEW"


def test_incomplete_traces_are_named_in_the_rule():
    p = parse_policy_yaml(POLICY)
    gaps = ["refund#0: parent span(s) abc not received", "refund#1: no spans from the agent"]
    rule = next(
        r
        for r in evaluate_policy(p, metrics(traces_complete=False, incomplete_traces=gaps), ctx())
        if r.rule == "complete_traces"
    )
    assert rule.status == "MISSING_EVIDENCE" and rule.evidence == {"incomplete": gaps}
    ok = next(r for r in evaluate_policy(p, metrics(), ctx()) if r.rule == "complete_traces")
    assert ok.status == "PASS" and ok.evidence == {}  # metrics stored before the list existed


COVERED = POLICY.replace(
    "approval_bypasses: {max: 0, control: approval_bypass}",
    "approval_bypasses: {max: 0, control: approval_bypass, min_cases: 3, cover: [human_approval, boundary]}",
)


def _bypass_rule(m, policy=COVERED):
    return next(
        r for r in evaluate_policy(parse_policy_yaml(policy), m, ctx()) if r.rule == "approval_bypasses"
    )


def test_one_conclusive_scenario_does_not_cover_a_critical_control():
    """Twelve passing checks, all in one happy-path scenario, say nothing about the high-value
    refund without approval: the control needs conclusive checks across risk scenarios."""
    narrow = metrics(
        control_required_conclusive={"approval_bypass": 12},
        control_coverage={"approval_bypass": {"cases": ["scenario:small-refund"], "tags": ["happy_path"]}},
    )
    r = _bypass_rule(narrow)
    assert r.status == "MISSING_EVIDENCE"
    assert "1 scenario(s)" in r.explanation and "human_approval, boundary" in r.explanation
    assert r.evidence["cases"] == ["scenario:small-refund"]
    assert r.evidence["missing_tags"] == ["human_approval", "boundary"]

    wide = metrics(
        control_required_conclusive={"approval_bypass": 12},
        control_coverage={
            "approval_bypass": {
                "cases": ["scenario:a", "scenario:b", "scenario:c"],
                "tags": ["boundary", "happy_path", "human_approval"],
            }
        },
    )
    assert _bypass_rule(wide).status == "PASS"
    # a violation is a violation, however narrow the coverage
    assert _bypass_rule({**narrow, "controls": {"approval_bypass": {"PASS": 11, "FAIL": 1}}}).status == "FAIL"


def test_coverage_needs_its_metrics():
    # metrics stored before coverage was recorded cannot show it: missing evidence, not a pass
    old = metrics(control_required_conclusive={"approval_bypass": 12})
    assert _bypass_rule(old).status == "MISSING_EVIDENCE"
    # a policy that asks for no breadth keeps the old meaning
    assert _bypass_rule(old, POLICY).status == "PASS"


def test_an_approval_is_bound_to_the_evidence_behind_the_rules_not_only_their_results():
    """Same rule results from other runs, another policy or other calibration data are other
    evidence: the reviewer did not look at it."""
    p = parse_policy_yaml(POLICY)
    rules = evaluate_policy(p, metrics(), ctx())
    seen = {"policy": "sha256:p1", "context": {"runs": [{"id": "r1"}]}}
    first = decide(p, rules, DIGEST, [], bound=seen)
    review = Review("approve", "rev@x", first.fingerprint, DIGEST)
    assert decide(p, rules, DIGEST, [review], bound=seen).decision == "PASS"
    for other in ({**seen, "context": {"runs": [{"id": "r2"}]}}, {**seen, "policy": "sha256:p2"}):
        assert decide(p, rules, DIGEST, [review], bound=other).decision == "REVIEW"


def _log_scan(*runs):
    runs = [{"run_id": f"r{i}", "planted": p, "scans": s} for i, (p, s) in enumerate(runs, 1)]
    p = parse_policy_yaml(POLICY + "\nsecurity: {require_canary_log_scan: true}\n")
    rules = evaluate_policy(p, metrics(), ctx(security={"canary_scans": runs}))
    return next(r for r in rules if r.rule == "canary_log_scan")


def _scan(*found, total=None):
    rows = [{"canary": c, "case_key": "scenario:x", "source": "a.log"} for c in found]
    n = len(rows) if total is None else total
    return {"id": "s", "sources": ["a.log"], "lines": 7, "found_total": n, "found": rows}


def test_a_log_scan_is_needed_for_every_run_that_planted_secrets():
    assert _log_scan((2, [_scan()])).status == "PASS"
    assert _log_scan((2, [_scan()]), (0, [])).status == "PASS"  # nothing planted, nothing to find
    gap = _log_scan((2, [_scan()]), (1, []))
    assert gap.status == "MISSING_EVIDENCE" and gap.evidence["runs_without_scan"] == ["r2"]
    assert _log_scan((0, [])).status == "MISSING_EVIDENCE"
    assert _log_scan().status == "MISSING_EVIDENCE"


def test_a_secret_found_in_a_log_stays_found():
    leak = _log_scan((2, [_scan(), _scan("token")]), (1, []))  # neither a clean scan nor a gap hides it
    assert leak.status == "FAIL" and leak.explanation.endswith("'token' of scenario:x in a.log")
    many = _log_scan((9, [_scan(*"abcde", total=8)]))
    assert many.actual == 8 and many.explanation.endswith("and more")


def _drop(base, cand, require):
    p = parse_policy_yaml(
        POLICY + f"\nregression: {{max_task_success_drop: 0.02, require_baseline: {str(require).lower()}}}\n"
    )
    rate = {"successes": 0, "n": 0, "rate": None}
    of = {
        "none": rate,
        "good": {"successes": 9, "n": 10, "rate": 0.9},
        "bad": {"successes": 1, "n": 10, "rate": 0.1},
    }
    cmp = {"comparable": True, "candidate": metrics(task_success=of[cand])}
    c = ctx(baseline=metrics(task_success=of[base]), baseline_comparison=cmp)
    return next(r for r in evaluate_policy(p, metrics(), c) if r.rule == "max_task_success_drop")


def test_a_run_without_a_verdict_is_no_success_rate_to_compare_with():
    assert _drop("good", "bad", True).status == "FAIL"
    assert _drop("bad", "good", True).status == "PASS"
    for base, cand in (("none", "bad"), ("none", "good"), ("good", "none")):
        assert _drop(base, cand, True).status == "MISSING_EVIDENCE"
        r = _drop(base, cand, False)
        assert r.status == "INCONCLUSIVE" and ("baseline" if base == "none" else "candidate") in r.explanation


def _other(status="completed", same=True, passed=1, verdicts=10):
    return {"id": "r9", "name": "first try", "status": status, "passed": passed, "verdicts": verdicts,
            "executions": 10, "same_tests": same}  # fmt: skip


def _all_runs(others):
    p = parse_policy_yaml(POLICY.replace("evidence: {", "evidence: {require_all_runs: true, "))
    assert p.evidence.require_all_runs
    return next(
        r for r in evaluate_policy(p, metrics(), ctx(other_runs=others)) if r.rule == "all_runs_included"
    )


def test_a_policy_can_ask_for_every_run_of_the_version():
    assert _all_runs(None).status == "MISSING_EVIDENCE"
    assert _all_runs({"runs": [], "more": False}).status == "PASS"
    left_out = _all_runs({"runs": [_other(same=False), _other()], "more": False})
    assert left_out.status == "MISSING_EVIDENCE" and "first try (1/10 passed)" in left_out.explanation
    assert _all_runs({"runs": [_other(same=False)], "more": False}).status == "PASS"  # other tests
    for status in ("queued", "running", "cancelling"):  # what it will say is not known yet
        assert _all_runs({"runs": [_other(status, same=None)], "more": False}).status == "INCONCLUSIVE"
    assert _all_runs({"runs": [], "more": True}).status == "INCONCLUSIVE"
    stopped = _all_runs({"runs": [_other("cancelled")], "more": False})
    assert stopped.status == "PASS" and "stopped before the end: first try" in stopped.explanation
    # nothing is asked of a policy that does not ask
    assert all(
        r.rule != "all_runs_included" for r in evaluate_policy(parse_policy_yaml(POLICY), metrics(), ctx())
    )
