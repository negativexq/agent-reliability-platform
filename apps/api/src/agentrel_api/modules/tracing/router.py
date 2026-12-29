import json
import re
import zlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import array, insert
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, ingester, reader, require
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import get_db, insert_new, utcnow
from agentrel_api.core.errors import Conflict, Forbidden, NotFound, PayloadTooLarge, ValidationFailed
from agentrel_api.core.pagination import page
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.evaluations.models import EvaluationResult, ScenarioExecution
from agentrel_api.modules.monitoring import answering, honey
from agentrel_api.modules.monitoring import service as monitoring
from agentrel_api.modules.tracing import (
    end_users,
    metrics,
    ownership,
    pii_policy,
    retention,
    sessions,
    usage,
)
from agentrel_api.modules.tracing import span_cursor as span_cursor_lib
from agentrel_api.modules.tracing.models import Span, Trace, TraceSession
from agentrel_api.modules.tracing.normalize import (
    Rejected,
    from_otlp_json,
    from_otlp_protobuf,
    mask_pii,
    normalize_spans,
    partial_success,
)

router = APIRouter(tags=["traces"])


class NativeIngest(BaseModel):
    spans: list[Any] = Field(max_length=5000)  # each is read on its own
    agent_version_id: UUID | None = None


def _trace_labels(db: Session, traces: list[Trace]) -> dict[str, dict[str, Any]]:
    """What a person reads a trace by: the scenario it ran (for evaluation traces) and the agent
    version, instead of the root span name alone ("case scenario:cs-sec-…")."""
    exec_ids = {t.execution_id for t in traces if t.execution_id}
    version_ids = {t.agent_version_id for t in traces if t.agent_version_id}
    execs = (
        {
            e.id: e
            for e in db.execute(
                select(
                    ScenarioExecution.id,
                    ScenarioExecution.case_key,
                    ScenarioExecution.case_name,
                    ScenarioExecution.repeat_index,
                    ScenarioExecution.run_id,
                ).where(ScenarioExecution.id.in_(exec_ids))
            ).all()
        }
        if exec_ids
        else {}
    )
    versions = (
        {
            v.id: v
            for v in db.execute(
                select(AgentVersion.id, AgentVersion.version, Agent.slug)
                .join(Agent, Agent.id == AgentVersion.agent_id)
                # a trace only ever names its own workspace's agents
                .where(AgentVersion.id.in_(version_ids), Agent.workspace_id == traces[0].workspace_id)
            ).all()
        }
        if version_ids
        else {}
    )
    out: dict[str, dict[str, Any]] = {}
    for t in traces:
        e = execs.get(t.execution_id) if t.execution_id else None
        v = versions.get(t.agent_version_id) if t.agent_version_id else None
        out[t.trace_id] = {
            "title": (e.case_name or None) if e else None,
            "case_key": e.case_key if e else None,
            "repeat_index": e.repeat_index if e else None,
            "run_id": e.run_id if e else None,
            "agent": {"slug": v.slug, "version": v.version} if v else None,
        }
    return out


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
        "revision": s.ingest_revision or 0,
    }


def _usage_out(t: Trace | TraceSession) -> dict[str, Any]:
    return {
        "models": t.models or [],
        "input_tokens": t.input_tokens,
        "output_tokens": t.output_tokens,
        "cost_usd": t.cost_usd,
    }


def _reported_version(db: Session, workspace_id: UUID, items: list[dict[str, Any]]) -> UUID | None:
    """The registered agent version a trace's spans name with OTel `service.name` (the agent's
    slug) and `service.version` (its version), if both match one."""
    for s in items:
        attrs = s.get("attributes") or {}
        name, version = attrs.get("service.name"), attrs.get("service.version")
        if isinstance(name, str) and isinstance(version, str):
            return db.scalar(
                select(AgentVersion.id)
                .join(Agent, Agent.id == AgentVersion.agent_id)
                .where(
                    Agent.workspace_id == workspace_id, Agent.slug == name, AgentVersion.version == version
                )
            )
    return None


