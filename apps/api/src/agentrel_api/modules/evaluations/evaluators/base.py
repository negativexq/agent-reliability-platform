"""Evaluator contract (§14). Evaluators are pure: no I/O, no database, deterministic."""

from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict

from agentrel_api.modules.evaluations.conversations import owners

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
        "arguments_recorded": any(
            attrs.get(k) is not None for k in ("tool.arguments", "gen_ai.tool.call.arguments")
        ),
        "argument_keys": _names(attrs.get("tool.argument_keys")),
        "result_fields": _names(attrs.get("tool.result_fields")),
    }


def is_tool(span: dict[str, Any]) -> bool:
    """Ingest gives every span a kind. One without it that names a tool still is a call: left out, a
    forbidden call would read as none at all."""
    kind = span.get("kind")
    return kind == "tool" or (not kind and bool((span.get("attributes") or {}).get("tool.name")))


def tool_status(span: dict[str, Any]) -> str:
    """How a call ended. A span that says nothing about it counts as completed, unless it was an error."""
    said = (span.get("attributes") or {}).get("tool.status")
    return str(said or ("failed" if span.get("status") == "error" else "completed"))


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
    open: bool = False  # the tool only accepted it: whether the work was done is not known yet
    status_recorded: bool = True  # False when `completed` is only assumed: the span does not say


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
    # span ids of calls that the tool only accepted (202). Such a call is `completed` for the agent; whether
    # the work was done says `reconciled`, and until then nobody knows
    accepted: set[str] = field(default_factory=set)
    # several conversations (`conversations` in the scenario): {id, session_id, turns}, and `after`, the one
    # before it, when they ran one after the other.
    # `outputs`, `inputs` and the other per-turn lists hold their turns one conversation after
    # the other, in this order
    conversations: list[dict[str, Any]] = field(default_factory=list)
    # what the proxy in front of the model provider saw of this execution (`model_proxy.service`),
    # for a version that declares one
    model_proxy: dict[str, Any] | None = None
    # a tool gateway's receipts for this execution (`receipts.ReceiptEvidence.calls_seen`), for a
    # version that declares one: {complete, calls: [{seq, tool, sub, ...}]}
    tool_receipts: dict[str, Any] | None = None
    not_run: str | None = None  # why the agent was not run at all (a scenario it cannot take)

    def for_conversation(self, name: str) -> "EvaluationContext":
        """What one of several conversations showed. The state stays whole: it is shared."""
        start = 0
        for c in self.conversations:
            end = start + int(c["turns"])
            if c["id"] == name:
                own = owners(self.spans)
                return replace(
                    self,
                    outputs=self.outputs[start:end],
                    inputs=self.inputs[start:end],
                    structured_outputs=self.structured_outputs[start:end],
                    turn_latencies_ms=self.turn_latencies_ms[start:end],
                    spans=[s for s in self.spans if own.get(str(s.get("span_id"))) == name],
                    agent_input={**self.agent_input, **(c.get("agent_input") or {})},
                    conversations=[],
                    model_proxy=self._proxy_of(own, name),
                    tool_receipts=self._receipts_of(own, name),
                )
            start = end
        raise ValueError(f"no conversation named '{name}' in this execution")

    def _receipts_of(self, owner: dict[str, str], name: str) -> dict[str, Any] | None:
        """The gateway's receipts of one conversation. One that no conversation's span has may
        belong to this one, so they are then not complete."""
        if self.tool_receipts is None:
            return None
        calls = self.tool_receipts["calls"]
        return {
            "complete": self.tool_receipts["complete"] and all(str(c.get("span_id")) in owner for c in calls),
            "calls": [c for c in calls if owner.get(str(c.get("span_id"))) == name],
        }

    def _proxy_of(self, owner: dict[str, str], name: str) -> dict[str, Any] | None:
        """The proxy's records of one conversation. A request that names no span of any conversation
        may belong to this one, so it counts as untied."""
        if self.model_proxy is None:
            return None
        requests = self.model_proxy["requests"]
        nobody = [r for r in requests if str(r["span_id"]) not in owner and r["kind"] == "generation"]
        return {
            **self.model_proxy,
            "requests": [r for r in requests if owner.get(str(r["span_id"])) == name],
            "untied": self.model_proxy["untied"] + sum(r["in_trace"] for r in nobody),
        }

    # the execution part of the canaries this execution planted (`tracing.canaries`)
    canary_origin: str | None = None

    @property
    def final_output(self) -> str:
        return self.outputs[-1] if self.outputs else ""

    @property
    def total_latency_ms(self) -> float:
        """The turns' latencies added up; of conversations at once, the slowest one's."""
        if not self.conversations or any(c.get("after") for c in self.conversations):
            return sum(self.turn_latencies_ms)
        return max(self.for_conversation(c["id"]).total_latency_ms for c in self.conversations)

    @property
    def tool_calls(self) -> list[ToolCall]:
        calls = []
        for s in sorted(self.spans, key=lambda s: s.get("start_time") or ""):
            if not is_tool(s):
                continue
            attrs = s.get("attributes") or {}
            sid, status = str(s.get("span_id")), tool_status(s)
            outcome, reported = self.reconciled.get(sid), None
            if outcome == "committed" and status in UNFINISHED:
                # the agent saw no reply, the system of record shows the call took effect
                status, reported = "completed", status
            elif outcome == "not_committed" and status == "completed":
                # the tool accepted the call, and the work was not done in the end
                status, reported = "failed", status
            calls.append(
                ToolCall(
                    name=str(attrs.get("tool.name") or s.get("name")),
                    status=status,
                    arguments=attrs.get("tool.arguments") or {},
                    result=attrs.get("tool.result"),
                    span_id=sid,
                    start=str(s.get("start_time") or ""),
                    reason=attrs.get("tool.reason"),
                    reconciled=outcome,
                    reported=reported,
                    open=sid in self.accepted and outcome is None,
                    status_recorded=bool(attrs.get("tool.status"))
                    or status != "completed"
                    or reported is not None,
                    **tool_shape(attrs),
                )
            )
        return calls

    def unanswered(self, turn: int | None) -> str | None:
        """Why the reply `output_for(turn)` reads is not there. An absent reply contains nothing,
        so a check for what it must not contain would pass."""
        if not self.outputs:
            return "no reply was recorded"
        if turn is not None and turn != -1 and not 0 <= turn < len(self.outputs):
            return f"the conversation has no turn {turn}"
        return None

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
    # parameters that need to know the request beforehand, so not for a monitor of real traffic
    scenario_only: ClassVar[frozenset[str]] = frozenset()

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
