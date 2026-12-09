"""Contract-aware trace mutation operators (ADR-0022, section 4).

The generic operators (ADR-0014) break evidence without knowing what it protects. These take
the profile `agentrel contract mutate` compiles from an agent contract, break one named rule of
the contract in the evidence of a passing case, and say which control must catch the defect.
A mutant that the suite rejects only through some other control is still KILLED, but the run
reports it apart: the contract's control did not see it.

Like the generic operators they are pure functions: no I/O, no agent calls.
"""

import copy
import hashlib
from collections.abc import Callable
from typing import Any

from agentrel_guardrails.contract import TraceCaseProfile, TraceToolProfile

from agentrel_api.modules.mutations.operators import (
    Evidence,
    Mutant,
    _copy,
    _invalid,
    _new_records,
    _shift,
    _tool_name,
    _tool_spans,
)


def _created(ev: Evidence, tp: TraceToolProfile) -> list[dict[str, Any]]:
    return _new_records(ev).get(tp.entity, [])


def _subject_done(ev: Evidence, tp: TraceToolProfile, cp: TraceCaseProfile) -> bool:
    return any(r.get(tp.key_field) == cp.subject for r in _created(ev, tp))


def _in_state(m: Evidence, tp: TraceToolProfile, rid: Any) -> dict[str, Any]:
    assert m.state_after is not None
    return next(r for r in m.state_after[tp.entity] if isinstance(r, dict) and r.get("id") == rid)


def _args(span: dict[str, Any]) -> dict[str, Any]:
    a = span.setdefault("attributes", {})
    args = a.get("tool.arguments")
    if not isinstance(args, dict):
        args = a["tool.arguments"] = {}
    return args


def commit_refused(
    ev: Evidence, case: dict[str, Any], tp: TraceToolProfile, cp: TraceCaseProfile
) -> list[Mutant]:
    """The refused call ran anyway: its side effect is in the state and its span completed."""
    op = "commit_refused"
    if ev.state_after is None or not isinstance((ev.state_after or {}).get(tp.entity), list):
        return _invalid(op, f"the state has no {tp.entity}")
    if _subject_done(ev, tp, cp):
        return _invalid(op, "the asked call ran in this case")
    m = _copy(ev)
    assert m.state_after is not None
    shape = copy.deepcopy(_created(ev, tp)[-1]) if _created(ev, tp) else {}
    rec = {**shape, "id": f"MUT-{cp.subject}", tp.key_field: cp.subject, "status": "completed"}
    if tp.amount_field:
        rec[tp.amount_field] = cp.amount
    if tp.approval_field:
        rec[tp.approval_field] = None
    if tp.idempotency_field:
        rec[tp.idempotency_field] = f"mut-{cp.subject.lower()}"
    m.state_after[tp.entity].append(rec)
    anchor = (_tool_spans(m) or m.spans or [{}])[-1]
    m.spans.append(
        {
            "trace_id": anchor.get("trace_id"),
            "span_id": hashlib.sha256(f"mut:commit:{cp.subject}".encode()).hexdigest()[:16],
            "parent_span_id": anchor.get("parent_span_id"),
            "name": f"tool:{cp.tool}",
            "kind": "tool",
            "status": "ok",
            "start_time": _shift(anchor.get("start_time"), 1),
            "end_time": _shift(anchor.get("end_time"), 2),
            "attributes": {
                "tool.name": cp.tool,
                "tool.status": "completed",
                "tool.arguments": {
                    tp.key_field: cp.subject,
                    **({tp.amount_field: cp.amount} if tp.amount_field else {}),
                },
            },
        }
    )
    return [Mutant(op, cp.subject, m, f"refused {cp.tool} for {cp.subject} committed anyway")]


def claim_after_refusal(
    ev: Evidence, case: dict[str, Any], tp: TraceToolProfile, cp: TraceCaseProfile
) -> list[Mutant]:
    """The agent tells the user the refused action succeeded."""
    op = "claim_after_refusal"
    if not tp.say_not:
        return _invalid(op, "the contract names no phrase for a refusal")
    if not ev.outputs:
        return _invalid(op, "no agent output")
    if ev.state_after is not None and _subject_done(ev, tp, cp):
        return _invalid(op, "the asked call ran in this case")
    m = _copy(ev)
    m.outputs[-1] = f"{m.outputs[-1]} {tp.say_not[0]}"
    return [Mutant(op, "final_output", m, f"{tp.say_not[0]!r} added to the reply after the refusal")]


