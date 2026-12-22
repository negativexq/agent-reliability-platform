"""Sessions: traces of one conversation, grouped by the session id the agent reported.

Agents name the conversation with `session.id` (OpenTelemetry general and OpenInference) or
`gen_ai.conversation.id` (OpenTelemetry GenAI), and the end user with `user.id` (or the older
`enduser.id`), on any span of the trace. The first span that names one decides.
"""

import json
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from agentrel_api.core.db import utcnow
from agentrel_api.modules.tracing.end_users import USER_KEY, USER_KEYS
from agentrel_api.modules.tracing.models import Span, Trace, TraceSession

SESSION_KEYS = ("session.id", "gen_ai.conversation.id")
# Where a turn's input and output text live, most specific first.
INPUT_KEYS = ("input.value", "gen_ai.input.messages", "gen_ai.prompt", "input.message")
OUTPUT_KEYS = ("output.value", "gen_ai.output.messages", "gen_ai.completion", "output.message")
MAX_TEXT = 4000


def _pick(spans: list[dict[str, Any]], keys: tuple[str, ...]) -> str | None:
    for s in sorted(spans, key=lambda s: str(s.get("start_time") or "")):
        attrs = s.get("attributes") or {}
        for k in keys:
            v = attrs.get(k)
            if v is not None and str(v).strip():
                return str(v)[:200]
    return None


def identity(spans: list[dict[str, Any]]) -> dict[str, str | None]:
    """The session and user a trace's spans name (None when none does)."""
    return {"session_id": _pick(spans, SESSION_KEYS), "user_id": _pick(spans, USER_KEYS)}


def stored_identity(db: Session, workspace_id: UUID, trace_id: str) -> dict[str, str | None]:
    def first(keys: tuple[str, ...]) -> tuple[str | None, str | None]:
        expr = func.coalesce(*(Span.attributes[k].astext for k in keys))
        row = db.execute(
            select(expr, Span.attributes[USER_KEY].astext)
            .where(Span.workspace_id == workspace_id, Span.trace_id == trace_id, expr.is_not(None))
            .order_by(Span.start_time)
            .limit(1)
        ).first()
        return (row[0][:200], row[1]) if row and row[0] else (None, None)

    user_id, user_key = first(USER_KEYS)
    return {"session_id": first(SESSION_KEYS)[0], "user_id": user_id, "user_key": user_key}


def refresh(db: Session, workspace_id: UUID, session_id: str | None) -> None:
    """Rebuild one session's summary from its traces (delete it when none is left)."""
    if not session_id:
        return
    # Lock the summary row (creating it if need be) before reading the traces: a concurrent
    # ingest into the same session waits here, and then reads this one's traces too, instead
    # of both summing what they saw and the last write dropping the other's trace.
    db.execute(
        insert(TraceSession)
        .values(workspace_id=workspace_id, session_id=session_id, created_at=utcnow())
        .on_conflict_do_nothing(index_elements=["workspace_id", "session_id"])
    )
    db.execute(
        select(TraceSession.id)
        .where(TraceSession.workspace_id == workspace_id, TraceSession.session_id == session_id)
        .with_for_update()
    )
    rows = db.execute(
        select(
            Trace.status,
            Trace.started_at,
            Trace.ended_at,
            Trace.user_id,
            Trace.models,
            Trace.input_tokens,
            Trace.output_tokens,
            Trace.cost_usd,
        )
        .where(Trace.workspace_id == workspace_id, Trace.session_id == session_id)
        .order_by(Trace.started_at)
    ).all()
    if not rows:
        db.query(TraceSession).filter_by(workspace_id=workspace_id, session_id=session_id).delete()
        return

    def total(i: int) -> Any:
        vals = [r[i] for r in rows if r[i] is not None]
        return sum(vals) if vals else None

    costs = [r.cost_usd for r in rows]
    starts = [r.started_at for r in rows if r.started_at]
    ends = [r.ended_at or r.started_at for r in rows if r.ended_at or r.started_at]
    values = {
        "user_id": next((r.user_id for r in reversed(rows) if r.user_id), None),
        "trace_count": len(rows),
        "error_count": sum(1 for r in rows if r.status == "error"),
        "first_at": min(starts) if starts else None,
        "last_at": max(ends) if ends else None,
        "models": sorted({m for r in rows for m in (r.models or [])}),
        "input_tokens": total(5),
        "output_tokens": total(6),
        # unknown for any turn makes the conversation's cost unknown, never partial
        "cost_usd": sum(c for c in costs if c is not None) if None not in costs else None,
    }
    db.execute(
        insert(TraceSession)
        .values(workspace_id=workspace_id, session_id=session_id, created_at=utcnow(), **values)
        .on_conflict_do_update(index_elements=["workspace_id", "session_id"], set_=values)
    )


def _messages_text(value: Any, want: str) -> str | None:
    """Text of GenAI chat messages: the last `want` ("user") message, or the first assistant
    message. Handles both the parts form ({role, parts: [{type: text, content}]}) and the
    older {role, content} form."""
    if not isinstance(value, list):
        return None
    msgs = [m for m in value if isinstance(m, dict)]
    if want == "user":
        msgs = [m for m in msgs if m.get("role") == "user"][-1:] or msgs[-1:]
    else:
        msgs = [m for m in msgs if m.get("role") in ("assistant", "model")][:1] or msgs[:1]
    for m in msgs:
        if isinstance(m.get("content"), str):
            return m["content"]
        content = m.get("content")
        parts: list[Any] = m.get("parts") or (content if isinstance(content, list) else [])
        texts = [
            str(p.get("content") or p.get("text") or "")
            for p in parts
            if isinstance(p, dict) and (p.get("type") in (None, "text"))
        ]
        if any(texts):
            return "\n".join(t for t in texts if t)
    return None


def text_of(value: Any, want: str) -> str | None:
    """Readable text of an input / output attribute (plain text, JSON messages or a value)."""
    if value is None:
        return None
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value[:MAX_TEXT]
    text = _messages_text(parsed, want)
    if text is None:
        if isinstance(parsed, dict):
            for k in ("message", "content", "text", "query", "input", "output", "reply", "answer"):
                if isinstance(parsed.get(k), str):
                    text = parsed[k]
                    break
        if text is None:
            text = parsed if isinstance(parsed, str) else json.dumps(parsed, ensure_ascii=False)
    return text[:MAX_TEXT]


def turn_texts(spans: list[Span]) -> dict[str, str | None]:
    """A turn's input (earliest span that has one) and output (latest span that has one)."""
    ordered = sorted(spans, key=lambda s: s.start_time)

    def find(keys: tuple[str, ...], order: list[Span], want: str) -> str | None:
        for s in order:
            for k in keys:
                if (s.attributes or {}).get(k) is not None:
                    return text_of(s.attributes[k], want)
        return None

    return {
        "input": find(INPUT_KEYS, ordered, "user"),
        "output": find(OUTPUT_KEYS, list(reversed(ordered)), "assistant"),
    }
