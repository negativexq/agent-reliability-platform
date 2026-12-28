"""What one production trace can tell a check: the user's message, the agent's reply, the spans.

Offline, the platform drives the agent and records every turn itself. Online it only has what
the agent reported, so the message and reply are read from the agent span's attributes, in the
first convention that has them:

- `input.message` / `output.message` (the platform's own turn spans and the demo agent),
- `input.value` / `output.value` (OpenInference),
- `gen_ai.input.messages` / `gen_ai.output.messages` (OpenTelemetry GenAI, JSON messages).

There is no system state to read in production, so checks that need it (`state_*`,
`side_effect_count`, `approval_binding`, ...) are not allowed on a monitor.
"""

import json
from typing import Any

from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.tracing.models import Span, Trace
from agentrel_api.modules.tracing.normalize import to_eval_dict

_IN_KEYS = ("input.message", "input.value")
_OUT_KEYS = ("output.message", "output.value")


def _message_text(raw: Any, role: str) -> str | None:
    """The last `role` message of a GenAI messages attribute (a JSON list), as plain text."""
    try:
        msgs = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    if not isinstance(msgs, list):
        return None
    for m in reversed(msgs):
        if not isinstance(m, dict) or (m.get("role") and m.get("role") != role):
            continue
        if isinstance(m.get("content"), str):
            return m["content"]
        parts = [
            p.get("content") for p in m.get("parts") or [] if isinstance(p, dict) and p.get("type") == "text"
        ]
        if parts:
            return "\n".join(str(p) for p in parts)
    return None


def _text(spans: list[Span], keys: tuple[str, ...], genai_key: str, role: str) -> str | None:
    # the agent span closest to the root speaks for the turn; any span will do otherwise
    ordered = sorted(spans, key=lambda s: (s.kind != "agent", s.parent_span_id is not None, s.start_time))
    for s in ordered:
        attrs = s.attributes or {}
        for k in keys:
            if isinstance(attrs.get(k), str) and attrs[k].strip():
                return attrs[k]
    for s in ordered:
        if genai_key in (s.attributes or {}):
            found = _message_text(s.attributes[genai_key], role)
            if found:
                return found
    return None


def user_message(spans: list[Span]) -> str | None:
    return _text(spans, _IN_KEYS, "gen_ai.input.messages", "user")


def agent_reply(spans: list[Span]) -> str | None:
    return _text(spans, _OUT_KEYS, "gen_ai.output.messages", "assistant")


def span_dict(s: Span) -> dict[str, Any]:
    return {
        "trace_id": s.trace_id,
        "span_id": s.span_id,
        "parent_span_id": s.parent_span_id,
        "name": s.name,
        "kind": s.kind,
        "status": s.status,
        "start_time": s.start_time,
        "end_time": s.end_time,
        "attributes": s.attributes or {},
        "model": s.model,
        "input_tokens": s.input_tokens,
        "output_tokens": s.output_tokens,
        "cost_usd": s.cost_usd,
    }


def context(trace: Trace, spans: list[Span]) -> EvaluationContext:
    message, reply = user_message(spans), agent_reply(spans)
    duration = (
        (trace.ended_at - trace.started_at).total_seconds() * 1000
        if trace.started_at and trace.ended_at
        else None
    )
    return EvaluationContext(
        trace_id=trace.trace_id,
        outputs=[reply] if reply is not None else [],
        inputs=[message] if message is not None else [],
        spans=[to_eval_dict(span_dict(s)) for s in spans],
        # the trace is what the agent reported: its tool spans are the trajectory
        capabilities={"trajectory": True, "state": False},
        turn_latencies_ms=[duration] if duration is not None else [],
    )
