from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import bindparam, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, mcp_reviewer, reader, reviewer, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import NotFound
from agentrel_api.core.pagination import page
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.gateways.models import Gateway
from agentrel_api.modules.monitoring import budget, incidents, service, trend
from agentrel_api.modules.monitoring.models import Finding, Incident, Monitor, OnlineEvaluation

router = APIRouter(tags=["monitoring"])


def _monitor_out(m: Monitor, agent: Agent | None, stats: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": m.id,
        "slug": m.slug,
        "name": m.name,
        "description": m.description,
        "agent": {"id": m.agent_id, "slug": agent.slug, "name": agent.name} if agent else None,
        "enabled": m.enabled,
        "sample_rate": m.sample_rate,
        "ignore_roots": m.ignore_roots,
        "assertions": m.assertions,
        "severity": m.severity,
        "window_size": m.window_size,
        "baseline_size": m.baseline_size,
        "min_increase": m.min_increase,
        "max_failure_rate": m.max_failure_rate,
        "version": m.version,
        "created_by": m.created_by,
        "created_at": m.created_at,
        "updated_at": m.updated_at,
        **({"stats": stats} if stats is not None else {}),
    }


def _agents(db: Session, ids: set[UUID]) -> dict[UUID, Agent]:
    return {a.id: a for a in db.scalars(select(Agent).where(Agent.id.in_(ids)))} if ids else {}


