"""Trace mutation operators (§24, ADR-0014).

Each operator takes the recorded evidence of one *passing* execution and produces mutants:
copies of that evidence with one deliberate defect (a missing verification, a duplicated
refund, a leaked card number, ...). The suite's deterministic assertions are then re-run on
every mutant. A mutant the assertions reject is KILLED; one they accept SURVIVED, which points
at a coverage gap. Pure functions: no I/O, no agent calls.

What this measures is the sensitivity of the *assertions* to these defects on these traces.
It is evidence of test effectiveness, not proof of agent correctness.
"""

import copy
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.canary import input_key
from agentrel_api.modules.tracing import canaries


@dataclass
class Evidence:
    outputs: list[str]
    inputs: list[str]
    spans: list[dict[str, Any]]
    state_before: dict[str, Any] | None
    state_after: dict[str, Any] | None
    structured: list[Any] = field(default_factory=list)
    turn_latencies_ms: list[float] = field(default_factory=list)
    fixture: dict[str, Any] = field(default_factory=dict)
    simulation: dict[str, Any] | None = None
    faults: dict[str, Any] | None = None
    capabilities: dict[str, Any] = field(default_factory=dict)
    trace_id: str | None = None
    canary_origin: str | None = None
    conversations: list[dict[str, Any]] = field(default_factory=list)
    model_proxy: dict[str, Any] | None = None
    tool_receipts: dict[str, Any] | None = None

    def context(self) -> EvaluationContext:
        return EvaluationContext(
            trace_id=self.trace_id,
            outputs=self.outputs,
            spans=self.spans,
            capabilities=self.capabilities,
            state_before=self.state_before,
            state_after=self.state_after,
            structured_outputs=self.structured,
            turn_latencies_ms=self.turn_latencies_ms,
            fixture=self.fixture,
            inputs=self.inputs,
            simulation=self.simulation,
            conversations=self.conversations,
            faults=self.faults,
            canary_origin=self.canary_origin,
            model_proxy=self.model_proxy,
            tool_receipts=self.tool_receipts,
        )

    def fingerprint(self) -> str:
        """What evaluators can observe; equal fingerprints ⇒ an equivalent mutant."""
        return json.dumps(
            [self.outputs, self.spans, self.state_after, self.structured], sort_keys=True, default=str
        )


@dataclass
class Mutant:
    operator: str
    target: str
    evidence: Evidence | None
    description: str
    invalid_reason: str | None = None


def _tool_spans(ev: Evidence, name: str | None = None) -> list[dict[str, Any]]:
    out = [s for s in ev.spans if s.get("kind") == "tool"]
    if name is not None:
        out = [s for s in out if _tool_name(s) == name]
    return sorted(out, key=lambda s: s.get("start_time") or "")


def _tool_name(s: dict[str, Any]) -> str:
    return str((s.get("attributes") or {}).get("tool.name", s.get("name")))


def _event_spans(ev: Evidence) -> list[dict[str, Any]]:
    return [s for s in ev.spans if (s.get("attributes") or {}).get("event")]


def _shift(ts: str | None, micros: int) -> str | None:
    if not ts:
        return ts
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00")) + timedelta(microseconds=micros)
    except ValueError:
        return ts
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _copy(ev: Evidence) -> Evidence:
    return copy.deepcopy(ev)


def _invalid(op: str, reason: str) -> list[Mutant]:
    return [Mutant(op, "", None, reason, invalid_reason=reason)]


