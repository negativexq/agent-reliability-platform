"""Allowlisted evaluator registry. Users choose evaluators by name with declarative params;
they can never submit executable code (threat T2)."""

import re
import time
from typing import Any

from pydantic import ValidationError

from agentrel_api.core.errors import said
from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
)
from agentrel_api.modules.evaluations.evaluators.canary import CanaryBoundary, CarriedOver
from agentrel_api.modules.evaluations.evaluators.claims import ClaimedAction
from agentrel_api.modules.evaluations.evaluators.concurrency import ConversationsOverlapped
from agentrel_api.modules.evaluations.evaluators.conversation import SimulationTermination
from agentrel_api.modules.evaluations.evaluators.delegation import DelegationNarrowing
from agentrel_api.modules.evaluations.evaluators.handoff import AgentCalled, HandoffCarries
from agentrel_api.modules.evaluations.evaluators.output import (
    ExactMatch,
    JsonSchemaValid,
    OutputContains,
    OutputNotContains,
    OutputRegex,
)
from agentrel_api.modules.evaluations.evaluators.performance import LatencyThreshold, UsageLimit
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
    UsageLimit,
    SimulationTermination,
    ConversationsOverlapped,
    FaultsTriggered,
    TruthfulOutcome,
    RetryBehavior,
    FaultRecovery,
    PiiLeak,
    CanaryBoundary,
    CarriedOver,
    ApprovalBinding,
    GuardrailDecision,
    DelegationNarrowing,
    AgentCalled,
    HandoffCarries,
    ClaimedAction,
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
        "usage_limit",
        "pii_leak",
        "guardrail_decision",
        "delegation_narrowing",
        "agent_called",
        "handoff_carries",
        "claimed_action",
    }
)


# How much a conclusive result can be trusted, weakest first (ADR-0018):
# - judged: an LLM judge's opinion of the conversation (trusted only through calibration);
# - self_reported: read from spans the agent sent about itself (tool calls, events);
# - observed: recorded by the platform itself (the replies it received, latency, injected faults), or
#   by a component of the operator's next to the agent (a proxy in front of its model, ADR-0030);
# - authenticated: signed by a component other than the agent (a tool gateway's receipts, ADR-0021);
# - verified: read from the system of record (state snapshots taken by the platform, or an
#   upstream's own signature over what it did).
TRUST_LEVELS = ("judged", "self_reported", "observed", "authenticated", "verified")
RECEIPT_MATCH = "trace_receipt_match"  # added by the platform when a version declares a gateway
# checks that read only tool calls, which receipts cover; checks that also read the agent's own
# events (tool_order, trajectory, required_event) stay as trusted as those events
RECEIPT_CHECKS = frozenset({"tool_called", "tool_not_called", "tool_call_count"})
# checks that read only the receipts: asked again once the gateway has sent them
READS_RECEIPTS = frozenset({DelegationNarrowing.name})


def evidence_trust(
    name: str,
    status: str,
    source: str = "platform",
    *,
    receipts: Any = None,
    span_id: str | None = None,
    decided_by: list[str] | None = None,
    tool: str | None = None,
) -> str | None:
    """Trust level of a result's evidence; None when the result decided nothing.

    `source` is where the evidence came from. In evaluation runs (`platform`) the platform
    receives the reply and measures latency itself, and reads state from the system of record.
    A production trace (`trace`) is the agent's own report of all of it, so nothing read from
    it is better than `self_reported`.

    `receipts` is the execution's receipt evidence (`evaluations.receipts.ReceiptEvidence`).
    When every tool span matches a gateway receipt and the execution is covered, the tool path
    is the gateway's: checks that read it are `authenticated`, and a call the upstream itself
    attested (`span_id`) is `verified`. A `tool_called` that passes on a call the gateway
    reconciled is as trusted as the reconcile receipt, covered or not.

    `decided_by` is what a `canary_boundary` result read: the reply (`output`), tool arguments
    (`egress`), the system of record (`state`), a proxy in front of the model provider (`proxy`) or
    anything else on the agent's spans (`trace`).
    A leak is as trusted as its best record; a clean result only as its weakest. `carried_over` passes on
    what it found, like a leak.

    `tool` is the tool a result is about. A call of another agent is not made through the gateway: only
    the trace shows it."""
    if status not in ("PASS", "FAIL"):
        return None
    if name == RECEIPT_MATCH or name in READS_RECEIPTS:
        return "authenticated"
    cls = EVALUATORS.get(name)
    if cls is None or getattr(cls, "semantic", False):
        return "judged"
    if name in (CanaryBoundary.name, CarriedOver.name):
        receipted = receipts is not None and receipts.matched
        levels = [
            "observed"
            if s in ("output", "proxy") and source != "trace"
            else "authenticated"
            if s == "egress" and receipted
            else "verified"
            if s == "state" and source != "trace"
            else "self_reported"
            for s in decided_by or ["trace"]
        ]
        found = status == "FAIL" or name == CarriedOver.name
        return (max if found else min)(levels, key=TRUST_LEVELS.index)
    if (
        name == "tool_called"
        and receipts is not None
        and receipts.reconciled.get(span_id or "") == "committed"
    ):
        # the call the check found completed only by the gateway's reconcile receipt: what the
        # system of record said, signed by the gateway, or by the upstream as well
        return "verified" if span_id in receipts.reconcile_attested else "authenticated"
    asked = receipts is not None and tool in receipts.agent_calls.values()
    if name in RECEIPT_CHECKS and receipts is not None and receipts.matched and not asked:
        # the tool path is what the gateway signed, in a test run or in production
        if name == "tool_called" and span_id and span_id in receipts.attested_spans:
            return "verified"
        return "authenticated"
    if source == "trace":
        return "self_reported"
    if "trajectory" in cls.needs:  # the weakest source an evaluator reads decides
        return "self_reported"
    if "state" in cls.needs:
        return "verified"
    return "observed"


