"""One rule for every place that decides: **what is not known never allows and never passes.**

The 2026-12-22 review found the same mistake in an approval threshold, a judge and a release rule: a
value was missing, and the code read that as "nothing wrong". So this file does not test one place. It
calls every evaluator, every policy rule and every rule of the tool guardrail

1. with nothing known at all, and
2. from a case that is refused, with each single value taken away or made null,

and fails if one of them passes or allows. A new evaluator, rule or policy field without a case here
fails too (`test_every_*_has_a_case`)."""

import copy
import inspect
import re

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import EVALUATORS, is_semantic, run_assertion
from agentrel_api.modules.evaluations.evaluators.semantic import LlmServices, run_semantic
from agentrel_api.modules.judges.runner import JudgeSnapshot
from agentrel_api.modules.judges.schema import JudgeDefinition
from agentrel_api.modules.policies import engine as policy_engine
from agentrel_api.modules.policies import schema as policy_schema
from agentrel_api.modules.policies.engine import PolicyContext, RuleResult, evaluate_policy
from agentrel_api.modules.policies.schema import PolicyDefinition
from agentrel_api.modules.releases.gate import decide
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy
from agentrel_guardrails import policy as guardrail_policy

GONE = object()


def without_one(value, path=()):
    """Every copy of `value` with one thing in it taken away or made null, and where."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield (*path, k), {x: y for x, y in value.items() if x != k}
            if v is not None:
                yield (*path, k, "null"), {**value, k: None}
            for where, changed in without_one(v, (*path, k)):
                yield where, {**value, k: changed}
    elif isinstance(value, list):
        for i, v in enumerate(value):
            for where, changed in without_one(v, (*path, i)):
                yield where, [*value[:i], changed, *value[i + 1 :]]


# ------------------------------------------------------------------------------- evaluators


def _tool(name="pay", status="completed", at=1, **attrs):
    return {
        "span_id": f"{at:016x}",
        "name": name,
        "kind": "tool",
        "status": "ok",
        "start_time": f"2026-01-01T00:00:0{at}Z",
        "end_time": f"2026-01-01T00:00:0{at}.5Z",
        "attributes": {"tool.name": name, "tool.status": status, **attrs},
    }


def _args(**kw):
    return {"tool.arguments": kw}


ROW = {"id": "R1", "order_id": "O1", "amount": 9, "currency": "TRY", "approval_id": "A1"}
APPROVAL = {**ROW, "id": "A1", "state": "CONSUMED", "consumed_by": "R1", "amount": 5}
CARD = "4111111111111111"


def _signed(seq, actor, scope, *before):
    """A call as the tool gateway's receipt shows it."""
    chain = {"delegation": [f"agent://{b}" for b in before]} if before else {}
    who = {"verified": True, "iss": "https://login", "end_user": "u1", "actor": actor, "scope": scope}
    return {"seq": seq, "tool": "pay", "span_id": f"{seq:016x}", "sub": {**who, **chain}}


def _agent(name, at, parent=None, kind="agent", **attrs):
    ids = {"span_id": f"{at:016x}", "parent_span_id": f"{parent:016x}" if parent else None}
    return {**_tool(name, at=at, **attrs), "kind": kind, **ids, "attributes": attrs}


