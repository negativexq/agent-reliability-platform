from collections import defaultdict
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, writer
from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import NotFound, ValidationFailed
from agentrel_api.core.pagination import page
from agentrel_api.modules.evaluations.models import EvaluationResult, ScenarioExecution
from agentrel_api.modules.tracing import usage
from agentrel_api.modules.tracing.models import Span, Trace
from agentrel_api.modules.tracing.normalize import SpanFormatError, from_otlp_json, normalize_span

router = APIRouter(tags=["traces"])


class NativeIngest(BaseModel):
    spans: list[dict[str, Any]] = Field(max_length=5000)
    agent_version_id: UUID | None = None


def _span_out(s: Span) -> dict[str, Any]:
    return {
        "span_id": s.span_id,
        "parent_span_id": s.parent_span_id,
        "name": s.name,
        "kind": s.kind,
        "status": s.status,
        "start_time": s.start_time,
        "end_time": s.end_time,
        "duration_ms": s.duration_ms,
        "attributes": s.attributes,
        "events": s.events,
        "model": s.model,
        "input_tokens": s.input_tokens,
        "output_tokens": s.output_tokens,
        "cost_usd": s.cost_usd,
    }


def _usage_out(t: Trace) -> dict[str, Any]:
    return {
        "models": t.models or [],
        "input_tokens": t.input_tokens,
        "output_tokens": t.output_tokens,
        "cost_usd": t.cost_usd,
    }


def _store(
    db: Session, p: Principal, spans: list[dict[str, Any]], agent_version_id: UUID | None
) -> dict[str, Any]:
    usage.price_spans(db, p.workspace_id, spans)
    by_trace: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in spans:
        by_trace[s["trace_id"]].append(s)
    for trace_id, items in by_trace.items():
        existing = db.scalar(
            select(Trace).where(Trace.workspace_id == p.workspace_id, Trace.trace_id == trace_id)
        )
        if existing is not None and existing.source != "ingest":
            raise ValidationFailed(f"trace {trace_id} belongs to an evaluation; ingest refused")
        db.execute(
            insert(Span)
            .values([{**s, "workspace_id": p.workspace_id} for s in items])
            .on_conflict_do_nothing(index_elements=["workspace_id", "trace_id", "span_id"])
        )
        stats = db.execute(
            select(func.count(), func.min(Span.start_time), func.max(Span.end_time)).where(
                Span.workspace_id == p.workspace_id, Span.trace_id == trace_id
            )
        ).one()
        root = next((s for s in items if not s["parent_span_id"]), items[0])
        has_error = any(s["status"] == "error" for s in items)
        if existing is None:
            db.add(
                Trace(
                    workspace_id=p.workspace_id,
                    trace_id=trace_id,
                    source="ingest",
                    agent_version_id=agent_version_id,
                    root_name=root["name"],
                    status="error" if has_error else root["status"],
                    started_at=stats[1],
                    ended_at=stats[2],
                    span_count=stats[0],
                    created_at=utcnow(),
                )
            )
        else:
            existing.span_count, existing.started_at, existing.ended_at = stats
            if has_error:
                existing.status = "error"
        db.flush()
        usage.rollup(db, p.workspace_id, trace_id)
    db.commit()
    return {"accepted_spans": len(spans), "traces": sorted(by_trace)}


@router.post("/traces/ingest", status_code=202)
def ingest_native(body: NativeIngest, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    try:
        spans = [normalize_span(s) for s in body.spans]
    except (SpanFormatError, ValueError) as exc:
        raise ValidationFailed(f"invalid span: {exc}") from exc
    return _store(db, p, spans, body.agent_version_id)


@router.post("/traces/otlp", status_code=202)
def ingest_otlp(body: dict[str, Any], db: Session = Depends(get_db), p: Principal = Depends(writer)):
    """OTLP/HTTP JSON payload (`resourceSpans`). Protobuf is not accepted (use a collector)."""
    try:
        spans = from_otlp_json(body)
    except (SpanFormatError, ValueError, KeyError, TypeError) as exc:
        raise ValidationFailed(f"invalid OTLP payload: {exc}") from exc
    if len(spans) > 5000:
        raise ValidationFailed("too many spans in one request")
    return _store(db, p, spans, None)


@router.get("/traces")
def list_traces(
    source: str | None = None,
    status: str | None = None,
    q: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
    offset: int = 0,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    query = select(Trace).where(Trace.workspace_id == p.workspace_id)
    if source:
        query = query.where(Trace.source == source)
    if status:
        query = query.where(Trace.status == status)
    if q:
        query = query.where(Trace.root_name.ilike(f"%{q}%") | (Trace.trace_id == q.lower()))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    limit = max(1, min(limit, 200))
    if offset and not cursor:  # older clients
        rows = db.scalars(
            query.order_by(Trace.created_at.desc(), Trace.id.desc()).limit(limit).offset(offset)
        ).all()
        next_cursor = None
    else:
        rows, next_cursor = page(db, query, Trace.created_at, Trace.id, cursor, limit)
    return {
        "items": [
            {
                "trace_id": t.trace_id,
                "source": t.source,
                "root_name": t.root_name,
                "status": t.status,
                "started_at": t.started_at,
                "ended_at": t.ended_at,
                "span_count": t.span_count,
                "execution_id": t.execution_id,
                "duration_ms": (t.ended_at - t.started_at).total_seconds() * 1000
                if t.started_at and t.ended_at
                else None,
                **_usage_out(t),
            }
            for t in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_cursor": next_cursor,
    }


@router.get("/traces/{trace_id}")
def get_trace(
    trace_id: str,
    limit: int = 2000,
    offset: int = 0,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    t = db.scalar(
        select(Trace).where(Trace.workspace_id == p.workspace_id, Trace.trace_id == trace_id.lower())
    )
    if t is None:
        raise NotFound("trace not found")
    limit = max(1, min(limit, 5000))
    spans = db.scalars(
        select(Span)
        .where(Span.workspace_id == p.workspace_id, Span.trace_id == t.trace_id)
        .order_by(Span.start_time)
        .limit(limit)
        .offset(offset)
    ).all()
    evidence: list[dict[str, Any]] = []
    execution = None
    if t.execution_id:
        ex = db.get(ScenarioExecution, t.execution_id)
        if ex:
            execution = {"id": ex.id, "run_id": ex.run_id, "case_key": ex.case_key, "status": ex.status}
            for r in db.scalars(
                select(EvaluationResult)
                .where(EvaluationResult.execution_id == ex.id)
                .order_by(EvaluationResult.assertion_index)
            ).all():
                evidence.append(
                    {
                        "evaluator": r.evaluator,
                        "status": r.status,
                        "severity": r.severity,
                        "reason": r.reason,
                        "span_id": (r.evidence or {}).get("span_id"),
                        "control": r.control,
                    }
                )
    return {
        "trace_id": t.trace_id,
        "source": t.source,
        "status": t.status,
        "root_name": t.root_name,
        "started_at": t.started_at,
        "ended_at": t.ended_at,
        "span_count": t.span_count,
        **_usage_out(t),
        "execution": execution,
        "evaluator_evidence": evidence,
        "spans": [_span_out(s) for s in spans],
        "limit": limit,
        "offset": offset,
    }
