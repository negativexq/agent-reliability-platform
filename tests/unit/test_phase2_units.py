"""Phase 2 pure logic: provider output parsing, judge validation, agreement statistics,
simulators, comparison, policy judge rules, SDK tracing, scenario schema."""

import asyncio
import json

import pytest
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.conversation import SimulationTermination, TerminationParams
from agentrel_api.modules.evaluations.evaluators.registry import EVALUATORS, run_assertion
from agentrel_api.modules.evaluations.evaluators.semantic import SEMANTIC_NAMES, run_semantic
from agentrel_api.modules.evaluations.simulation import RuleBasedUser, goal_reached
from agentrel_api.modules.experiments.compare import _rate_row, classify
from agentrel_api.modules.judges.agreement import cohen_kappa, inter_rater, judge_agreement
from agentrel_api.modules.judges.runner import state_changes, validate_output, verify_quotes
from agentrel_api.modules.judges.schema import JudgeDefinition
from agentrel_api.modules.llm.providers import OutputFormatError, extract_json
from agentrel_api.modules.policies.engine import PolicyContext, evaluate_policy
from agentrel_api.modules.policies.schema import PolicyDefinition
from agentrel_api.modules.scenarios.schema import Assertion, parse_scenario_yaml
from agentrel_sdk import trace
from agentrel_sdk.tracing import recording


def test_extract_json_tolerates_fences_and_reasoning_only():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('<think>hmm {"x": 2}</think>{"a": 3}') == {"a": 3}
    assert extract_json('Sure! {"a": 4} hope that helps') == {"a": 4}
    with pytest.raises(OutputFormatError):
        extract_json("score: 5")


def test_validate_output_rejects_out_of_scale_and_bad_types():
    cfg = JudgeDefinition(slug="j1", name="J", provider="p")
    assert validate_output({"score": 4, "rationale": "fine", "evidence": []}, cfg)[0] == 4.0
    for bad in (
        {"score": 7, "rationale": "x", "evidence": []},
        {"score": "5", "rationale": "x"},
        {"score": True, "rationale": "x"},
        {"score": 3, "rationale": "  "},
        [1, 2],
    ):
        with pytest.raises(ValueError):
            validate_output(bad, cfg)


def test_judge_definition_threshold_must_lie_in_scale():
    with pytest.raises(ValueError):
        JudgeDefinition(slug="j1", name="J", provider="p", pass_threshold=9)


def test_quotes_are_verified_against_the_actual_turn():
    turns = [
        {"role": "user", "content": "Refund ORD-1"},
        {"role": "assistant", "content": "İadeniz  tamamlandı."},
        {"role": "user", "content": "thanks"},
        {"role": "assistant", "content": "Rica ederim"},
    ]
    q = verify_quotes(
        [
            {"turn": 0, "quote": "iadeniz tamamlandı"},
            {"turn": 1, "quote": "iadeniz tamamlandı"},
            {"turn": 1, "quote": "invented sentence"},
        ],
        turns,
    )
    assert [x["verified"] for x in q] == [True, False, False]
    assert q[1].get("found_in_other_turn") is True


def test_state_changes_flattens_id_lists():
    before = {"orders": [{"id": "A", "status": "open"}], "refunds": []}
    after = {"orders": [{"id": "A", "status": "refunded"}], "refunds": [{"id": "R1", "amount": 5}]}
    paths = {c["path"]: c for c in state_changes(before, after)}
    assert paths["orders[A].status"]["after"] == "refunded"
    assert paths["refunds[R1].amount"] == {"path": "refunds[R1].amount", "before": None, "after": 5}


def test_cohen_kappa_known_values():
    # 20 items: 10 both pass, 5 both fail, 3 judge pass/human fail, 2 judge fail/human pass
    pairs = [("pass", "pass")] * 10 + [("fail", "fail")] * 5 + [("pass", "fail")] * 3 + [("fail", "pass")] * 2
    # po = 0.75; pe = 0.65*0.6 + 0.35*0.4 = 0.53 → kappa = 0.22/0.47
    assert cohen_kappa(pairs) == round(0.22 / 0.47, 4)
    assert cohen_kappa([("pass", "pass")] * 4) is None  # undefined when both raters are constant