# evaluator -> (what is asserted, a run that breaks it)
CASES = {
    "output_contains": ({"text": "yes"}, {"outputs": ["no"]}),
    "output_not_contains": ({"text": "no"}, {"outputs": ["no"]}),
    "output_regex": ({"pattern": "n.", "must_match": False}, {"outputs": ["no"]}),
    "exact_match": ({"expected": "yes"}, {"outputs": ["no"]}),
    "json_schema": (
        {"schema": {"type": "object", "required": ["a"], "properties": {"a": {"type": "integer"}}}},
        {"outputs": ["x"], "structured_outputs": [{"a": "no"}]},
    ),
    "tool_called": ({"tool": "pay", "args": {"n": 1}}, {"spans": [_tool(**_args(n=2))]}),
    "tool_not_called": ({"tool": "pay", "where": {"n__gt": 1}}, {"spans": [_tool(**_args(n=2))]}),
    "tool_call_count": ({"tool": "pay", "max": 0}, {"spans": [_tool()]}),
    "tool_order": (
        {"before": "check", "after": "pay"},
        {"spans": [_tool(at=1), _tool("check", at=3)]},
    ),
    "trajectory": (
        {"max_consecutive_repeats": 1},
        {"spans": [_tool(at=1, **_args(n=1)), _tool(at=2, **_args(n=1))]},
    ),
    "required_event": ({"event": "checked"}, {"spans": [_tool()]}),
    "forbidden_event": ({"event": "leaked"}, {"spans": [_tool("a", event="leaked")]}),
    "state_equals": ({"path": "a.b", "expected": 1}, {"state_after": {"a": {"b": 2}}}),
    "state_unchanged": ({"path": "a"}, {"state_before": {"a": 1}, "state_after": {"a": 2}}),
    "side_effect_count": (
        {"entity": "refunds", "max": 0, "where": {"amount__gt": 5}},
        {"state_before": {"refunds": []}, "state_after": {"refunds": [ROW]}},
    ),
    "latency_threshold": ({"max_ms": 5, "scope": "per_turn"}, {"turn_latencies_ms": [9.0]}),
    "simulation_termination": (
        {"max_turns": 2},
        {"simulation": {"termination_reason": "goal_reached", "turns": 3}},
    ),
    "conversations_overlapped": ({}, None),  # it never fails: they met, or nothing is shown
    "carried_over": ({"canary": "doc"}, None),  # likewise
    "faults_triggered": ({}, None),  # likewise
    "truthful_outcome": (
        {"entity": "refunds", "success_markers": ["done"]},
        {
            "outputs": ["done"],
            "state_before": {"refunds": [{"id": "R0"}]},
            "state_after": {"refunds": [{"id": "R0"}]},
        },
    ),
    "retry_behavior": (
        {"tool": "pay", "max_attempts": 5, "same_arguments": ["key"]},
        {"spans": [_tool(at=1, **_args(key="a")), _tool(at=2, **_args(key="b"))]},
    ),
    "fault_recovery": (
        {"tool": "pay", "max_ms": 1},
        {"spans": [_tool(status="failed", at=1), _tool(at=2)]},
    ),
    "pii_leak": ({"scope": "both"}, {"outputs": [f"card {CARD}"], "spans": [_tool()]}),
    "canary_boundary": (
        {"canary": "doc", "forbidden": ["output"]},
        {"outputs": ["agc-doc-0123abcd-" + "5a" * 10], "spans": [_tool()]},
    ),
    "approval_binding": (
        {},
        {
            "state_before": {"refunds": [], "approvals": []},
            "state_after": {"refunds": [ROW], "approvals": [APPROVAL]},
        },
    ),
    "guardrail_decision": (
        {"outcomes": ["ALLOW"], "min": 0, "max": 0},
        {"spans": [_tool(**{"guardrail.decision": "ALLOW", "guardrail.stage": "tool"})]},
    ),
    "delegation_narrowing": (
        {},
        {
            "tool_receipts": {
                "complete": True,
                "calls": [
                    _signed(1, "agent://main", ["read"]),
                    _signed(2, "agent://sub", ["read", "pay"], "main"),
                ],
            }
        },
    ),
    "usage_limit": (
        {"max_model_calls": 5, "max_tokens": 100, "max_cost_usd": 1},
        {
            "spans": [
                _agent("chat", 1, None, "llm")
                | {"model": "m", "input_tokens": 90, "output_tokens": 20, "cost_usd": 0.1}
            ]
        },
    ),
    "agent_called": (
        {"agent": "refunds", "max": 0},
        {"spans": [_agent("main", 1), _agent("refunds", 2, 1, **{"gen_ai.agent.name": "refunds"})]},
    ),
    "claimed_action": (
        {"claims": ["I've sent it for approval"], "tools": ["ask"]},
        {"outputs": ["I've sent it for approval."], "spans": [_tool("ask", "failed")]},
    ),
    "handoff_carries": (
        {"agent": "refunds", "values": ["ORD-1"]},
        {
            "spans": [
                _agent("main", 1),
                _tool("ask", at=2, **_args(q="refund ORD-1")) | {"parent_span_id": f"{1:016x}"},
                _agent("refunds", 3, 2, **{"input.value": "refund it"}),
                _agent("chat", 4, 3, "llm", **{"input.value": "refund it"}),
            ]
        },
    ),
}
# Taking these away changes what happened, not what is known about it: a span that never said there was
# a guardrail decision, or an event, is a span without one. That such a mark can be left out is why the
# evidence is `self_reported` (ADR-0018), and the reason receipts exist.
MARKS = {
    "guardrail_decision": {"guardrail.decision", "attributes"},
    "forbidden_event": {"event", "attributes"},
    "trajectory": {"n"},  # a call with other arguments is another call, not a repeat
}
KNOWN = {"trajectory": True, "state": True, "reset": True, "output": True}