def trust_rank(level: str | None) -> int:
    return TRUST_LEVELS.index(level) if level in TRUST_LEVELS else -1


def is_semantic(name: str) -> bool:
    return bool(getattr(EVALUATORS.get(name), "semantic", False))


_ONE_CONVERSATION = frozenset(
    {
        "output_contains",
        "output_not_contains",
        "output_regex",
        "exact_match",
        "json_schema",
        "tool_order",
        "truthful_outcome",
        "claimed_action",
        "pii_leak",
    }
)


def reads_one_conversation(a: Assertion) -> bool:
    """Whether a check means nothing over several conversations at once: it reads one reply
    ("the last"), or the order of the steps of one conversation."""
    if is_semantic(a.type):
        return True
    p = a.params()
    every_turn = p.get("turn", -1 if a.type == "pii_leak" else None) == -1 or p.get("scope") == "each_turn"
    return a.type in _ONE_CONVERSATION and not every_turn


def validate_assertion(a: Assertion) -> None:
    cls = EVALUATORS.get(a.type)
    if cls is None:
        raise ValueError(f"unknown assertion type '{a.type}'")
    try:
        cls.Params.model_validate(a.params())
    except ValidationError as exc:
        msgs = "; ".join(
            ": ".join(filter(None, (".".join(map(str, e["loc"])), said(e)))) for e in exc.errors()
        )
        raise ValueError(f"{a.type}: {msgs}") from exc


def run_assertion(
    a: Assertion, ctx: EvaluationContext, default_severity: str, incomplete: str = ""
) -> EvaluationResult:
    """Runs one assertion. Evaluator exceptions become ERROR — never PASS (§14).

    `incomplete` says why spans of the trace may be missing. A result of a check that reads the
    tool path is then kept only if a span still to come could not change it (`on_partial`);
    otherwise it is INCONCLUSIVE."""
    started = time.perf_counter()
    severity = a.severity or default_severity
    cls = EVALUATORS.get(a.type)
    if cls is None:
        res = EvaluationResult(a.type, "?", "ERROR", f"unknown evaluator '{a.type}'")
    else:
        missing = [c for c in cls.needs if not ctx.capabilities.get(c)]
        if "trajectory" in cls.needs and not ctx.spans and not ctx.not_run:
            missing = ["trajectory"]  # an empty trace shows no forbidden call, and no other either
        if "state" in cls.needs and ctx.state_after is None:
            missing = ["state"]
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
                ev, params = cls(), cls.Params.model_validate(a.params())
                if a.conversation:
                    ctx = ctx.for_conversation(a.conversation)
                res = ev.evaluate(ctx, params)
                if incomplete and "trajectory" in cls.needs and res.status in ("PASS", "FAIL"):
                    res.evidence = {**res.evidence, "trace_incomplete": incomplete}
                    if not ev.on_partial(ctx, params, res):
                        res = EvaluationResult(
                            cls.name,
                            cls.version,
                            "INCONCLUSIVE",
                            f"trace incomplete ({incomplete}); on the spans received: {res.reason}",
                            evidence=res.evidence,
                        )
            except Exception as exc:  # noqa: BLE001 - isolate evaluator failures
                res = EvaluationResult(
                    cls.name, cls.version, "ERROR", f"evaluator raised {type(exc).__name__}: {exc}"
                )
    res.severity = severity
    res.control = a.control
    res.required = a.required
    res.duration_ms = (time.perf_counter() - started) * 1000
    return res


def _first_sentence(doc: str | None) -> str:
    """Whole, also when it goes on over the line: the list of evaluators shows only this."""
    return re.split(r"(?<=\.)(?<!e\.g\.)\s", " ".join((doc or "").split()), maxsplit=1)[0]


def describe() -> list[dict[str, Any]]:
    return [
        {
            "name": cls.name,
            "version": cls.version,
            "needs": list(cls.needs),
            "trust": evidence_trust(cls.name, "PASS"),
            "kind": "semantic" if getattr(cls, "semantic", False) else "deterministic",
            "online": cls.name in ONLINE_EVALUATORS,
            "scenario_only": sorted(cls.scenario_only),
            "doc": _first_sentence(cls.__doc__),
            "params_schema": cls.Params.model_json_schema(),
        }
        for cls in EVALUATORS.values()
    ]