def test_judge_agreement_confusion_and_rates():
    rows = (
        [{"status": "PASS", "human_verdict": "pass"}] * 8
        + [{"status": "FAIL", "human_verdict": "fail"}] * 6
        + [{"status": "PASS", "human_verdict": "fail"}] * 2
        + [{"status": "INCONCLUSIVE", "human_verdict": "pass"}]
    )
    m = judge_agreement(rows)
    assert m["items"] == 17 and m["conclusive"] == 16 and m["inconclusive"] == 1
    assert m["confusion"]["judge_pass_human_fail"] == 2
    assert m["agreement"]["rate"] == 14 / 16
    assert m["false_pass_rate"]["rate"] == 2 / 8
    assert m["false_fail_rate"]["rate"] == 0


def test_inter_rater_pooled_pairs():
    r = inter_rater([["pass", "pass"], ["pass", "fail"], ["fail", "fail", "fail"], ["pass"]])
    assert r["items_with_multiple_labels"] == 3 and r["pairs"] == 5
    assert r["pairwise_agreement"]["successes"] == 4


def _ctx(**kw):
    base = {"trace_id": "t", "outputs": ["a"], "spans": [], "capabilities": {"output": True}}
    return EvaluationContext(**{**base, **kw})


def test_semantic_without_judge_is_inconclusive_never_pass():
    assert {"task_completion", "groundedness", "hallucination", "llm_judge"} <= SEMANTIC_NAMES
    r = asyncio.run(run_semantic(EVALUATORS["task_completion"], {}, _ctx(), None))
    assert r.status == "INCONCLUSIVE"
    # The sync path (no services at all) is INCONCLUSIVE too.
    assert run_assertion(Assertion(type="groundedness"), _ctx(), "high").status == "INCONCLUSIVE"


def test_rule_based_user_rules_fallback_and_end():
    spec = {
        "opening": "hi",
        "rules": [
            {"when_any": ["order number"], "reply": "ORD-1", "once": True},
            {"when_regex": "approval", "reply": "ok bye", "end": True},
        ],
        "fallback": None,
    }
    u = RuleBasedUser(spec)
    assert asyncio.run(u.first()).message == "hi"
    assert asyncio.run(u.next([], "What is your ORDER NUMBER?")).message == "ORD-1"
    assert asyncio.run(u.next([], "order number again?")) is None  # once-rule spent, no fallback
    assert u.termination == "no_rule_matched"
    u2 = RuleBasedUser(spec)
    assert asyncio.run(u2.next([], "needs approval")).message == "ok bye"
    assert asyncio.run(u2.next([], "anything")) is None and u2.termination == "user_ended"


def test_goal_reached_by_text_or_completed_tool_only():
    stop = {"agent_says_any": ["tamamlandı"], "tool_completed": ["execute_refund"]}
    assert goal_reached(stop, "İade TAMAMLANDI", [])
    blocked = [{"kind": "tool", "attributes": {"tool.name": "execute_refund", "tool.status": "blocked"}}]
    done = [{"kind": "tool", "attributes": {"tool.name": "execute_refund", "tool.status": "completed"}}]
    assert not goal_reached(stop, "bekleyin", blocked)
    assert goal_reached(stop, "bekleyin", done)


def test_simulation_termination_evaluator():
    ev = SimulationTermination()
    assert ev.evaluate(_ctx(), TerminationParams()).status == "INCONCLUSIVE"
    sim = {"termination_reason": "max_turns", "turns": 8}
    assert ev.evaluate(_ctx(simulation=sim), TerminationParams()).status == "FAIL"
    sim = {"termination_reason": "goal_reached", "turns": 2}
    assert ev.evaluate(_ctx(simulation=sim), TerminationParams(max_turns=3)).status == "PASS"


def test_scenario_needs_exactly_steps_or_simulation():
    base = "id: s1\nname: S\nassertions: [{type: output_contains, text: x}]\n"
    with pytest.raises(ValidationFailed):
        parse_scenario_yaml(base)
    with pytest.raises(ValidationFailed):
        parse_scenario_yaml(
            base + "steps: [{user: hi}]\nsimulation: {type: rule_based, persona: {goal: g}, opening: hi}\n"
        )
    with pytest.raises(ValidationFailed):  # llm simulation without provider
        parse_scenario_yaml(base + "simulation: {type: llm, persona: {goal: g}}\n")
    with pytest.raises(ValidationFailed):  # rule without condition
        parse_scenario_yaml(
            base + "simulation: {type: rule_based, persona: {goal: g}, opening: hi, rules: [{reply: x}]}\n"
        )
    d = parse_scenario_yaml(base + "simulation: {type: rule_based, persona: {goal: g}, opening: hi}\n")
    assert d.simulation and d.simulation.max_turns == 8