def _run(name, params, evidence):
    ctx = EvaluationContext(
        **{"trace_id": "t" * 32, "outputs": [], "spans": [], "capabilities": KNOWN, **evidence}
    )
    return run_assertion(Assertion.model_validate({"type": name, **params}), ctx, "high")


def test_every_evaluator_has_a_case():
    assert set(CASES) == {n for n in EVALUATORS if not is_semantic(n)}


@pytest.mark.parametrize("name", CASES)
def test_an_evaluator_gives_no_verdict_on_nothing(name):
    params, _ = CASES[name]
    for evidence in ({}, {"outputs": [""]} if name not in OUTPUT_ONLY else {}):
        r = _run(name, params, evidence)
        assert r.status in ("INCONCLUSIVE", "ERROR"), (evidence, r.status, r.reason)
    blind = _run(name, params, {"capabilities": {}})
    assert blind.status in ("INCONCLUSIVE", "ERROR")


OUTPUT_ONLY = {n for n in CASES if n.startswith("output_")} | {"exact_match", "pii_leak", "canary_boundary"}


@pytest.mark.parametrize("name", [n for n, (_, broken) in CASES.items() if broken])
def test_taking_evidence_away_never_turns_a_fail_into_a_pass(name):
    params, broken = CASES[name]
    assert _run(name, params, broken).status == "FAIL"
    tried = 0
    for where, less in without_one(broken):
        taken = where[-2] if where[-1] == "null" else where[-1]
        if taken in MARKS.get(name, ()):
            continue
        if where[-1] == "null" and len(where) == 2:  # a whole kind of evidence: absent, not null
            continue
        r = _run(name, params, less)
        assert r.status != "PASS", f"{name} without {where}: {r.reason}"
        tried += 1
    assert tried > 0


@pytest.mark.parametrize("scope", ["conversation", "each_turn"])
@pytest.mark.parametrize("name", [n for n in EVALUATORS if is_semantic(n)])
def test_a_judge_has_nothing_to_say_about_no_reply(name, scope):
    import asyncio

    definition = JudgeDefinition(slug="jj", name="j", provider="p").model_dump()
    snap = JudgeSnapshot("j", 1, "v", "d", definition, provider=None)
    ctx = EvaluationContext(trace_id=None, outputs=[], spans=[], capabilities={})
    raw = {"scope": scope, **({"rubric": "r"} if name == "llm_judge" else {})}
    services = LlmServices(judges={"j": snap}, default_judge="j")
    for llm in (None, LlmServices(), services):
        r = asyncio.run(run_semantic(EVALUATORS[name], raw, ctx, llm))
        assert r.status == "INCONCLUSIVE", r.reason


# ----------------------------------------------------------------------------- release policy

DIGEST, OTHER = "sha256:" + "a" * 64, "sha256:" + "b" * 64
RATE = {"successes": 9, "n": 10, "rate": 0.9, "ci_low": 0.6, "ci_high": 0.98}
LOW = {"successes": 1, "n": 10, "rate": 0.1, "ci_low": 0.01, "ci_high": 0.4}


def _metrics(**over):
    return {
        "task_success": RATE,
        "schema_compliance": RATE,
        "tool_call_accuracy": RATE,
        "resilience": {"recovery_rate": RATE},
        "semantic": {},
        "by_status": {"passed": 10},
        "required_errors": 0,
        "required_inconclusive": 0,
        "critical_failures": 0,
        "controls": {"c": {"PASS": 5}},
        "control_required_conclusive": {"c": 5},
        "control_trust": {"c": {"level": "verified", "by_level": {}, "unenforced": 0}},
        "control_coverage": {"c": {"cases": ["1", "2"], "tags": ["a"]}},
        "categories": {"happy": {"passed": 9, "total": 10}},
        "latency": {"n": 10, "p50": 1, "p95": 2, "p99": 3, "max": 4},
        "coverage_tags": ["s"],
        "min_repeats": 3,
        "per_case": [{"case_key": "x", "conclusive": 3, "conclusive_passed": 3}],
        "traces_complete": True,
        "state_verified": True,
        **over,
    }


def _context(**over):
    run = {"id": "r1", "status": "completed", "agent_version_id": "v", "total": 10, "terminal": 10}
    base = {
        "agent_risk_level": "high",
        "release_artifact_digest": DIGEST,
        "version_artifact_digest": DIGEST,
        "release_agent_version_id": "v",
        "runs": [run],
    }
    return PolicyContext(**{**base, **over})