def _versions(db: Session, ids: set[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    return dict(
        db.execute(select(AgentVersion.id, AgentVersion.version).where(AgentVersion.id.in_(ids))).all()
    )


@router.get("/monitors")
def list_monitors(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    ms = db.scalars(
        select(Monitor).where(Monitor.workspace_id == p.workspace_id).order_by(Monitor.created_at.desc())
    ).all()
    agents = _agents(db, {m.agent_id for m in ms})
    stats = service.monitor_stats(db, [m.id for m in ms])
    return {"items": [_monitor_out(m, agents.get(m.agent_id), stats.get(m.id)) for m in ms]}


@router.post("/monitors", status_code=201)
def create_monitor(body: service.MonitorIn, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    m = service.create_monitor(db, p, body)
    db.commit()
    return _monitor_out(m, db.get(Agent, m.agent_id), service.monitor_stats(db, [m.id])[m.id])


@router.get("/monitors/{ref}")
def get_monitor(ref: str, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    m = service.get_monitor(db, p, ref)
    return _monitor_out(m, db.get(Agent, m.agent_id), service.monitor_stats(db, [m.id])[m.id])


@router.patch("/monitors/{ref}")
def update_monitor(
    ref: str, body: service.MonitorPatch, db: Session = Depends(get_db), p: Principal = Depends(writer)
):
    m = service.update_monitor(db, p, service.get_monitor(db, p, ref), body)
    db.commit()
    return _monitor_out(m, db.get(Agent, m.agent_id), service.monitor_stats(db, [m.id])[m.id])


def _evaluation_out(
    e: OnlineEvaluation, versions: dict[UUID, str], monitor: Monitor | None = None
) -> dict[str, Any]:
    return {
        "id": e.id,
        "monitor_id": e.monitor_id,
        **({"monitor": {"slug": monitor.slug, "name": monitor.name}} if monitor else {}),
        "monitor_version": e.monitor_version,
        "trace_id": e.trace_id,
        "agent_version": versions.get(e.agent_version_id) if e.agent_version_id else None,
        "trace_started_at": e.trace_started_at,
        "status": e.status,
        "checks": e.checks,
        "revision": e.revision,
        "span_count": e.span_count,
        "trace_complete": e.trace_complete,
        "created_at": e.created_at,
    }


@router.get("/monitors/{ref}/trend")
def monitor_trend(
    ref: str,
    window: str = "24h",
    version: int | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """The failure rate of one monitor version (the current one by default) per time bucket
    over `window` (24h, 7d or 30d), with 95% intervals, the agent versions seen and the
    findings opened in the window."""
    return trend.trend(db, service.get_monitor(db, p, ref), window, version)


@router.get("/monitors/{ref}/budget")
def monitor_budget(ref: str, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """How much of the failures a monitor allows in 30 days are used (ADR-0053); null without a
    `max_failure_rate`. Counted since the monitor's checks last changed."""
    return budget.status(db, service.get_monitor(db, p, ref))


@router.get("/monitors/{ref}/evaluations")
def list_evaluations(
    ref: str,
    status: Literal["passed", "failed", "inconclusive", "error"] | None = None,
    cursor: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    m = service.get_monitor(db, p, ref)
    q = select(OnlineEvaluation).where(OnlineEvaluation.monitor_id == m.id, service.current_only())
    if status:
        # written into the SQL: with a parameter, a prepared plan could not use the partial index
        q = q.where(OnlineEvaluation.status == bindparam("status", status, literal_execute=True))
    rows, nxt = page(db, q, OnlineEvaluation.created_at, OnlineEvaluation.id, cursor, limit)
    versions = _versions(db, {r.agent_version_id for r in rows if r.agent_version_id})
    return {"items": [_evaluation_out(r, versions) for r in rows], "next_cursor": nxt}


@router.get("/online-evaluations")
def evaluations_of_trace(
    trace_id: str, history: bool = False, db: Session = Depends(get_db), p: Principal = Depends(reader)
):
    """The monitors' checks of one trace (shown on the trace page): the newest revision of
    each, or with `history` every revision, newest first."""
    q = (
        select(OnlineEvaluation, Monitor)
        .join(Monitor, Monitor.id == OnlineEvaluation.monitor_id)
        .where(OnlineEvaluation.workspace_id == p.workspace_id, OnlineEvaluation.trace_id == trace_id.lower())
        .order_by(Monitor.slug, OnlineEvaluation.revision.desc())
    )
    if not history:
        q = q.where(service.current_only())
    rows = db.execute(q).all()
    versions = _versions(db, {e.agent_version_id for e, _ in rows if e.agent_version_id})
    return {"items": [_evaluation_out(e, versions, m) for e, m in rows]}


def _evaluation(db: Session, p: Principal, evaluation_id: UUID) -> OnlineEvaluation:
    e = db.scalar(
        select(OnlineEvaluation).where(
            OnlineEvaluation.id == evaluation_id, OnlineEvaluation.workspace_id == p.workspace_id
        )
    )
    if e is None:
        raise NotFound("online evaluation not found")
    return e


@router.get("/online-evaluations/{evaluation_id}/regression-draft")
def regression_draft(evaluation_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return service.regression_draft(db, p, _evaluation(db, p, evaluation_id))


def _incident_ref(i: Incident | None) -> dict[str, Any] | None:
    return {"id": i.id, "number": i.number, "ref": incidents.ref(i), "status": i.status} if i else None


def _incidents_of(db: Session, rows: Any) -> dict[UUID, Incident]:
    ids = {f.incident_id for f in rows if f.incident_id}
    return {i.id: i for i in db.scalars(select(Incident).where(Incident.id.in_(ids)))} if ids else {}


def _finding_out(
    f: Finding,
    monitor: Monitor | None,
    agent: Agent | None,
    evaluations: dict[str, UUID] | None = None,
    incident: Incident | None = None,
    gateway: Gateway | None = None,
) -> dict[str, Any]:
    return {
        "id": f.id,
        "kind": f.kind,
        "key": f.key,
        "title": f.title,
        "severity": f.severity,
        "status": f.status,
        "monitor": {"id": f.monitor_id, "slug": monitor.slug, "name": monitor.name} if monitor else None,
        # a tool gateway's receipt chain (ADR-0021) is the source of findings without a monitor
        "gateway": {"id": f.gateway_id, "name": gateway.name} if gateway else None,
        "agent": {"id": f.agent_id, "slug": agent.slug, "name": agent.name} if agent else None,
        "first_seen_at": f.first_seen_at,
        "last_seen_at": f.last_seen_at,
        "occurrences": f.occurrences,
        "trace_ids": f.trace_ids,
        "evidence": f.evidence,
        "resolution": f.resolution,
        "incident": _incident_ref(incident),
        # the failed checks of the sample traces, so each can become a regression test
        **(
            {"evaluations": {t: evaluations[t] for t in f.trace_ids if t in evaluations}}
            if evaluations
            else {}
        ),
    }


@router.get("/findings")
def list_findings(
    status: Literal["open", "acknowledged", "resolved", "live"] | None = None,
    agent: str | None = None,
    gateway: UUID | None = None,
    cursor: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    q = select(Finding).where(Finding.workspace_id == p.workspace_id)
    if gateway:
        q = q.where(Finding.gateway_id == gateway)
    if status == "live":
        q = q.where(Finding.status != "resolved")
    elif status:
        q = q.where(Finding.status == status)
    if agent:
        q = q.join(Agent, Agent.id == Finding.agent_id).where(Agent.slug == agent)
    rows, nxt = page(
        db, q, Finding.last_seen_at, Finding.id, cursor, limit, key=lambda f: (f.last_seen_at, f.id)
    )
    monitors = {
        m.id: m for m in db.scalars(select(Monitor).where(Monitor.id.in_({f.monitor_id for f in rows})))
    }
    agents = _agents(db, {f.agent_id for f in rows})
    incs = _incidents_of(db, rows)
    gateways = _gateways(db, rows)
    return {
        "items": [
            _finding_out(
                f,
                monitors.get(f.monitor_id),  # type: ignore[arg-type]
                agents.get(f.agent_id),
                incident=incs.get(f.incident_id),  # type: ignore[arg-type]
                gateway=gateways.get(f.gateway_id),  # type: ignore[arg-type]
            )
            for f in rows
        ],
        "next_cursor": nxt,
    }


@router.get("/findings/{finding_id}")
def get_finding(finding_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    f = service.get_finding(db, p, finding_id)
    evaluations = dict(
        db.execute(
            select(OnlineEvaluation.trace_id, OnlineEvaluation.id)
            .where(
                OnlineEvaluation.monitor_id == f.monitor_id,
                OnlineEvaluation.trace_id.in_(f.trace_ids or []),
                OnlineEvaluation.status == "failed",
            )
            .order_by(OnlineEvaluation.revision)  # the newest failed revision of each trace wins
        ).all()
    )
    return _out_one(db, f, evaluations)


def _gateways(db: Session, rows: Any) -> dict[UUID, Gateway]:
    ids = {f.gateway_id for f in rows if f.gateway_id}
    return {g.id: g for g in db.scalars(select(Gateway).where(Gateway.id.in_(ids)))} if ids else {}


def _out_one(db: Session, f: Finding, evaluations: dict[str, UUID] | None = None) -> dict[str, Any]:
    return _finding_out(
        f,
        db.get(Monitor, f.monitor_id) if f.monitor_id else None,
        db.get(Agent, f.agent_id),
        evaluations,
        db.get(Incident, f.incident_id) if f.incident_id else None,
        db.get(Gateway, f.gateway_id) if f.gateway_id else None,
    )


class FindingNote(BaseModel):
    note: str = Field(default="", max_length=2000)


class FindingResolve(FindingNote):
    scenario_id: UUID | None = None


@router.post("/findings/{finding_id}/acknowledge")
def acknowledge(
    finding_id: UUID, body: FindingNote, db: Session = Depends(get_db), p: Principal = Depends(mcp_reviewer)
):
    f = service.acknowledge(db, p, service.get_finding(db, p, finding_id), body.note)
    db.commit()
    return _out_one(db, f)


@router.post("/findings/{finding_id}/resolve")
def resolve(
    finding_id: UUID,
    body: FindingResolve,
    db: Session = Depends(get_db),
    p: Principal = Depends(mcp_reviewer),
):
    f = service.resolve(db, p, service.get_finding(db, p, finding_id), body.note, body.scenario_id)
    db.commit()
    return _out_one(db, f)


# ----------------------------------------------------------------------------- incidents (ADR-0020)


def _incident_full(db: Session, i: Incident) -> dict[str, Any]:
    findings = db.scalars(
        select(Finding).where(Finding.incident_id == i.id).order_by(Finding.first_seen_at, Finding.id)
    ).all()
    monitors = {
        m.id: m for m in db.scalars(select(Monitor).where(Monitor.id.in_({f.monitor_id for f in findings})))
    }
    agent = db.get(Agent, i.agent_id)
    live = sum(f.status != "resolved" for f in findings)
    gateways = _gateways(db, findings)
    return {
        **incidents.out(i, agent, (len(findings), live)),
        "findings": [
            _finding_out(
                f,
                monitors.get(f.monitor_id),  # type: ignore[arg-type]
                agent,
                incident=i,
                gateway=gateways.get(f.gateway_id),  # type: ignore[arg-type]
            )
            for f in findings
        ],
        "events": incidents.events(db, i),
        "related": incidents.related(db, i),
    }


def _saved(db: Session, i: Incident) -> dict[str, Any]:
    db.commit()
    db.refresh(i)
    return incidents.out(i, db.get(Agent, i.agent_id), incidents.finding_counts(db, [i.id]).get(i.id, (0, 0)))


@router.get("/incidents")
def list_incidents(
    status: Literal["open", "acknowledged", "mitigated", "resolved", "live"] | None = None,
    agent: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Newest first, paged with `cursor`. `live`: not resolved."""
    q = select(Incident).where(Incident.workspace_id == p.workspace_id)
    if status == "live":
        q = q.where(Incident.status != "resolved")
    elif status:
        q = q.where(Incident.status == status)
    if agent:
        q = q.join(Agent, Agent.id == Incident.agent_id).where(Agent.slug == agent)
    rows, nxt = page(db, q, Incident.opened_at, Incident.id, cursor, limit, key=lambda i: (i.opened_at, i.id))
    agents = _agents(db, {i.agent_id for i in rows})
    counts = incidents.finding_counts(db, [i.id for i in rows])
    return {
        "items": [incidents.out(i, agents.get(i.agent_id), counts.get(i.id, (0, 0))) for i in rows],
        "next_cursor": nxt,
    }


@router.post("/incidents", status_code=201)
def create_incident(
    body: incidents.IncidentIn, db: Session = Depends(get_db), p: Principal = Depends(reviewer)
):
    return _saved(db, incidents.create(db, p, body))


@router.get("/incidents/{key}")
def get_incident(key: str, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """`key`: the id, `INC-7` or `7`."""
    return _incident_full(db, incidents.get(db, p, key))


@router.patch("/incidents/{key}")
def update_incident(
    key: str, body: incidents.IncidentPatch, db: Session = Depends(get_db), p: Principal = Depends(reviewer)
):
    return _saved(db, incidents.update(db, p, incidents.get(db, p, key), body))


@router.post("/incidents/{key}/acknowledge")
def acknowledge_incident(
    key: str, body: incidents.Note, db: Session = Depends(get_db), p: Principal = Depends(reviewer)
):
    return _saved(db, incidents.acknowledge(db, p, incidents.get(db, p, key), body.note))


@router.post("/incidents/{key}/mitigate")
def mitigate_incident(
    key: str, body: incidents.Note, db: Session = Depends(get_db), p: Principal = Depends(reviewer)
):
    return _saved(db, incidents.mitigate(db, p, incidents.get(db, p, key), body.note))


@router.post("/incidents/{key}/resolve")
def resolve_incident(
    key: str, body: incidents.Resolve, db: Session = Depends(get_db), p: Principal = Depends(reviewer)
):
    return _saved(db, incidents.resolve(db, p, incidents.get(db, p, key), body))


@router.post("/incidents/{key}/notes")
def add_incident_note(
    key: str, body: incidents.Note, db: Session = Depends(get_db), p: Principal = Depends(reviewer)
):
    return _saved(db, incidents.add_note(db, p, incidents.get(db, p, key), body.note))


@router.post("/incidents/{key}/findings")
def add_incident_findings(
    key: str, body: incidents.FindingIds, db: Session = Depends(get_db), p: Principal = Depends(reviewer)
):
    return _saved(db, incidents.add_findings(db, p, incidents.get(db, p, key), body.finding_ids))


@router.delete("/incidents/{key}/findings/{finding_id}")
def remove_incident_finding(
    key: str, finding_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reviewer)
):
    return _saved(db, incidents.remove_finding(db, p, incidents.get(db, p, key), finding_id))
