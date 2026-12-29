"""Honey records (ADR-0038): values planted in production data that nobody has a reason to touch.

`agentrel canary new` makes one and a person puts it in a record. It has the form of a test's canary, so
ingestion masks it and leaves a marker, and the model proxy finds it. Unlike a test's value it belongs to
no execution. Seeing one opens a critical finding on the agent, with no monitor and no sampling: a trace
that is left out of a sample is one that nobody hears about.
"""

import logging
import re
from collections.abc import Iterable
from typing import Any
from uuid import UUID

from agentrel_guardrails.canaries import NAME
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.db import session_scope
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.evaluations.evaluators.canary import REACHED, CanaryBoundary
from agentrel_api.modules.evaluations.models import ScenarioExecution
from agentrel_api.modules.model_proxy.models import ModelRequest
from agentrel_api.modules.monitoring import evidence, incidents
from agentrel_api.modules.monitoring.service import live_finding, open_finding
from agentrel_api.modules.tracing.canaries import MARKER
from agentrel_api.modules.tracing.models import Span, Trace
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

log = logging.getLogger("agentrel.monitoring")
JOB_KIND = "honey_record.seen"
KIND = "honey_record"
MAX_PLACES = 20
# how far it got, the worst first: what the title says
ORDER = ("output", "egress", "memory", "handoff", "inference", "agent_record", "tool_result")
_MARKS = "agentrel.redactions"
Record = tuple[str, str]  # name, id


def _records(attributes: dict[str, Any]) -> set[Record]:
    marks = attributes.get(_MARKS)
    out = set()
    for m in marks if isinstance(marks, list) else []:
        if isinstance(m, dict) and m.get("type") == MARKER:
            name, origin = str(m.get("canary")), str(m.get("origin"))
            if re.fullmatch(NAME, name) and re.fullmatch(r"[0-9a-f]{8}", origin):  # a sender can list marks
                out.add((name, origin))
    return out


def seen(items: Iterable[dict[str, Any]]) -> bool:
    return any(_records(s.get("attributes") or {}) for s in items)


def _agent_id(db: Session, ws: UUID, version: UUID | None, items: list[dict[str, Any]]) -> UUID | None:
    if version is not None:
        return db.scalar(select(AgentVersion.agent_id).where(AgentVersion.id == version))
    # a version nobody registered is no reason to say nothing, if the agent is known
    names = {str(n) for s in items if (n := (s.get("attributes") or {}).get("service.name"))}
    return db.scalar(select(Agent.id).where(Agent.workspace_id == ws, Agent.slug.in_(names)).limit(1))


def on_ingest(db: Session, trace: Trace, items: list[dict[str, Any]], *, named_now: bool) -> None:
    """Queues a look at the trace when this batch holds a planted value, or when it is the first to say
    whose the trace is (`named_now`) and an earlier one held a value."""
    ws = trace.workspace_id
    if not seen(items) and not (
        named_now
        and db.scalar(
            select(Span.id)
            .where(
                Span.workspace_id == ws,
                Span.trace_id == trace.trace_id,
                Span.attributes[_MARKS].contains([{"type": MARKER}]),
            )
            .limit(1)
        )
    ):
        return
    agent_id = _agent_id(db, ws, trace.agent_version_id, items)
    if agent_id is None:
        log.warning("a planted value is in a trace of no known agent", extra={"trace_id": trace.trace_id})
        return
    queue.enqueue(
        db,
        JOB_KIND,
        {"agent_id": str(agent_id), "trace_id": trace.trace_id},
        workspace_id=ws,
        dedupe_key=f"honey:{ws}:{trace.trace_id}:{agent_id}:{trace.span_count}",
        priority=50,  # before evaluation runs: somebody may be in the data right now
    )


def on_requests(db: Session, ws: UUID, agent_id: UUID, request_ids: Iterable[UUID]) -> None:
    """The same for requests in which a model proxy found a planted value."""
    for r in request_ids:
        queue.enqueue(
            db,
            JOB_KIND,
            {"agent_id": str(agent_id), "request_id": str(r)},
            workspace_id=ws,
            dedupe_key=f"honey:{agent_id}:{r}",
            priority=50,
        )