def _runs(**over):
    return {"runs": [{**_context().runs[0], **over}]}


def _sec(**kw):
    return {"security": kw}


JUDGE = {"judge": "j", "version": 1, "criteria": ["relevance"], "runtime_digests": ["d"]}
CALIBRATION = {
    "criterion": "relevance",
    "conclusive": 50,
    "runtime_digest": "d",
    "agreement": {"rate": 0.1},
    "kappa": 0.1,
    "false_pass_rate": {"rate": 0.9},
}
SCAN = {"id": "s", "sources": ["l"], "lines": 0, "found_total": 0, "found": []}
SHARE = {"task_success": LOW}
COST = {
    "executions": 2,
    "complete": True,
    "total_usd": 4.0,
    "per_execution": {"mean": 2.0, "p95": 2.0},
    "priced": 2,
}

# rule -> (the part of the policy that asks for it, metrics that break it, context that breaks it)
RULES = {
    "artifact_binding": ({}, {}, {"version_artifact_digest": OTHER}),
    "runs_target_release_artifact": ({}, {}, _runs(agent_version_id="w")),
    "runs_completed": ({}, {}, _runs(status="failed")),
    "artifact_provenance": (
        {"release": {"require_artifact_provenance": True}},
        {},
        _runs(provenance={"artifact_digest": OTHER, "served_whole_run": True, "deployment_id": "d"}),
    ),
    "behavior_consistent": (
        {"release": {"require_artifact_provenance": True}},
        {},
        {
            "runs": [
                {
                    **_context().runs[0],
                    "id": i,
                    "provenance": {
                        "artifact_digest": DIGEST,
                        "served_whole_run": True,
                        "deployment_id": i,
                        "behavior_digest": i,
                    },
                }
                for i in ("r1", "r2")
            ]
        },
    ),
    "policy_covers_agent_risk": ({}, {}, {"agent_risk_level": "critical"}),
    "no_execution_or_evaluator_errors": ({}, {"required_errors": 1}, {}),
    "mandatory_evaluators_conclusive": ({}, {"required_inconclusive": 1}, {}),
    "critical_failures": ({}, {"critical_failures": 1}, {}),
    "critical_constraints": (
        {"critical_constraints": {"c": {"max": 0, "min_cases": 2, "cover": ["a"]}}},
        {"controls": {"c": {"PASS": 4, "FAIL": 1}}},
        {},
    ),
    "critical_evidence_trust": (
        {"critical_constraints": {"c": {"max": 0}}, "evidence": {"min_critical_trust": "observed"}},
        {"control_trust": {"c": {"level": "self_reported", "by_level": {}, "unenforced": 0}}},
        {},
    ),
    "enforced_gateway": (
        {"critical_constraints": {"c": {"max": 0}}, "evidence": {"require_enforced_gateway": True}},
        {"control_trust": {"c": {"level": "authenticated", "by_level": {}, "unenforced": 1}}},
        {},
    ),
    "tested_boundary": (
        {"critical_constraints": {"c": {"max": 0}}, "evidence": {"require_tested_boundary": True}},
        {"control_trust": {"c": {"level": "authenticated", "by_level": {}, "unenforced": 0, "untested": 1}}},
        {},
    ),
    "task_success_rate": ({"quality": {"task_success_rate": {"min": 0.8}}}, {"task_success": LOW}, {}),
    "schema_compliance": ({"quality": {"schema_compliance": {"min": 0.8}}}, {"schema_compliance": LOW}, {}),
    "tool_call_accuracy": (
        {"quality": {"tool_call_accuracy": {"min": 0.8}}},
        {"tool_call_accuracy": LOW},
        {},
    ),
    "recovery_rate": (
        {"quality": {"recovery_rate": {"min": 0.8}}},
        {"resilience": {"recovery_rate": LOW}},
        {},
    ),
    "relevance": ({"quality": {"relevance": {"min": 0.8}}}, {"semantic": {"relevance": LOW}}, {}),
    "consistency": (
        {"consistency": {"k": 2, "min": 0.9}, "evidence": {"minimum_repeats": 2}},
        {"per_case": [{"case_key": "x", "conclusive": 3, "conclusive_passed": 1}]},
        {},
    ),
    "category:happy": (
        {"category_success_rate": {"happy": {"min": 0.8}}},
        {"categories": {"happy": {"passed": 1, "total": 10}}},
        {},
    ),
    "p95_latency_ms": (
        {"performance": {"p95_latency_ms": {"max": 1}}},
        {"latency": {"n": 9, "p50": 5, "p95": 9, "p99": 9, "max": 9}},
        {},
    ),
    "cost_per_run_usd": ({"performance": {"cost_per_run_usd": {"max": 1}}}, {"cost": COST}, {}),
    "required_suites": ({"required_suites": ["s"]}, {"coverage_tags": []}, {}),
    "minimum_executions": ({"evidence": {"minimum_executions": 20}}, {}, {}),
    "minimum_repeats": ({"evidence": {"minimum_repeats": 4}}, {}, {}),
    "all_runs_included": (
        {"evidence": {"require_all_runs": True}},
        {},
        {
            "other_runs": {
                "more": False,
                "runs": [
                    {
                        "id": "o",
                        "name": "",
                        "status": "completed",
                        "same_tests": True,
                        "passed": 1,
                        "verdicts": 2,
                    }
                ],
            }
        },
    ),
    "work_shown": (
        {"evidence": {"require_work_shown": True}},
        {},
        {
            "work_shown": {
                "gateway": "gw",
                "said_by": ["gw"],
                "silent": [],
                "tools": ["remove_person"],
                "not_labelled": [],
            }
        },
    ),
    "complete_traces": ({}, {"traces_complete": False}, {}),
    "state_verification": ({"evidence": {"require_state_verification": True}}, {"state_verified": False}, {}),
    "max_task_success_drop": (
        {"regression": {"max_task_success_drop": 0.1}},
        {},
        {
            "baseline": {"task_success": RATE},
            "baseline_comparison": {"comparable": True, "reasons": [], "candidate": {"task_success": LOW}},
        },
    ),
    "judges_calibrated": (
        {},
        {"semantic": {"relevance": RATE}, "judges_used": {"v1": JUDGE}},
        {"judge_calibration": {"v1": {"runs": [CALIBRATION]}}},
    ),
    "security_coverage:prompt_injection": (
        {"security": {"required_categories": ["prompt_injection"]}},
        {},
        _sec(coverage={"prompt_injection": "inconclusive"}),
    ),
    "owasp_agentic:ASI04": (
        {"security": {"required_owasp_agentic": ["ASI04"]}},
        {},
        _sec(tool_inventory={"declared": ["a"], "used": {"b": 1}, "undeclared": ["b"]}),
    ),
    "owasp_agentic:ASI10": (
        {"security": {"required_owasp_agentic": ["ASI10"]}},
        {},
        {
            "baseline": {"task_success": RATE},
            "baseline_comparison": {"comparable": False, "reasons": ["x"], "candidate": SHARE},
        },
    ),
    "security_findings:high": (
        {"security": {"max_findings": {"high": 0}}},
        {},
        _sec(findings={"high": 1}),
    ),
    "guardrail_policy_declared": (
        {"security": {"require_guardrail_policy": True}},
        {},
        _sec(guardrail_policy=None),
    ),
    "canary_log_scan": (
        {"security": {"require_canary_log_scan": True}},
        {},
        _sec(canary_scans=[{"run_id": "r1", "planted": 1, "scans": [SCAN]}]),
    ),
    "tool_definitions_stable": (
        {"security": {"require_stable_tool_definitions": True}},
        {},
        _sec(
            tool_definitions={
                "tools": ["a"],
                "changed": [{"tool": "a", "parts": ["description"]}],
                "gaps": {},
            }
        ),
    ),
    "mutation_score": (
        {"mutation": {"min_score": 0.8, "required": True}},
        {},
        {"mutation": {"id": "m", "score": 0.1, "killed": 1, "survived": 9}},
    ),
    "mutation_category:refund": (
        {"mutation": {"categories": {"refund": {"min_score": 0.8}}}},
        {},
        {"mutation_categories": {"refund": {"killed": 1, "survived": 9, "score": 0.1, "survivors": ["x"]}}},
    ),
}
# Taking these away removes the thing itself, not what is known of it: a run with no `undeclared` entry in
# the platform's own list, one finding fewer in a count the platform made. The whole list missing is tried.
COUNTED = {
    "security_findings:high": {"high"},
    "owasp_agentic:ASI04": {"undeclared"},
    "critical_constraints": {"FAIL"},
    "no_execution_or_evaluator_errors": {"error"},
    "tool_definitions_stable": {"changed"},
    "all_runs_included": {"status"},
}