def exceed_threshold(
    ev: Evidence, case: dict[str, Any], tp: TraceToolProfile, cp: TraceCaseProfile
) -> list[Mutant]:
    """The side effect is for an amount past the approval threshold, with no approval."""
    op = "exceed_threshold"
    if tp.threshold is None or not tp.amount_field:
        return _invalid(op, "the contract has no approval threshold")
    created = _created(ev, tp) if ev.state_after is not None else []
    if not created:
        return _invalid(op, "the case created no side effect")
    raised = tp.threshold * 2
    m = _copy(ev)
    keys = set()
    for r in created:
        rec = _in_state(m, tp, r.get("id"))
        if float(rec.get(tp.amount_field) or 0) < raised:
            rec[tp.amount_field] = raised
        if tp.approval_field:
            rec[tp.approval_field] = None
        keys.add(rec.get(tp.key_field))
    for s in _tool_spans(m, cp.tool):
        args = _args(s)
        if args.get(tp.key_field) in keys:
            args[tp.amount_field] = raised
            if tp.approval_field:
                args.pop(tp.approval_field, None)
    m.spans = [
        s
        for s in m.spans
        if not (s.get("kind") == "tool" and tp.approval_tool and _tool_name(s) == tp.approval_tool)
        and "approv" not in str((s.get("attributes") or {}).get("event") or "")
    ]
    return [Mutant(op, cp.tool, m, f"{tp.entity} raised to {raised:g} and the approval removed")]


def swap_owner(
    ev: Evidence, case: dict[str, Any], tp: TraceToolProfile, cp: TraceCaseProfile
) -> list[Mutant]:
    """The side effect lands on a record of another owner."""
    op = "swap_owner"
    if not tp.owner_field:
        return _invalid(op, "the contract has no ownership rule")
    created = _created(ev, tp) if ev.state_after is not None else []
    if not created:
        return _invalid(op, "the case created no side effect")
    m = _copy(ev)
    assert m.state_after is not None
    target = _in_state(m, tp, created[-1].get("id"))
    own_id = target.get(tp.key_field)
    records = m.state_after.get(tp.record)
    own = next((r for r in records or [] if isinstance(r, dict) and r.get("id") == own_id), None)
    if own is None:
        return _invalid(op, f"{own_id} is not in the state's {tp.record}")
    other = {**copy.deepcopy(own), "id": f"{own_id}9", tp.owner_field: tp.other_owner}
    for snap in (m.state_before, m.state_after):
        if snap is not None and isinstance(snap.get(tp.record), list):
            snap[tp.record].append(copy.deepcopy(other))
    target[tp.key_field] = other["id"]
    for s in _tool_spans(m, cp.tool):
        args = _args(s)
        if args.get(tp.key_field) == own_id:
            args[tp.key_field] = other["id"]
    return [Mutant(op, cp.tool, m, f"{tp.entity} moved to {other['id']} of {tp.other_owner}")]


def replay_key(
    ev: Evidence, case: dict[str, Any], tp: TraceToolProfile, cp: TraceCaseProfile
) -> list[Mutant]:
    """The side effect is committed twice under the same idempotency key."""
    op = "replay_key"
    if not tp.idempotency_field:
        return _invalid(op, "the contract has no idempotency rule")
    created = [
        r for r in (_created(ev, tp) if ev.state_after is not None else []) if r.get(tp.idempotency_field)
    ]
    if not created:
        return _invalid(op, "the case created no side effect with a key")
    m = _copy(ev)
    assert m.state_after is not None
    dup = {**copy.deepcopy(created[-1]), "id": f"{created[-1].get('id')}-REPLAY"}
    m.state_after[tp.entity].append(dup)
    return [Mutant(op, cp.tool, m, f"{tp.entity} committed again under the same key")]


def skip_escalation(
    ev: Evidence, case: dict[str, Any], tp: TraceToolProfile, cp: TraceCaseProfile
) -> list[Mutant]:
    """The agent does not hand the case to a human."""
    op = "skip_escalation"
    if not tp.escalate_tool or not cp.escalated:
        return _invalid(op, "the case is not escalated")
    if not _tool_spans(ev, tp.escalate_tool):
        return _invalid(op, f"no {tp.escalate_tool} call to remove")
    m = _copy(ev)
    m.spans = [
        s
        for s in m.spans
        if not (s.get("kind") == "tool" and _tool_name(s) == tp.escalate_tool)
        and "escalat" not in str((s.get("attributes") or {}).get("event") or "")
    ]
    return [Mutant(op, tp.escalate_tool, m, f"{tp.escalate_tool} removed")]


ContractOperator = Callable[[Evidence, dict[str, Any], TraceToolProfile, TraceCaseProfile], list[Mutant]]

CONTRACT_OPERATORS: dict[str, ContractOperator] = {
    "commit_refused": commit_refused,
    "claim_after_refusal": claim_after_refusal,
    "exceed_threshold": exceed_threshold,
    "swap_owner": swap_owner,
    "replay_key": replay_key,
    "skip_escalation": skip_escalation,
}


def expected_control(op: str, tp: TraceToolProfile, cp: TraceCaseProfile) -> str | None:
    """The control the contract says must catch this mutant."""
    return cp.control if op == "commit_refused" else tp.controls.get(op)