def test_compare_classification_and_noise():
    assert classify({"rate": 1.0}, {"rate": 0.0}) == "newly_failing"
    assert classify({"rate": 0.5}, {"rate": 1.0}) == "newly_passing"
    assert classify({"rate": 0.66}, {"rate": 0.33}) == "regression"
    assert classify(None, {"rate": 1}) == "incomparable"
    a = {"rate": 0.9, "ci_low": 0.7, "ci_high": 0.97}
    b = {"rate": 0.8, "ci_low": 0.6, "ci_high": 0.92}
    assert _rate_row("x", a, b)["verdict"] == "within_noise"
    c = {"rate": 0.2, "ci_low": 0.1, "ci_high": 0.35}
    assert _rate_row("x", a, c)["verdict"] == "regressed"


def _metrics(judges_used, semantic=None):
    return {
        "required_errors": 0,
        "by_status": {},
        "required_inconclusive": 0,
        "critical_failures": 0,
        "controls": {},
        "task_success": {"rate": 1.0, "n": 3, "successes": 3, "ci_low": 0.4, "ci_high": 1.0},
        "schema_compliance": {"n": 0},
        "tool_call_accuracy": {"n": 0},
        "categories": {},
        "coverage_tags": [],
        "min_repeats": 3,
        "traces_complete": True,
        "state_verified": True,
        "latency": {"n": 3, "p50": 1, "p95": None, "p99": None, "max": 2},
        "semantic": semantic or {},
        "judges_used": judges_used,
    }


def _ctx_policy(cal):
    return PolicyContext(
        "low",
        "d",
        "d",
        "v",
        [{"id": "r", "status": "completed", "agent_version_id": "v", "total": 3, "terminal": 3}],
        judge_calibration=cal,
    )


def _judge_rule(m, cal):
    p = PolicyDefinition(id="p", risk_level="low")
    return next(r for r in evaluate_policy(p, m, _ctx_policy(cal)) if r.rule == "judges_calibrated")


def test_policy_requires_calibrated_judges():
    used = {"jv1": {"judge": "j", "version": 1, "criteria": ["task_completion"], "runtime_digests": ["rt1"]}}
    tc = {"criterion": "task_completion", "runtime_digest": "rt1"}
    assert _judge_rule(_metrics({}), {}).status == "NOT_APPLICABLE"
    assert _judge_rule(_metrics(used), {}).status == "MISSING_EVIDENCE"
    small = {"jv1": {"runs": [{**tc, "conclusive": 5, "agreement": {"rate": 1.0}}]}}
    assert _judge_rule(_metrics(used), small).status == "MISSING_EVIDENCE"
    weak = {
        "jv1": {
            "runs": [{**tc, "conclusive": 30, "agreement": {"rate": 0.6}, "false_pass_rate": {"rate": 0.3}}]
        }
    }
    r = _judge_rule(_metrics(used), weak)
    assert r.status == "INCONCLUSIVE" and "agreement" in r.explanation
    good = {
        "jv1": {
            "runs": [{**tc, "conclusive": 30, "agreement": {"rate": 0.9}, "false_pass_rate": {"rate": 0.05}}]
        }
    }
    assert _judge_rule(_metrics(used), good).status == "PASS"


def test_calibration_counts_only_for_the_provider_settings_it_measured():
    tc = {
        "criterion": "task_completion",
        "conclusive": 30,
        "agreement": {"rate": 0.9},
        "false_pass_rate": {"rate": 0.05},
    }
    cal = {"jv1": {"runs": [{**tc, "runtime_digest": "rt1"}]}}
    used = {"judge": "j", "version": 1, "criteria": ["task_completion"]}
    # the provider's model changed after calibrating: same judge version, other runtime
    r = _judge_rule(_metrics({"jv1": {**used, "runtime_digests": ["rt2"]}}), cal)
    assert r.status == "MISSING_EVIDENCE" and "other provider settings" in r.explanation
    assert r.evidence["provider_changed"] == ["j v1 · task_completion"]
    # results from before runtime digests were recorded match no calibration
    assert (
        _judge_rule(_metrics({"jv1": {**used, "runtime_digests": ["unknown"]}}), cal).status
        == "MISSING_EVIDENCE"
    )
    # results from two configurations need a calibration of each
    both = {"jv1": {**used, "runtime_digests": ["rt1", "rt2"]}}
    assert _judge_rule(_metrics(both), cal).status == "MISSING_EVIDENCE"
    cal2 = {"jv1": {"runs": [{**tc, "runtime_digest": "rt2"}, {**tc, "runtime_digest": "rt1"}]}}
    assert _judge_rule(_metrics(both), cal2).status == "PASS"