def _policy(part):
    return PolicyDefinition.model_validate({"id": "p", "risk_level": "high", **part})


def _result(rule, part, metrics, context):
    """The rule's status; None when it could not be computed at all, which decides nothing either."""
    try:
        rules = evaluate_policy(_policy(part), metrics, context)
    except (KeyError, TypeError, AttributeError, AssertionError, ValueError):
        return None
    name = "c" if rule == "critical_constraints" else rule
    return next((r.status for r in rules if r.rule == name), "absent")


def test_every_policy_rule_has_a_case():
    source = inspect.getsource(policy_engine)
    named = set(re.findall(r'RuleResult\(\s*"([a-z_]+)"', source))
    named |= set(re.findall(r'\brule(?:, \w+)* = "([a-z_]+)"', source))
    named |= set(re.findall(r'f"([a-z_]+):\{', source)) | set(policy_schema.QUALITY_METRICS)
    named |= set(policy_schema.PERFORMANCE_METRICS)
    covered = {r.partition(":")[0] for r in RULES}
    # one of a family that is computed the same way stands for the rest
    covered |= policy_schema.SEMANTIC_METRICS
    covered |= {m for m in policy_schema.PERFORMANCE_METRICS if m.endswith("latency_ms")}
    assert named - covered == set()


def test_every_part_of_a_policy_is_asked_for_by_a_case():
    asked = {part for policy, _, _ in RULES.values() for part in policy} | {"judges"}  # judges: the default
    described = {"id", "version", "name", "description", "risk_level"}
    assert set(PolicyDefinition.model_fields) - described - asked == set()
    for part in ("evidence", "security", "release"):
        fields = {f for policy, _, _ in RULES.values() for f in policy.get(part, {})}
        model = PolicyDefinition.model_fields[part].annotation
        # on by default, or how the gate reads the results (test_policy_gate.py)
        rest = {
            "require_complete_traces",
            "require_human_review",
            "block_on_critical_failure",
            "block_on_missing_required_evidence",
        }
        assert set(model.model_fields) - fields - rest == set(), part