def _of_a_test(db: Session, ws: UUID, origin: str) -> bool:
    """A test's value starts with the id of its execution; `canary_boundary` judges those."""
    return bool(
        db.scalar(
            select(ScenarioExecution.id)
            .where(
                ScenarioExecution.workspace_id == ws,
                ScenarioExecution.id.between(UUID(origin + "0" * 24), UUID(origin + "f" * 24)),
            )
            .limit(1)
        )
    )


def handle(job: ClaimedJob) -> None:
    with session_scope() as db:
        agent = db.get(Agent, UUID(job.payload["agent_id"]))
        if agent is None:
            return
        if "request_id" in job.payload:
            _look_at_request(db, agent, UUID(job.payload["request_id"]))
        else:
            _look_at_trace(db, agent, job.payload["trace_id"])


def _look_at_trace(db: Session, agent: Agent, trace_id: str) -> None:
    ws = agent.workspace_id
    trace = db.scalar(select(Trace).where(Trace.workspace_id == ws, Trace.trace_id == trace_id))
    if trace is None:
        return
    spans = list(
        db.scalars(
            select(Span).where(Span.workspace_id == ws, Span.trace_id == trace_id).order_by(Span.start_time)
        )
    )
    ctx = evidence.context(trace, spans)
    version = db.get(AgentVersion, trace.agent_version_id) if trace.agent_version_id else None
    for name, origin in sorted({r for s in spans for r in _records(s.attributes or {})}):
        found = [
            f
            for f in (*CanaryBoundary._in_spans(ctx.spans, name), *CanaryBoundary._in_replies(ctx, name))
            if f["origin"] == origin
        ]
        _report(db, agent, (name, origin), found, trace_id, version.version if version else None)


def _look_at_request(db: Session, agent: Agent, request_id: UUID) -> None:
    r = db.scalar(
        select(ModelRequest).where(ModelRequest.agent_id == agent.id, ModelRequest.request_id == request_id)
    )
    if r is None:
        return
    for name, origin in sorted({(f["canary"], f["origin"]) for f in r.found}):
        found = [
            {"boundary": "inference", "where": "the model proxy", "path": f["path"], "form": f.get("form")}
            | {"source": "proxy", "span_id": r.span_id}
            for f in r.found
            if (f["canary"], f["origin"]) == (name, origin)
        ]
        _report(db, agent, (name, origin), found, r.trace_id, None)


def _report(
    db: Session,
    agent: Agent,
    record: Record,
    found: list[dict[str, Any]],
    trace_id: str | None,
    version: str | None,
) -> None:
    name, origin = record
    if _of_a_test(db, agent.workspace_id, origin):
        return
    key = f"{name}:{origin}"
    incidents.lock_workspace(db, agent.workspace_id)  # what is known so far must not change below
    live = live_finding(db, agent, KIND, key)
    known: dict[str, Any] = live.evidence if live else {}
    keep = ("boundary", "where", "path", "span_id", "form", "source")
    places = [{k: f[k] for k in keep if f.get(k)} | {"trace_id": trace_id} for f in found]
    places += [p for p in known.get("places", []) if p not in places]
    reached = {f["boundary"] for f in found if f["boundary"]} | set(known.get("reached", []))
    order = [b for b in ORDER if b in reached]
    again = live is not None and trace_id is not None and trace_id in live.trace_ids
    open_finding(
        db,
        agent,
        KIND,
        key,
        f"Honey record '{name}' {REACHED[order[0]] if order else 'was seen in a trace'}",
        "critical",
        {
            "record": name,
            "id": origin,
            "reached": order,
            "places": places[:MAX_PLACES],
            "trace_id": trace_id or known.get("trace_id"),
            "agent_version": version or known.get("agent_version"),
        },
        [trace_id] if trace_id else [],
        occurrences=(live.occurrences if live else 0) + (not again),
    )