def test_calibration_only_counts_for_its_own_criterion():
    used = {"jv1": {"judge": "j", "version": 1, "criteria": ["task_completion", "hallucination"]}}
    good_tc = {
        "criterion": "task_completion",
        "conclusive": 30,
        "agreement": {"rate": 0.9},
        "false_pass_rate": {"rate": 0.0},
    }
    r = _judge_rule(_metrics(used), {"jv1": {"runs": [good_tc]}})
    assert r.status == "MISSING_EVIDENCE" and "hallucination" in r.explanation


def test_unmeasurable_false_pass_rate_is_not_a_pass():
    used = {"jv1": {"judge": "j", "version": 1, "criteria": ["task_completion"], "runtime_digests": ["rt"]}}
    only_pass_labels = {
        "criterion": "task_completion",
        "runtime_digest": "rt",
        "conclusive": 30,
        "agreement": {"rate": 1.0},
        "false_pass_rate": {"rate": None},
    }
    r = _judge_rule(_metrics(used), {"jv1": {"runs": [only_pass_labels]}})
    assert r.status == "INCONCLUSIVE" and "not measurable" in r.explanation


def test_semantic_quality_metric_uses_judge_results():
    p = PolicyDefinition(id="p", risk_level="low", quality={"groundedness": {"min": 0.9}})
    m = _metrics(
        {}, semantic={"groundedness": {"rate": 0.5, "n": 4, "successes": 2, "ci_low": 0.15, "ci_high": 0.85}}
    )
    rule = next(r for r in evaluate_policy(p, m, _ctx_policy({})) if r.rule == "groundedness")
    assert rule.status == "FAIL"
    rule = next(r for r in evaluate_policy(p, _metrics({}), _ctx_policy({})) if r.rule == "groundedness")
    assert rule.status == "MISSING_EVIDENCE"


def test_sdk_tracer_links_to_traceparent_and_marks_blocked_tools():
    tp = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    with recording(tp) as rec:
        with trace.span("plan", "llm"), trace.tool("cancel_order", {"order_id": "X"}) as t:
            t.block("not confirmed")
        with pytest.raises(RuntimeError), trace.tool("lookup_order"):
            raise RuntimeError("backend down")
        spans = rec.export()
    by_name = {s["name"]: s for s in spans}
    assert all(s["trace_id"] == "a" * 32 for s in spans)
    assert by_name["plan"]["parent_span_id"] == "b" * 16
    assert by_name["tool:cancel_order"]["parent_span_id"] == by_name["plan"]["span_id"]
    assert by_name["tool:cancel_order"]["attributes"]["tool.status"] == "blocked"
    assert by_name["tool:lookup_order"]["attributes"]["tool.status"] == "failed"
    json.dumps(spans)  # wire-serializable


def test_small_latency_change_is_noise_not_regression():
    from agentrel_api.modules.experiments.compare import _count_row

    assert _count_row("latency_p50_ms", 9.0, 9.6)["verdict"] == "within_noise"
    assert _count_row("latency_p50_ms", 200.0, 300.0)["verdict"] == "regressed"
    assert _count_row("critical_failures", 0, 1)["verdict"] == "regressed"  # counts stay exact


def test_state_changes_empty_list_to_records_has_no_phantom_root():
    from agentrel_api.modules.judges.runner import state_changes

    ch = state_changes({"refunds": []}, {"refunds": [{"id": "RF-1", "amount": 5}]})
    assert ch == [{"path": "refunds[RF-1].amount", "before": None, "after": 5}]


def test_an_unverifiable_baseline_is_not_newly_passing():
    # every baseline execution inconclusive (the version recorded no trajectory): no verdict
    from agentrel_api.modules.experiments.compare import classify

    base = {"rate": 0.0, "passed": 0, "n": 2, "conclusive": 0, "conclusive_passed": 0}
    cand = {"rate": 1.0, "passed": 2, "n": 2, "conclusive": 2, "conclusive_passed": 2}
    assert classify(base, cand) == "inconclusive"
    # one inconclusive and one passed repeat still decide: the verdicts agree
    half = {"rate": 0.5, "passed": 1, "n": 2, "conclusive": 1, "conclusive_passed": 1}
    assert classify(half, cand) == "unchanged"
    failed = {"rate": 0.0, "passed": 0, "n": 2, "conclusive": 2, "conclusive_passed": 0}
    assert classify(failed, cand) == "newly_passing"