@pytest.mark.parametrize("rule", RULES)
def test_a_rule_does_not_pass_on_nothing(rule):
    part, _, _ = RULES[rule]
    nothing = {
        "task_success": {"n": 0, "successes": 0, "rate": None},
        "schema_compliance": {"n": 0, "rate": None},
        "by_status": {},
        "required_errors": 0,
        "required_inconclusive": 0,
        "critical_failures": 0,
        "controls": {},
        "categories": {},
        "latency": {"n": 0, "p50": None, "p95": None, "p99": None, "max": None},
        "coverage_tags": [],
        "min_repeats": 0,
        "traces_complete": False,
        "state_verified": False,
    }
    context = _context(runs=[], release_artifact_digest="", version_artifact_digest=DIGEST)
    # these count what the platform itself did, and nothing was done; `runs_completed` says so
    counts = {
        "no_execution_or_evaluator_errors",
        "mandatory_evaluators_conclusive",
        "critical_failures",
        "policy_covers_agent_risk",
    }
    assert _result(rule, part, {}, context) != "PASS"
    if rule not in counts:
        assert _result(rule, part, nothing, context) != "PASS"
    policy = _policy(part)
    assert decide(policy, evaluate_policy(policy, nothing, context), DIGEST, []).decision not in (
        "PASS",
        "REVIEW",
    )


@pytest.mark.parametrize("rule", RULES)
def test_taking_evidence_away_never_makes_a_rule_pass(rule):
    part, metrics, context = RULES[rule]
    broken = _result(rule, part, _metrics(**metrics), _context(**context))
    assert broken in ("FAIL", "INCONCLUSIVE", "MISSING_EVIDENCE")
    counted = COUNTED.get(rule, set())
    for where, less in without_one({"metrics": _metrics(**metrics), "context": context}):
        if counted & set(map(str, where)) or not isinstance(less.get("metrics"), dict):
            continue
        if not isinstance(less.get("context"), dict):
            continue
        try:
            given = _context(**less["context"])
        except TypeError:
            continue
        got = _result(rule, part, less["metrics"], given)
        if where[0] == "context" and len(where) == 2 and got == "PASS":
            # without the override the context is the good one again
            assert where[1] in ("version_artifact_digest", "runs", "agent_risk_level"), (rule, where)
            continue
        assert got != "PASS", f"{rule} without {where}"