def _check_telemetry_key(
    db: Session,
    p: Principal,
    trace_id: str,
    version: UUID | None,
    items: list[dict[str, Any]],
    foreign: bool,
) -> None:
    """A telemetry key speaks for one agent: each trace it sends must name a version of it, and no span
    another registered agent. In a trace of another agent (`foreign`) every span must say that it is this
    agent's."""
    agent = db.get(Agent, p.telemetry_agent_id)
    slug = agent.slug if agent else str(p.telemetry_agent_id)
    owner = db.scalar(select(AgentVersion.agent_id).where(AgentVersion.id == version)) if version else None
    if owner != p.telemetry_agent_id:
        raise Forbidden(
            f"trace {trace_id}: a telemetry key of agent '{slug}' only sends traces that name a version "
            f"of '{slug}' (agent_version_id, or service.name and service.version)"
        )
    others = {(s.get("attributes") or {}).get("service.name") for s in items} - {slug}
    if others and (
        foreign
        or db.scalar(
            select(Agent.id)
            .where(Agent.workspace_id == p.workspace_id, Agent.slug.in_({str(o) for o in others}))
            .limit(1)
        )
    ):
        raise Forbidden(
            f"trace {trace_id}: a telemetry key of agent '{slug}' sends no spans in the name of another "
            f"agent, and into another agent's trace only spans with service.name '{slug}'"
        )


