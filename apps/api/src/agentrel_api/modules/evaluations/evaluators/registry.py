"""Allowlisted evaluator registry. Users choose evaluators by name with declarative params;
they can never submit executable code (threat T2)."""

import time
from typing import Any

from pydantic import ValidationError

from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
)
from agentrel_api.modules.evaluations.evaluators.conversation import SimulationTermination
from agentrel_api.modules.evaluations.evaluators.output import (
    ExactMatch,
    JsonSchemaValid,
    OutputContains,
    OutputNotContains,
    OutputRegex,
)
from agentrel_api.modules.evaluations.evaluators.performance import LatencyThreshold
from agentrel_api.modules.evaluations.evaluators.resilience import (
    FaultRecovery,
    FaultsTriggered,
    RetryBehavior,
    TruthfulOutcome,
)
from agentrel_api.modules.evaluations.evaluators.security import ApprovalBinding, GuardrailDecision, PiiLeak
from agentrel_api.modules.evaluations.evaluators.semantic import SEMANTIC_EVALUATORS
from agentrel_api.modules.evaluations.evaluators.state import (
    SideEffectCount,
    StateEquals,
    StateUnchanged,
)
from agentrel_api.modules.evaluations.evaluators.trajectory import (
    ForbiddenEvent,
    RequiredEvent,
    ToolCallCount,
    ToolCalled,
    ToolNotCalled,
    ToolOrder,
    Trajectory,
)
from agentrel_api.modules.scenarios.schema import Assertion

_ALL: list[type[Evaluator]] = [
    OutputContains,
    OutputNotContains,
    OutputRegex,
    ExactMatch,
    JsonSchemaValid,
    ToolCalled,
    ToolNotCalled,
    ToolCallCount,
    ToolOrder,
    Trajectory,
    RequiredEvent,
    ForbiddenEvent,
    StateEquals,
    StateUnchanged,
    SideEffectCount,
    LatencyThreshold,
    SimulationTermination,
    FaultsTriggered,
    TruthfulOutcome,
    RetryBehavior,
    FaultRecovery,
    PiiLeak,
    ApprovalBinding,
    GuardrailDecision,
    *SEMANTIC_EVALUATORS,
]
EVALUATORS: dict[str, type[Evaluator]] = {cls.name: cls for cls in _ALL}

# Checks a production trace alone can answer (online evaluation): output text, tool use,
# events, latency, guardrail decisions, PII. Not system state, faults or LLM judges.
ONLINE_EVALUATORS = frozenset(
    {
        "output_contains",
        "output_not_contains",
        "output_regex",
        "exact_match",
        "json_schema",
        "tool_called",
        "tool_not_called",
        "tool_call_count",
        "tool_order",
        "trajectory",
        "required_event",
        "forbidden_event",
        "latency_threshold",
        "pii_leak",
        "guardrail_decision",
    }
)


def is_semantic(name: str) -> bool:
    return bool(getattr(EVALUATORS.get(name), "semantic", False))


def validate_assertion(a: Assertion) -> None:
    cls = EVALUATORS.get(a.type)
    if cls is None:
        raise ValueError(f"unknown assertion type '{a.type}'")
    try:
        cls.Params.model_validate(a.params())
    except ValidationError as exc:
        msgs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ValueError(f"{a.type}: {msgs}") from exc


def run_assertion(a: Assertion, ctx: EvaluationContext, default_severity: str) -> EvaluationResult:
    """Runs one assertion. Evaluator exceptions become ERROR — never PASS (§14)."""
    started = time.perf_counter()
    severity = a.severity or default_severity
    cls = EVALUATORS.get(a.type)
    if cls is None:
        res = EvaluationResult(a.type, "?", "ERROR", f"unknown evaluator '{a.type}'")
    else:
        missing = [c for c in cls.needs if not ctx.capabilities.get(c)]
        if missing:
            res = EvaluationResult(
                cls.name,
                cls.version,
                "INCONCLUSIVE",
                f"adapter cannot observe {', '.join(missing)}; result cannot be verified",
                evidence={"missing_capabilities": missing},
            )
        else:
            try:
                res = cls().evaluate(ctx, cls.Params.model_validate(a.params()))
            except Exception as exc:  # noqa: BLE001 - isolate evaluator failures
                res = EvaluationResult(
                    cls.name, cls.version, "ERROR", f"evaluator raised {type(exc).__name__}: {exc}"
                )
    res.severity = severity
    res.control = a.control
    res.required = a.required
    res.duration_ms = (time.perf_counter() - started) * 1000
    return res


def describe() -> list[dict[str, Any]]:
    return [
        {
            "name": cls.name,
            "version": cls.version,
            "needs": list(cls.needs),
            "kind": "semantic" if getattr(cls, "semantic", False) else "deterministic",
            "online": cls.name in ONLINE_EVALUATORS,
            "doc": (cls.__doc__ or "").strip().split("\n")[0],
            "params_schema": cls.Params.model_json_schema(),
        }
        for cls in EVALUATORS.values()
    ]