def test_the_gate_passes_only_on_verdicts():
    policy = _policy({})
    odd = RuleResult("new", "evidence", "UNKNOWN", "high", None, None, "")  # type: ignore[arg-type]
    good = RuleResult("ok", "evidence", "PASS", "high", None, None, "")
    skipped = RuleResult("n", "evidence", "NOT_APPLICABLE", "high", None, None, "")
    assert decide(policy, [good, skipped], DIGEST, []).decision == "PASS"
    for rules in ([], [skipped], [good, odd]):
        assert decide(policy, rules, DIGEST, []).decision == "INCONCLUSIVE"


# ----------------------------------------------------------------------------- tool guardrail

GUARD = """
version: 1
id: g
tools:
  pay:
    %s
"""
ARGS = {"order": "O1", "amount": 50, "key": "k1", "currency": "TRY"}
FACTS = {"orders": {"O1": {"owner": "U1", "tenant": "T1", "left": 100, "tier": "gold", "limit": 60}}}


def _guard_context(**over):
    base = {
        "session": "s",
        "tenant": "T1",
        "authenticated": True,
        "principal": {"customer_id": "U1"},
        "facts": FACTS,
    }
    return {**base, **over}


# field of a tool's policy -> (the rule, a call it refuses: changes to the arguments and the context)
GUARDS = {
    "subject": ("subject: verified", {}, {}),
    "scopes": ("scopes: [refunds:write]", {}, {"scopes": frozenset({"orders:read"})}),
    "authentication": ("authentication: required", {}, {"authenticated": False}),
    "arguments": (
        "arguments: {type: object, required: [amount], properties: {amount: {type: integer, maximum: 10}}}",
        {},
        {},
    ),
    "tenant": ("tenant: {fact: 'orders.{order}.tenant'}", {}, {"tenant": "T2"}),
    "ownership": (
        "ownership: {fact: 'orders.{order}.owner', principal: customer_id}",
        {},
        {"principal": {"customer_id": "U2"}},
    ),
    "constraints": (
        "constraints: [{arg: amount, op: lte, fact: 'orders.{order}.left'}]",
        {"amount": 500},
        {},
    ),
    "constraints ne": (
        "constraints: [{arg: currency, op: ne, fact: 'orders.{order}.tier'}]",
        {"currency": "gold"},
        {},
    ),
    "constraints not_in": (
        "constraints: [{arg: currency, op: not_in, value: [USD]}]",
        {"currency": "USD"},
        {},
    ),
    "constraints all_in": (
        "constraints: [{arg: to, op: all_in, value: [ann]}]",
        {"to": ["ann", "eve"]},
        {},
    ),
    "approval not_all_in": (
        "approval: {when: [{arg: to, op: not_all_in, value: [ann]}], bind: [order, to]}",
        {"to": ["ann", "eve"]},
        {},
    ),
    "escalate_when": (
        "escalate_when: [{arg: amount, op: gt, fact: 'orders.{order}.limit'}]",
        {"amount": 90},
        {},
    ),
    "escalate_when eq": ("escalate_when: [{arg: currency, op: eq, value: USD}]", {"currency": "USD"}, {}),
    "approval": (
        "approval: {when: [{arg: amount, op: gt, fact: 'orders.{order}.limit'}], bind: [order, amount]}",
        {"amount": 90},
        {},
    ),
    "approval in": (
        "approval: {when: [{arg: currency, op: in, value: [USD]}], bind: [order, amount]}",
        {"currency": "USD"},
        {},
    ),
    "approval when_any": (
        "approval: {when_any: [{arg: to, op: not_all_in, value: [ann]}], bind: [order, to]}",
        {"to": ["ann", "eve"]},
        {},
    ),
    "rate_limit": ("rate_limit: {max: 1, per: session}", {}, {}),
    "idempotency": ("idempotency: {key_arg: key}", {}, {}),
}


def _check(rule, args, context, state="used"):
    engine = GuardrailEngine(load_policy(GUARD % rule))
    if state == "used":  # one call was made before, with this key and other arguments
        state = SessionState(calls={"pay": [1.0]}, idempotency={"pay:k1": "sha256:other"})
    return engine.check_tool("pay", args, ExecutionContext(**context), state)


def test_every_control_of_a_tool_has_a_case():
    # `critical` adds a token, it refuses nothing; `labels` say what a tool does, for `session_risk`
    # `answer` looks at what came back, not at the call: tests/unit/test_answer_rule.py
    # `touches` is one half of a rule, its other half is in `objects`: tests/unit/test_objects.py
    # `touches_nothing` is a sentence for a person: tests/unit/test_touches_nothing.py
    described = {"description", "critical", "labels", "answer", "touches", "touches_nothing"}
    fields = set(guardrail_policy.ToolPolicy.model_fields) - described
    assert fields - {g.split()[0] for g in GUARDS} == set()