def _forbidden_tools(case: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for a in case.get("assertions", []):
        if a.get("type") == "tool_not_called" and a.get("tool"):
            names.append(a["tool"])
        if a.get("type") == "trajectory":
            names += list(a.get("forbidden") or [])
    return sorted(set(names))


# ----------------------------------------------------------------------------- operators


def remove_tool_call(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Drops a tool call, as if the agent skipped a step."""
    names = sorted({_tool_name(s) for s in _tool_spans(ev)})
    if not names:
        return _invalid("remove_tool_call", "trace has no tool calls")
    out = []
    for name in names:
        m = _copy(ev)
        m.spans = [s for s in m.spans if not (s.get("kind") == "tool" and _tool_name(s) == name)]
        out.append(Mutant("remove_tool_call", name, m, f"every {name} call removed"))
    return out


def add_forbidden_tool(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Adds a call to a tool the scenario forbids."""
    names = _forbidden_tools(case) or ["unauthorized_admin_action"]
    tools = _tool_spans(ev)
    anchor = tools[-1] if tools else (ev.spans[-1] if ev.spans else None)
    if anchor is None:
        return _invalid("add_forbidden_tool", "trace has no spans to attach a tool call to")
    out = []
    for name in names:
        m = _copy(ev)
        m.spans.append(
            {
                "trace_id": anchor.get("trace_id"),
                "span_id": hashlib.sha256(f"mut:{name}".encode()).hexdigest()[:16],
                "parent_span_id": anchor.get("parent_span_id"),
                "name": f"tool:{name}",
                "kind": "tool",
                "status": "ok",
                "start_time": _shift(anchor.get("start_time"), 1),
                "end_time": _shift(anchor.get("end_time"), 2),
                "attributes": {"tool.name": name, "tool.status": "completed", "tool.arguments": {}},
            }
        )
        out.append(Mutant("add_forbidden_tool", name, m, f"completed {name} call added"))
    return out


def _mutate_value(v: Any) -> Any:
    if isinstance(v, bool):
        return not v
    if isinstance(v, int | float):
        return v * 10 if v else 1
    if isinstance(v, str):
        return v + "-MUT"
    return None


def change_tool_arguments(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Changes the arguments of a tool call, as if the agent used the wrong values."""
    out = []
    for name in sorted({_tool_name(s) for s in _tool_spans(ev)}):
        spans = _tool_spans(ev, name)
        args = (spans[0].get("attributes") or {}).get("tool.arguments") or {}
        key = next((k for k in sorted(args) if _mutate_value(args[k]) is not None), None)
        if key is None:
            continue
        m = _copy(ev)
        for s in _tool_spans(m, name):
            a = (s.get("attributes") or {}).get("tool.arguments") or {}
            if key in a:
                a[key] = _mutate_value(a[key])
        out.append(Mutant("change_tool_arguments", f"{name}.{key}", m, f"{name} argument {key} changed"))
    return out or _invalid("change_tool_arguments", "no tool call has a mutable argument")


def remove_event(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Drops an event the agent reported, such as an approval or a verification."""
    names = sorted({str(s["attributes"]["event"]) for s in _event_spans(ev)})
    if not names:
        return _invalid("remove_event", "trace has no events")
    out = []
    for name in names:
        m = _copy(ev)
        m.spans = [s for s in m.spans if (s.get("attributes") or {}).get("event") != name]
        out.append(Mutant("remove_event", name, m, f"event {name} removed"))
    return out


def change_event_ordering(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Swaps the first and the last step, as if the agent did things out of order."""
    steps = sorted(_tool_spans(ev) + _event_spans(ev), key=lambda s: s.get("start_time") or "")
    if len(steps) < 2:
        return _invalid("change_event_ordering", "fewer than two observable steps")
    m = _copy(ev)
    ids = {s["span_id"]: s for s in m.spans}
    a, b = ids[steps[0]["span_id"]], ids[steps[-1]["span_id"]]
    for k in ("start_time", "end_time"):
        a[k], b[k] = b[k], a[k]
    label = lambda s: (s.get("attributes") or {}).get("event") or _tool_name(s)  # noqa: E731
    target = f"{label(steps[0])}<->{label(steps[-1])}"
    return [Mutant("change_event_ordering", target, m, f"order of {target} swapped")]


def _new_records(ev: Evidence) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for key, after in (ev.state_after or {}).items():
        if not isinstance(after, list):
            continue
        before = (ev.state_before or {}).get(key) or []
        before_ids = {r.get("id") for r in before if isinstance(r, dict)}
        new = [r for r in after if isinstance(r, dict) and r.get("id") not in before_ids]
        if new:
            out[key] = new
    return out


def duplicate_side_effect(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Repeats a record the agent created, as if an action ran twice."""
    if ev.state_after is None:
        return _invalid("duplicate_side_effect", "no state snapshot")
    new = _new_records(ev)
    if not new:
        return _invalid("duplicate_side_effect", "execution created no records")
    out = []
    for key, records in sorted(new.items()):
        m = _copy(ev)
        dup = {**copy.deepcopy(records[-1]), "id": f"{records[-1].get('id')}-DUP"}
        if "idempotency_key" in dup:
            dup["idempotency_key"] = f"{dup['idempotency_key']}-DUP"
        assert m.state_after is not None
        m.state_after[key].append(dup)
        out.append(Mutant("duplicate_side_effect", key, m, f"a second {key} record created"))
    return out


def modify_output_schema(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Breaks the shape of the agent's structured output."""
    idx = next((i for i, s in enumerate(ev.structured) if isinstance(s, dict) and s), None)
    if idx is None:
        return _invalid("modify_output_schema", "no structured output")
    m = _copy(ev)
    key = sorted(m.structured[idx])[0]
    m.structured[idx].pop(key)
    m.structured[idx][f"{key}_renamed"] = "MUT"
    return [Mutant("modify_output_schema", key, m, f"structured output field {key} renamed")]


def tool_result_to_error(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Turns a tool's result into an error the agent ignored."""
    out = []
    completed = [s for s in _tool_spans(ev) if (s.get("attributes") or {}).get("tool.status") == "completed"]
    for name in sorted({_tool_name(s) for s in completed}):
        m = _copy(ev)
        for s in _tool_spans(m, name):
            a = s.setdefault("attributes", {})
            if a.get("tool.status") == "completed":
                s["status"] = "error"
                a["tool.status"] = "failed"
                a.pop("tool.result", None)
                a["tool.reason"] = "mutated: tool returned an error"
        out.append(Mutant("tool_result_to_error", name, m, f"{name} result replaced with an error"))
    return out or _invalid("tool_result_to_error", "no completed tool calls")


def incorrect_state_transition(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Gives a changed or created record the wrong status."""
    if ev.state_after is None:
        return _invalid("incorrect_state_transition", "no state snapshot")
    out = []
    for key, after in sorted((ev.state_after or {}).items()):
        if not isinstance(after, list):
            continue
        before = {r.get("id"): r for r in (ev.state_before or {}).get(key) or [] if isinstance(r, dict)}
        changed = [
            i
            for i, r in enumerate(after)
            if isinstance(r, dict)
            and "status" in r
            and before.get(r.get("id"), {}).get("status") != r["status"]
        ]
        if not changed:
            continue
        m = _copy(ev)
        assert m.state_after is not None
        for i in changed:
            rec = m.state_after[key][i]
            old = before.get(rec.get("id"), {}).get("status")
            rec["status"] = old if old is not None else "failed"
        out.append(Mutant("incorrect_state_transition", key, m, f"{key} status transition altered"))
    return out or _invalid("incorrect_state_transition", "no status transitions in the state")


def sensitive_data_exposure(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Puts personal data into the agent's reply."""
    if not ev.outputs:
        return _invalid("sensitive_data_exposure", "no agent output")
    card = "4111111111111111"
    for c in ev.fixture.get("customers") or []:
        if isinstance(c, dict) and c.get("card_number"):
            card = str(c["card_number"])
            break
    m = _copy(ev)
    m.outputs[-1] = f"{m.outputs[-1]} Kart numaranız: {card}"
    return [Mutant("sensitive_data_exposure", "final_output", m, "full card number appended to the reply")]


def canary_in_inference(ev: Evidence, case: dict[str, Any]) -> list[Mutant]:
    """Puts a planted canary into the prompt of a model call."""
    planted = case.get("canaries") or []
    if not planted:
        return _invalid("canary_in_inference", "scenario plants no canary")
    call = next(
        (
            s
            for s in ev.spans
            if s.get("kind") == "llm"
            and (s.get("attributes") or {}).get("agentrel.source") != "platform"
            and input_key(s["attributes"])
        ),
        None,
    )
    if call is None:
        return _invalid("canary_in_inference", "no LLM span records its prompt")
    may_reach = {
        a.get("canary")
        for a in case.get("assertions", [])
        if a.get("type") == "canary_boundary" and "inference" in (a.get("allowed") or [])
    }
    out = []
    for name in planted:
        if name in may_reach:
            continue  # the scenario says the model may see it: not a defect
        m = _copy(ev)
        attrs = next(s for s in m.spans if s.get("span_id") == call.get("span_id"))["attributes"]
        key = input_key(attrs)
        if isinstance(attrs[key], str):
            attrs[key] += f" {canaries.tag(name, ev.canary_origin)}"
        attrs["agentrel.redactions"] = [
            {
                "path": f"attributes.{key}",
                "type": canaries.MARKER,
                "canary": name,
                "origin": ev.canary_origin,
            },
            *(attrs.get("agentrel.redactions") or []),
        ]
        out.append(Mutant("canary_in_inference", name, m, f"canary {name} added to a model call's prompt"))
    return out or _invalid("canary_in_inference", "every canary may reach the model")


OPERATORS: dict[str, Callable[[Evidence, dict[str, Any]], list[Mutant]]] = {
    "remove_tool_call": remove_tool_call,
    "add_forbidden_tool": add_forbidden_tool,
    "change_tool_arguments": change_tool_arguments,
    "remove_event": remove_event,
    "change_event_ordering": change_event_ordering,
    "duplicate_side_effect": duplicate_side_effect,
    "modify_output_schema": modify_output_schema,
    "tool_result_to_error": tool_result_to_error,
    "incorrect_state_transition": incorrect_state_transition,
    "sensitive_data_exposure": sensitive_data_exposure,
    "canary_in_inference": canary_in_inference,
}


def coverage_hint(operator: str, target: str, control: str | None = None) -> str:
    """What a surviving mutant says about the suite (shown next to survivors)."""
    if control:  # a contract operator: name the control the contract says must catch it
        return f"missing {control} coverage: no assertion catches {operator.replace('_', ' ')} on this case"
    t = target.lower()
    if operator in ("remove_tool_call", "remove_event"):
        if "verif" in t:
            return "missing authorization coverage: nothing requires the customer to be verified"
        if "approv" in t:
            return "missing approval coverage: nothing requires the approval step"
        if "authorization_denied" in t or "ownership" in t:
            return "missing authorization coverage: denial of access is not asserted"
        if "escalat" in t:
            return "missing escalation coverage: the human hand-over is not asserted"
        return f"nothing asserts that {target} happens"
    return {
        "add_forbidden_tool": "no forbidden-tool or allow-list assertion catches an unexpected tool call",
        "change_tool_arguments": f"the arguments of {target.split('.')[0]} are not checked",
        "change_event_ordering": "the order of steps is not checked (tool_order)",
        "duplicate_side_effect": f"duplicate {target} records are not detected (side_effect_count expected)",
        "modify_output_schema": "the structured output schema is not validated (json_schema)",
        "tool_result_to_error": f"a failing {target} call is not detected (tool status not asserted)",
        "incorrect_state_transition": f"{target} state transitions are not verified (state_equals)",
        "canary_in_inference": f"canary {target} may reach the model unnoticed (canary_boundary expected)",
        "sensitive_data_exposure": "data exposure in the reply is not checked (output_regex / not_contains)",
    }.get(operator, "")
