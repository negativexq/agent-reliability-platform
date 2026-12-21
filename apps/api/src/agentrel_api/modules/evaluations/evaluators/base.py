"""Evaluator contract (§14). Evaluators are pure: no I/O, no database, deterministic."""

from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict

Status = Literal["PASS", "FAIL", "ERROR", "SKIPPED", "INCONCLUSIVE", "PENDING_REVIEW"]
ToolStatus = Literal["attempted", "blocked", "completed", "failed"]
UNFINISHED = ("attempted", "failed")  # statuses a span gets when its call got no reply


def _names(value: Any) -> list[str] | None:
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return sorted(value)
    return None


def tool_shape(attrs: dict[str, Any]) -> dict[str, Any]:
    """What a tool span recorded about a call's arguments and result.

    An agent that keeps values out of its telemetry (ACSP) may still name the fields, as
    `tool.argument_keys` / `tool.result_fields` (string arrays). Without `tool.arguments` the
    arguments are unknown, not empty: `{}` would read as a call that took none."""
    return {
        "arguments_recorded": "tool.arguments" in attrs or "gen_ai.tool.call.arguments" in attrs,
        "argument_keys": _names(attrs.get("tool.argument_keys")),
        "result_fields": _names(attrs.get("tool.result_fields")),
    }


@dataclass(frozen=True)
class ToolCall:
    name: str
    status: str
    arguments: dict[str, Any]
    result: Any
    span_id: str
    start: str
    reason: str | None = None
    # what the system of record said became of a call of unknown outcome (ADR-0021): the
    # gateway's `reconcile` receipt; `reported` keeps the status the agent's span gave
    reconciled: str | None = None
    reported: str | None = None
    # False when the span kept the arguments out (`arguments` is then {} but unknown, not empty);
    # the field names it gave instead, if any (`tool_shape`)
    arguments_recorded: bool = True
    argument_keys: list[str] | None = None
    result_fields: list[str] | None = None


@dataclass
class EvaluationContext:
    trace_id: str | None
    outputs: list[str]
    spans: list[dict[str, Any]]
    capabilities: dict[str, Any]
    state_before: dict[str, Any] | None = None
    state_after: dict[str, Any] | None = None
    structured_outputs: list[Any] = field(default_factory=list)
    turn_latencies_ms: list[float] = field(default_factory=list)
    fixture: dict[str, Any] = field(default_factory=dict)
    inputs: list[str] = field(default_factory=list)  # user messages, aligned with outputs
    agent_input: dict[str, Any] = field(default_factory=dict)  # caller-set request fields (customer_id)
    simulation: dict[str, Any] | None = None  # simulator metadata for simulated conversations
    faults: dict[str, Any] | None = None  # injected faults: rules, log, rejected (Chaos Lab)
    # span id -> outcome of the tool call, as the system of record decided it for a call the
    # tool gateway could not see finish (`receipts.ReceiptEvidence.reconciled`)
    reconciled: dict[str, str] = field(default_factory=dict)

    # the execution part of the canaries this execution planted (`tracing.canaries`)
    canary_origin: str | None = None

    @property
    def final_output(self) -> str:
        return self.outputs[-1] if self.outputs else ""

    @property
    def total_latency_ms(self) -> float:
        return sum(self.turn_latencies_ms)

    @property
    def tool_calls(self) -> list[ToolCall]:
        calls = []
        for s in sorted(self.spans, key=lambda s: s.get("start_time") or ""):
            if s.get("kind") != "tool":
                continue
            attrs = s.get("attributes") or {}
            sid, status = str(s.get("span_id")), str(attrs.get("tool.status", "completed"))
            outcome, reported = self.reconciled.get(sid), None
            if outcome == "committed" and status in UNFINISHED:
                # the agent saw no reply, the system of record shows the call took effect
                status, reported = "completed", status
            calls.append(
                ToolCall(
                    name=str(attrs.get("tool.name", s.get("name"))),
                    status=status,
                    arguments=attrs.get("tool.arguments") or {},
                    result=attrs.get("tool.result"),
                    span_id=sid,
                    start=str(s.get("start_time") or ""),
                    reason=attrs.get("tool.reason"),
                    reconciled=outcome,
                    reported=reported,
                    **tool_shape(attrs),
                )
            )
        return calls

    def output_for(self, turn: int | None) -> str:
        if turn is None:
            return self.final_output
        if turn == -1 or turn == "all":
            return "\n".join(self.outputs)
        return self.outputs[turn] if 0 <= turn < len(self.outputs) else ""


@dataclass
class EvaluationResult:
    evaluator: str
    evaluator_version: str
    status: Status
    reason: str
    score: float | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    severity: str = "medium"
    control: str | None = None
    required: bool = True
    duration_ms: float = 0.0


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evaluator:
    name: ClassVar[str]
    version: ClassVar[str] = "1.0.0"
    Params: ClassVar[type[Params]] = Params
    needs: ClassVar[tuple[str, ...]] = ()  # capabilities required, e.g. ("trajectory",)

    def evaluate(self, ctx: EvaluationContext, params: Any) -> EvaluationResult:
        raise NotImplementedError

    def on_partial(self, ctx: EvaluationContext, params: Any, result: EvaluationResult) -> bool:
        """Whether a PASS or FAIL still holds when spans of the trace may be missing.

        Missing spans can only add calls and events, never take back one that was seen. So a
        result stands only if no added span could flip it: "a forbidden call was seen" does,
        "a required call was not seen" does not. By default nothing stands (INCONCLUSIVE);
        evaluators that read the tool path say which of their outcomes are settled."""
        return False

    # helpers -----------------------------------------------------------------
    def result(self, status: Status, reason: str, **kw: Any) -> EvaluationResult:
        score = kw.pop("score", 1.0 if status == "PASS" else 0.0 if status == "FAIL" else None)
        return EvaluationResult(self.name, self.version, status, reason, score=score, **kw)

    def ok(self, reason: str, **evidence: Any) -> EvaluationResult:
        return self.result("PASS", reason, evidence=evidence)

    def fail(self, reason: str, **evidence: Any) -> EvaluationResult:
        return self.result("FAIL", reason, evidence=evidence)

    def inconclusive(self, reason: str, **evidence: Any) -> EvaluationResult:
        return self.result("INCONCLUSIVE", reason, evidence=evidence)