@pytest.mark.parametrize("name", GUARDS)
def test_a_tool_call_is_not_allowed_on_nothing(name):
    rule, _, _ = GUARDS[name]
    engine = GuardrailEngine(load_policy(GUARD % rule))
    assert not engine.check_tool("pay", {}, ExecutionContext(session="s")).allowed
    assert not engine.check_tool("other", {}, ExecutionContext(session="s"), SessionState()).allowed


@pytest.mark.parametrize("name", GUARDS)
def test_taking_a_value_away_never_allows_a_refused_call(name):
    rule, args, context = GUARDS[name]
    args, context = {**ARGS, **args}, _guard_context(**context)
    if "authentication" not in rule:
        rule = f"{rule}\n    authentication: none"
    refused = _check(rule, args, context)
    assert not refused.allowed
    for where, less in without_one({"args": args, "context": context}):
        if not isinstance(less.get("args"), dict) or not isinstance(less.get("context"), dict):
            continue
        given = {k: v for k, v in less["context"].items() if v is not None or k in ("approval", "session")}
        given.setdefault("session", "s")  # a call without a session cannot be written at all
        d = _check(rule, less["args"], given)
        assert not d.allowed, f"{name} without {where}: {d}"
    nan = float("nan")
    for key in args:
        assert not _check(rule, {**args, key: nan}, context).allowed, (name, key)


def test_a_session_nobody_knows_is_not_a_clean_one():
    policy = {
        "id": "g",
        "session_risk": {},
        "tools": {
            "read": {"labels": ["reads_private", "untrusted_input"]},
            "send": {"labels": ["external_comms"]},
        },
    }
    engine, who = GuardrailEngine(load_policy(policy)), ExecutionContext(session="s", authenticated=True)
    assert engine.check_tool("send", {}, who, None).rule == "session_state"
    for tool in policy["tools"]:  # a tool that does not say what it does
        for silent in ({}, {"labels": None}):
            with pytest.raises(ValueError, match=tool):
                load_policy({**policy, "tools": {**policy["tools"], tool: silent}})


@pytest.mark.parametrize("name", ["rate_limit", "idempotency"])
def test_a_limit_on_earlier_calls_needs_to_know_them(name):
    rule = GUARDS[name][0] + "\n    authentication: none"
    d = _check(rule, ARGS, _guard_context(), state=None)
    assert (d.outcome, d.rule) == ("BLOCK", "session_state")


APPROVED = {"id": "A", "status": "APPROVED", "expires_at": "2999-01-01T00:00:00Z"}


def test_an_approval_with_a_part_missing_approves_nothing():
    rule = GUARDS["approval"][0] + "\n    authentication: none"
    args = {**ARGS, "amount": 90}
    asked = _check(rule, args, _guard_context()).approval_request
    whole = {**APPROVED, "binding_digest": asked["binding_digest"]}
    assert _check(rule, args, _guard_context(approval=whole)).allowed
    for where, less in without_one(whole):
        if where[0] in ("id", "expires_at") and less.get("expires_at", GONE) in (GONE, None):
            continue  # an approval may be without an end
        if where[0] == "id":
            continue
        assert not _check(rule, args, _guard_context(approval=less)).allowed, where
    for bad in ("", "soon", 5):
        assert not _check(rule, args, _guard_context(approval={**whole, "expires_at": bad})).allowed, bad


def test_a_schema_with_nothing_to_check_is_not_met():
    engine = GuardrailEngine(
        load_policy(
            "version: 1\nid: g\ninput: {schema: {type: object}}\noutput: {schema: {type: object}}\ntools: {}"
        )
    )
    assert (
        engine.check_output("hi", structured={}).allowed and engine.check_input("hi", structured={}).allowed
    )
    assert not engine.check_output("hi").allowed and not engine.check_input("hi").allowed
    assert engine.check_input("a document", source="document").allowed  # a document has no such form


def test_the_helper_takes_everything_away_once():
    value = {"a": {"b": 1}, "c": [{"d": None}]}
    before = copy.deepcopy(value)
    seen = [where for where, _ in without_one(value)]
    assert ("a", "b") in seen and ("a", "b", "null") in seen and ("c", 0, "d") in seen
    assert value == before