def _store(
    db: Session,
    p: Principal,
    spans: list[dict[str, Any]],
    agent_version_id: UUID | None,
    rejected: Rejected | None = None,
) -> dict[str, Any]:
    """Stores the spans and says which were taken. `rejected`: those that could not be read; when no
    span could, the request is refused as a whole."""
    if rejected and not spans:
        raise ValidationFailed(f"invalid span: {rejected[0]['reason']}", rejected[:20])
    if agent_version_id is not None and not db.scalar(
        select(AgentVersion.id).where(
            AgentVersion.id == agent_version_id, AgentVersion.workspace_id == p.workspace_id
        )
    ):
        raise ValidationFailed(f"unknown agent version {agent_version_id} in this workspace")
    usage.price_spans(db, p.workspace_id, spans)
    stored: list[tuple[str, UUID | None]] = []
    refused: list[dict[str, str]] = []
    by_trace: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in spans:
        by_trace[s["trace_id"]].append(s)
    touched_sessions: set[str] = set()
    # Traces are locked in trace id order, whatever order the batch names them in: two batches
    # that write to the same traces then wait for each other instead of deadlocking.
    for trace_id in sorted(by_trace):
        items = by_trace[trace_id]
        root = next((s for s in items if not s["parent_span_id"]), items[0])
        has_error = any(s["status"] == "error" for s in items)
        # The trace row is locked for the rest of the transaction: ingests into one trace take
        # their revisions one at a time, in commit order, so a read pinned to revision N sees
        # every span of revisions up to N. A new trace is created first (or found, when another
        # ingest created it a moment ago) so that there is a row to lock.
        created = bool(
            db.execute(
                insert(Trace)
                .values(
                    id=uuid4(),
                    workspace_id=p.workspace_id,
                    trace_id=trace_id,
                    source="ingest",
                    root_name=root["name"],
                    status="unset",
                    span_count=0,
                    revision=0,
                    attributes={},
                    models=[],
                    created_at=utcnow(),
                )
                .on_conflict_do_nothing(index_elements=["workspace_id", "trace_id"])
                .returning(Trace.id)
            ).scalar()
        )
        existing = db.scalar(
            select(Trace)
            .where(Trace.workspace_id == p.workspace_id, Trace.trace_id == trace_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if existing is None:  # pragma: no cover - the row was inserted or found just above
            raise Conflict(f"trace {trace_id} could not be stored; send it again")
        if existing.source != "ingest":
            # An execution's trace is written once (ADR-0018): spans arriving after it was scored
            # are refused. Only this trace's: an exporter batches several traces, and the others
            # must not be lost with it.
            refused.append(
                {"trace_id": trace_id, "reason": "belongs to an evaluation that was already scored"}
            )
            continue
        revision = existing.revision + 1
        rows = [{**s, "workspace_id": p.workspace_id, "ingest_revision": revision} for s in items]
        insert_new(db, Span, rows, ["workspace_id", "trace_id", "span_id"])
        stats = db.execute(
            select(func.count(), func.min(Span.start_time), func.max(Span.end_time)).where(
                Span.workspace_id == p.workspace_id, Span.trace_id == trace_id
            )
        ).one()
        # A trace's agent version is set by the first batch that names it; later spans (a late export,
        # a retry) cannot move the trace, and its checks, to another version of that agent. Another
        # agent may add its part. The trace is of the one that was asked, which often writes last.
        named = agent_version_id or _reported_version(db, p.workspace_id, items)
        pinned = existing.agent_version_id
        version, foreign = pinned or named, False
        if pinned and named and named != pinned:
            if ownership.same_agent(db, pinned, named):
                raise Conflict(
                    f"trace {trace_id} already belongs to agent version {pinned}; "
                    f"spans naming agent version {named} were refused"
                )
            foreign = True
        if pinned and (foreign or ownership.called_by_another(db, p.workspace_id, trace_id, items)):
            version = ownership.asked(db, p.workspace_id, trace_id, pinned)
            foreign = foreign or version != pinned
        if p.telemetry_agent_id is not None:
            _check_telemetry_key(db, p, trace_id, named or version, items, foreign)
        existing.span_count, existing.started_at, existing.ended_at = stats
        existing.agent_version_id = version
        existing.revision = revision
        if created:
            existing.status = "error" if has_error else root["status"]
        elif has_error:
            existing.status = "error"
        db.flush()
        usage.rollup(db, p.workspace_id, trace_id)
        # The conversation this trace belongs to (a later batch may be the first to name it).
        trace = db.scalar(
            select(Trace).where(Trace.workspace_id == p.workspace_id, Trace.trace_id == trace_id)
        )
        if trace is not None:
            before = trace.session_id
            ident = sessions.stored_identity(db, p.workspace_id, trace_id)
            trace.session_id, trace.user_id = ident["session_id"], ident["user_id"]
            trace.user_key = ident["user_key"]
            db.flush()
            touched_sessions.update(x for x in (before, trace.session_id) if x)
            named_now = not created and version is not None and version != pinned
            honey.on_ingest(db, trace, items, named_now=named_now)
            answering.on_ingest(db, trace, items, of=agent_version_id or version, named_now=named_now)
        stored.append((trace_id, version))
    if refused and not stored:
        raise ValidationFailed(
            f"trace {refused[0]['trace_id']} belongs to an evaluation; ingest refused", refused
        )
    # Session summaries are rebuilt once per batch, in session id order, for the same reason.
    for session_id in sorted(touched_sessions):
        sessions.refresh(db, p.workspace_id, session_id)
    # production traces of a monitored agent: queue their online checks
    monitoring.schedule(db, p.workspace_id, stored)
    db.commit()
    refused_ids = {r["trace_id"] for r in refused}
    accepted = [t for t in sorted(by_trace) if t not in refused_ids]
    out: dict[str, Any] = {
        "accepted_spans": sum(len(by_trace[t]) for t in accepted),
        "traces": accepted,
    }
    if refused:
        out["refused"] = refused
    if rejected:
        out["rejected_spans"], out["rejected"] = len(rejected), rejected[:20]
    return out


@router.post("/traces/ingest", status_code=202)
def ingest_native(body: NativeIngest, db: Session = Depends(get_db), p: Principal = Depends(ingester)):
    """Spans in the platform's own form. One that cannot be read is left out and named under
    `rejected`; the others are stored."""
    spans, rejected = normalize_spans(body.spans, policy=pii_policy.load(db, p.workspace_id))
    return _store(db, p, spans, body.agent_version_id, rejected)


@dataclass(frozen=True)
class OtlpBody:
    data: bytes
    protobuf: bool


async def otlp_body(request: Request) -> OtlpBody:
    """The raw OTLP/HTTP body, gunzipped, within `max_request_bytes` before and after."""
    limit = get_settings().max_request_bytes
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise PayloadTooLarge("request body too large")
        chunks.append(chunk)
    data = b"".join(chunks)
    encoding = request.headers.get("content-encoding", "").lower().strip()
    if encoding == "gzip":
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            data = d.decompress(data, limit + 1)
        except zlib.error as exc:
            raise ValidationFailed(f"invalid gzip body: {exc}") from exc
        if len(data) > limit or d.unconsumed_tail:
            raise PayloadTooLarge("request body too large once decompressed")
    elif encoding not in ("", "identity"):
        raise ValidationFailed(f"unsupported Content-Encoding '{encoding}' (use gzip or none)")
    ctype = request.headers.get("content-type", "application/json").split(";")[0].strip().lower()
    if ctype not in ("application/x-protobuf", "application/protobuf", "application/json"):
        raise ValidationFailed(
            f"unsupported Content-Type '{ctype}' (use application/x-protobuf or application/json)"
        )
    return OtlpBody(data, ctype != "application/json")


_OTLP_DOC = {
    "requestBody": {
        "required": True,
        "content": {
            "application/x-protobuf": {"schema": {"type": "string", "format": "binary"}},
            "application/json": {"schema": {"type": "object"}},
        },
    }
}


@router.post("/traces/otlp", status_code=202, openapi_extra=_OTLP_DOC)
@router.post("/otlp/v1/traces", status_code=202, openapi_extra=_OTLP_DOC, include_in_schema=False)
def ingest_otlp(
    body: OtlpBody = Depends(otlp_body), db: Session = Depends(get_db), p: Principal = Depends(ingester)
) -> Any:
    """OTLP/HTTP trace export, protobuf (what OpenTelemetry SDK exporters send by default) or
    JSON, optionally gzipped. `/otlp/v1/traces` is the same endpoint at the path exporters
    derive from `OTEL_EXPORTER_OTLP_ENDPOINT=<api>/api/v1/otlp`. A span that cannot be read is left
    out and counted in `partial_success`, as OTLP has it."""
    policy = pii_policy.load(db, p.workspace_id)
    try:
        spans, rejected = (
            from_otlp_protobuf(body.data, policy=policy)
            if body.protobuf
            else from_otlp_json(json.loads(body.data or b"{}"), policy=policy)
        )
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValidationFailed(f"invalid OTLP payload: {exc}") from exc
    if len(spans) > 5000:
        raise ValidationFailed("too many spans in one request")
    out = _store(db, p, spans, None, rejected)
    late = {r["trace_id"] for r in out.get("refused", [])}
    lost = len(rejected) + sum(s["trace_id"] in late for s in spans)
    why = "; ".join(r["reason"] for r in [*rejected, *out.get("refused", [])][:3])
    if body.protobuf:
        # OTLP/HTTP: success is 200 with an ExportTraceServiceResponse in the request's encoding
        return Response(partial_success(lost, why), status_code=200, media_type="application/x-protobuf")
    if lost:
        out["partialSuccess"] = {"rejectedSpans": lost, "errorMessage": why}
    return out


@router.get("/traces")
def list_traces(
    source: str | None = None,
    status: str | None = None,
    session_id: str | None = None,
    q: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    model: str | None = None,
    tool: str | None = None,
    tool_status: str | None = None,
    agent: str | None = None,
    version: str | None = None,
    sort: str = "newest",
    limit: int = 50,
    cursor: str | None = None,
    offset: int = Query(default=0, ge=0, le=10**9),
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Traces, newest first. `start`/`end` bound the trace start time (as the metrics do);
    `model` keeps traces with a model call to it, `tool` those with a call to that tool, and
    `tool_status` (failed, blocked) only those where such a call (to any tool, without `tool`)
    failed or was blocked; with either, each item carries `tool_calls`: those calls' counts.
    `agent` (a slug) keeps that agent's traces, `version` one of its versions.
    `sort=slowest` orders by duration, longest first."""
    if version and not agent:
        raise ValidationFailed("version needs agent")
    if tool_status not in (None, "failed", "blocked"):
        raise ValidationFailed("tool_status must be failed or blocked")
    if sort not in ("newest", "slowest"):
        raise ValidationFailed("sort must be newest or slowest")
    if start and end and _aware(end) <= _aware(start):
        raise ValidationFailed("end must be after start")
    query = select(Trace).where(Trace.workspace_id == p.workspace_id)
    if source:
        query = query.where(Trace.source == source)
    if status:
        query = query.where(Trace.status == status)
    if session_id:
        query = query.where(Trace.session_id == session_id)
    if agent:
        versions = (
            select(AgentVersion.id)
            .join(Agent, Agent.id == AgentVersion.agent_id)
            .where(Agent.workspace_id == p.workspace_id, Agent.slug == agent)
        )
        if version:
            versions = versions.where(AgentVersion.version == version)
        query = query.where(Trace.agent_version_id.in_(versions))
    if q:
        by_scenario = (
            select(ScenarioExecution.id)
            .where(
                ScenarioExecution.id == Trace.execution_id,
                ScenarioExecution.case_name.ilike(f"%{q}%"),
            )
            .exists()
        )
        query = query.where(Trace.root_name.ilike(f"%{q}%") | (Trace.trace_id == q.lower()) | by_scenario)
    if start:
        query = query.where(Trace.started_at >= _aware(start))
    if end:
        query = query.where(Trace.started_at < _aware(end))
    if model:
        query = query.where(
            select(Span.id)
            .where(
                Span.workspace_id == p.workspace_id,
                Span.trace_id == Trace.trace_id,
                Span.kind == "llm",
                Span.model == model,
            )
            .exists()
        )
    tool_name = func.coalesce(Span.attributes["tool.name"].astext, Span.name)
    tool_blocked = Span.attributes["tool.status"].astext == "blocked"
    # a blocked call also ends in error; it counts as blocked, never also as failed
    tool_failed = (
        (Span.status == "error") | (Span.attributes["tool.status"].astext == "failed")
    ) & Span.attributes["tool.status"].astext.is_distinct_from("blocked")
    tool_scope = [Span.workspace_id == p.workspace_id, Span.kind == "tool"]
    if tool:
        tool_scope.append(tool_name == tool)
    if tool or tool_status:
        conds = [*tool_scope, Span.trace_id == Trace.trace_id]
        if tool_status == "failed":
            conds.append(tool_failed)
        elif tool_status == "blocked":
            conds.append(tool_blocked)
        query = query.where(select(Span.id).where(*conds).exists())
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    limit = max(1, min(limit, 200))
    if sort == "slowest":
        # duration has no keyset here; the cursor is the next offset
        try:
            at = int(cursor) if cursor else offset
            if not 0 <= at <= 10**9:
                raise ValueError
        except ValueError as exc:
            raise ValidationFailed("invalid cursor") from exc
        duration = func.coalesce(Trace.ended_at - Trace.started_at, text("interval '0'"))
        rows = db.scalars(query.order_by(duration.desc(), Trace.id.desc()).limit(limit + 1).offset(at)).all()
        next_cursor = str(at + limit) if len(rows) > limit else None
        rows = rows[:limit]
    elif offset and not cursor:  # older clients
        rows = db.scalars(
            query.order_by(Trace.created_at.desc(), Trace.id.desc()).limit(limit).offset(offset)
        ).all()
        next_cursor = None
    else:
        rows, next_cursor = page(db, query, Trace.created_at, Trace.id, cursor, limit)
    # with a tool filter, how each listed trace's calls in scope went (its status alone hides this)
    calls: dict[str, dict[str, int]] = {}
    if (tool or tool_status) and rows:
        for tid, n, failed, blocked in db.execute(
            select(
                Span.trace_id,
                func.count(),
                func.count().filter(tool_failed),
                func.count().filter(tool_blocked),
            )
            .where(*tool_scope, Span.trace_id.in_([t.trace_id for t in rows]))
            .group_by(Span.trace_id)
        ).all():
            calls[tid] = {"calls": n, "failed": failed, "blocked": blocked}
    labels = _trace_labels(db, list(rows))
    return {
        "items": [
            {
                "trace_id": t.trace_id,
                "source": t.source,
                "root_name": t.root_name,
                **labels[t.trace_id],
                "status": t.status,
                "started_at": t.started_at,
                "ended_at": t.ended_at,
                "span_count": t.span_count,
                "execution_id": t.execution_id,
                "duration_ms": (t.ended_at - t.started_at).total_seconds() * 1000
                if t.started_at and t.ended_at
                else None,
                **_usage_out(t),
                "session_id": t.session_id,
                "user_id": t.user_id,
                **({"tool_calls": calls.get(t.trace_id)} if tool or tool_status else {}),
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
    offset: int = Query(default=0, ge=0, le=10**9),
    revision: int | None = None,
    span_cursor: str | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """A trace with a page of its spans, in start order (span id breaks ties).

    A read is pinned to one revision of the trace: the newest when it starts, or `revision`.
    Page with `span_cursor` (the previous page's `next_span_cursor`): it carries the revision,
    so spans that arrive during the read neither shift its pages nor join it. `offset` still
    works, within the same revision. `current_revision` says whether the trace has grown since.
    """
    after = span_cursor_lib.decode(span_cursor) if span_cursor else None
    t = db.scalar(
        select(Trace).where(Trace.workspace_id == p.workspace_id, Trace.trace_id == trace_id.lower())
    )
    if t is None:
        raise NotFound("trace not found")
    pinned = after[0] if after else (t.revision if revision is None else revision)
    if after and revision is not None and revision != pinned:
        raise ValidationFailed("revision differs from the span cursor's")
    if not 0 <= pinned <= t.revision:
        raise ValidationFailed(f"revision must be between 0 and {t.revision}")
    limit = max(1, min(limit, 5000))
    in_revision = (
        Span.workspace_id == p.workspace_id,
        Span.trace_id == t.trace_id,
        or_(Span.ingest_revision.is_(None), Span.ingest_revision <= pinned),
    )
    q = select(Span).where(*in_revision)
    position = offset
    if after:
        mark = tuple_(Span.start_time, Span.span_id) > tuple_(after[1], after[2])
        q = q.where(mark)
        position = db.scalar(select(func.count()).where(*in_revision, ~mark)) or 0
    elif offset:
        q = q.offset(offset)
    rows = db.scalars(q.order_by(Span.start_time, Span.span_id).limit(limit + 1)).all()
    spans, more = rows[:limit], len(rows) > limit
    revision_span_count = (
        t.span_count if pinned == t.revision else db.scalar(select(func.count()).where(*in_revision)) or 0
    )
    next_cursor = span_cursor_lib.encode(pinned, spans[-1].start_time, spans[-1].span_id) if more else None
    evidence: list[dict[str, Any]] = []
    execution = None
    if t.execution_id:
        ex = db.get(ScenarioExecution, t.execution_id)
        if ex:
            execution = {
                "id": ex.id,
                "run_id": ex.run_id,
                "case_key": ex.case_key,
                "case_name": ex.case_name,
                "status": ex.status,
            }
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
        **_trace_labels(db, [t])[t.trace_id],
        "started_at": t.started_at,
        "ended_at": t.ended_at,
        "span_count": t.span_count,
        **_usage_out(t),
        "session_id": t.session_id,
        "user_id": t.user_id,
        "execution": execution,
        "evaluator_evidence": evidence,
        "spans": [_span_out(s) for s in spans],
        "limit": limit,
        "offset": offset,
        "revision": pinned,
        "current_revision": t.revision,
        "revision_span_count": revision_span_count,
        "position": position,
        "next_span_cursor": next_cursor,
    }


def _session_out(s: TraceSession) -> dict[str, Any]:
    return {
        "session_id": s.session_id,
        "user_id": s.user_id,
        "trace_count": s.trace_count,
        "error_count": s.error_count,
        "first_at": s.first_at,
        "last_at": s.last_at,
        "duration_ms": (s.last_at - s.first_at).total_seconds() * 1000 if s.first_at and s.last_at else None,
        **_usage_out(s),
    }


@router.get("/sessions")
def list_sessions(
    q: str | None = None,
    user_id: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Conversations, most recently active first."""
    query = select(TraceSession).where(TraceSession.workspace_id == p.workspace_id)
    if user_id:
        query = query.where(TraceSession.user_id == user_id)
    if q:
        query = query.where(TraceSession.session_id.ilike(f"%{q}%") | TraceSession.user_id.ilike(f"%{q}%"))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows, next_cursor = page(
        db, query, TraceSession.last_at, TraceSession.id, cursor, limit, key=lambda r: (r.last_at, r.id)
    )
    return {"items": [_session_out(s) for s in rows], "total": total, "next_cursor": next_cursor}


MAX_SESSION_TURNS = 500


@router.get("/sessions/{session_id}")
def get_session(session_id: str, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """One conversation: its traces in order, each with the turn's input and output text."""
    s = db.scalar(
        select(TraceSession).where(
            TraceSession.workspace_id == p.workspace_id, TraceSession.session_id == session_id
        )
    )
    if s is None:
        raise NotFound("session not found")
    traces = db.scalars(
        select(Trace)
        .where(Trace.workspace_id == p.workspace_id, Trace.session_id == session_id)
        .order_by(Trace.started_at, Trace.id)
        .limit(MAX_SESSION_TURNS)
    ).all()
    keys = array(list(sessions.INPUT_KEYS + sessions.OUTPUT_KEYS))
    spans_by_trace: dict[str, list[Span]] = defaultdict(list)
    if traces:
        for sp in db.scalars(
            select(Span).where(
                Span.workspace_id == p.workspace_id,
                Span.trace_id.in_([t.trace_id for t in traces]),
                Span.attributes.has_any(keys),  # type: ignore[attr-defined]
            )
        ):
            spans_by_trace[sp.trace_id].append(sp)
    return {
        **_session_out(s),
        "turns": [
            {
                "trace_id": t.trace_id,
                "root_name": t.root_name,
                "status": t.status,
                "source": t.source,
                "started_at": t.started_at,
                "duration_ms": (t.ended_at - t.started_at).total_seconds() * 1000
                if t.started_at and t.ended_at
                else None,
                "span_count": t.span_count,
                "user_id": t.user_id,
                **_usage_out(t),
                **sessions.turn_texts(spans_by_trace.get(t.trace_id, [])),
            }
            for t in traces
        ],
        "truncated": s.trace_count > len(traces),
    }


@router.get("/metrics/traces")
def trace_metrics(
    window: str = "24h",
    start: datetime | None = None,
    end: datetime | None = None,
    source: str | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Volume, errors, latency, tokens and cost by time bucket, model and tool.

    Over a preset `window`, or over a custom `start` to `end` (ISO times, at most 180 days),
    whose bucket size follows the range's length.
    """
    if start is not None or end is not None:
        if start is None or end is None:
            raise ValidationFailed("give both start and end, or neither")
        start, end = _aware(start), _aware(end)
        if end <= start:
            raise ValidationFailed("end must be after start")
        if end - start > metrics.MAX_RANGE:
            raise ValidationFailed("the range can be at most 180 days")
        return metrics.trace_metrics(db, p.workspace_id, None, source or None, start, end)
    if window not in metrics.WINDOWS:
        raise ValidationFailed(f"window must be one of {', '.join(metrics.WINDOWS)}")
    return metrics.trace_metrics(db, p.workspace_id, window, source or None)


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


@router.get("/metrics/activity")
def trace_activity(
    days: int = 182,
    source: str | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Traces and failures per day (UTC), for an activity calendar."""
    if not 7 <= days <= 371:
        raise ValidationFailed("days must be between 7 and 371")
    return {"days": metrics.daily_activity(db, p.workspace_id, days, source or None)}


# ------------------------------------------------------------------ deletion (tracing/retention.py)


@router.delete("/traces/{trace_id}")
def delete_trace(
    trace_id: str, db: Session = Depends(get_db), p: Principal = Depends(require("admin"))
) -> dict[str, int]:
    """Deletes one production trace, with its spans. A test run's trace is evidence: 409."""
    t = db.scalar(select(Trace).where(Trace.workspace_id == p.workspace_id, Trace.trace_id == trace_id))
    if t is None:
        raise NotFound("trace not found")
    if t.source != retention.PRODUCTION:
        raise Conflict("this trace belongs to a test run, whose evidence cannot be deleted")
    out = retention.delete_traces(db, p.workspace_id, [trace_id])
    record(
        db, p, "traces.delete", "trace", trace_id, data={"by": "trace_id", "traces": 1, "spans": out["spans"]}
    )
    db.commit()
    return out


class TraceDeletion(BaseModel):
    """Exactly one of the two: every trace of an end user (and their conversations), or of one
    conversation."""

    model_config = ConfigDict(extra="forbid")
    user_id: str | None = Field(default=None, min_length=1, max_length=200)
    session_id: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _one(self) -> "TraceDeletion":
        if (self.user_id is None) == (self.session_id is None):
            raise ValueError("give exactly one of user_id and session_id")
        return self


@router.post("/traces/deletions")
def delete_traces_of(
    body: TraceDeletion, db: Session = Depends(get_db), p: Principal = Depends(require("admin"))
) -> dict[str, Any]:
    """An erasure request: deletes the production traces of an end user or a conversation. The
    audit log records how many were deleted, never the id that was named. `not_told_apart` counts
    traces that hold only the masked form of the id: they may be this person's or another's, and stay."""
    policy = pii_policy.load(db, p.workspace_id)
    named = body.user_id or body.session_id or ""
    if body.user_id is not None:  # an agent may send the person's name as the id
        policy = policy.knowing({"full_name": named})
    masked = str(mask_pii(named, policy=policy))
    if re.search(end_users.MASKED, named):
        raise ValidationFailed("this is a masked id: other people share it, so nothing was deleted")
    if body.session_id is not None and masked != named:
        raise ValidationFailed(
            "conversation ids like this one are stored masked, and others share that form: nothing was "
            "deleted. Name the end user instead"
        )
    ids = retention.traces_of(db, p.workspace_id, user_id=body.user_id, session_id=body.session_id)
    out: dict[str, Any] = dict(retention.delete_traces(db, p.workspace_id, ids))
    if masked != named and (rest := retention.not_told_apart(db, p.workspace_id, masked)):
        out["not_told_apart"] = rest
    by = "user_id" if body.user_id is not None else "session_id"
    record(
        db, p, "traces.delete", "workspace", p.workspace_id,
        data={"by": by, "traces": out["traces"], "spans": out["spans"]},
    )  # fmt: skip
    db.commit()
    return out
