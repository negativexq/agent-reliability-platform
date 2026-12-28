"""Incidents (R-INC §32, ADR-0020): the findings of one agent grouped for follow-up, with an
owner, a status and an append-only timeline.

New findings are grouped automatically (`finding_opened`): they join the agent's live incident,
or a high or critical one opens an incident. People acknowledge, mitigate and resolve incidents,
assign an owner, write notes and move findings between incidents.
"""

import re
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, aliased

from agentrel_api.core.auth import Principal
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import utcnow
from agentrel_api.core.errors import Conflict, NotFound, ValidationFailed
from agentrel_api.modules.agents.models import Agent
from agentrel_api.modules.alerts import service as alerts
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.monitoring.models import Finding, Incident, IncidentEvent

SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
OPENS_INCIDENT = {"high", "critical"}  # lower findings only join a live incident
LIVE = ("open", "acknowledged", "mitigated")
Severity = Literal["low", "medium", "high", "critical"]
_REF = re.compile(r"^(?:INC-)?(\d{1,9})$", re.IGNORECASE)


# ----------------------------------------------------------------------------- schemas


class IncidentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=300)
    summary: str = Field(default="", max_length=10000)
    severity: Severity | None = None  # default: the worst of its findings
    finding_ids: list[UUID] = Field(default_factory=list, max_length=100)
    agent: str | None = None  # slug or id; needed only without findings
    owner: str | None = None


class IncidentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=300)
    summary: str | None = Field(default=None, max_length=10000)
    severity: Severity | None = None
    owner: str | None = None  # "" or null clears it


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=5000)


class Resolve(Note):
    root_cause: str = Field(default="", max_length=5000)
    resolve_findings: bool = False


class FindingIds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    finding_ids: list[UUID] = Field(min_length=1, max_length=100)


# ----------------------------------------------------------------------------- helpers


def ref(i: Incident) -> str:
    return f"INC-{i.number}"


def lock_workspace(db: Session, workspace_id: UUID) -> None:
    """Serialises incident and finding changes in a workspace until the transaction ends.

    Lock order, everywhere: this lock, then the incident, then its findings. A transaction
    that may lock an incident takes it before locking any incident or finding row: the
    worker before it updates or opens a finding (`service._open`), a person before the
    incident (`_locked`) or the findings they group (`create`). Two such transactions then
    queue on this lock instead of each holding a row the other waits for. Re-entrant."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"incidents:{workspace_id}"})


def _event(db: Session, i: Incident, actor: str, kind: str, **data: Any) -> None:
    db.add(IncidentEvent(workspace_id=i.workspace_id, incident_id=i.id, actor=actor, kind=kind, data=data))


def _actor(p: Principal | None) -> str:
    return p.email if p else "system"


def _finding_ref(f: Finding) -> dict[str, Any]:
    return {"finding_id": str(f.id), "title": f.title, "severity": f.severity, "finding_kind": f.kind}


def _raise_severity(db: Session, i: Incident, f: Finding, actor: str) -> None:
    if SEVERITY_RANK[f.severity] > SEVERITY_RANK[i.severity]:
        _event(
            db,
            i,
            actor,
            "severity_changed",
            **{"from": i.severity, "to": f.severity, "finding_id": str(f.id)},
        )
        i.severity = f.severity


def _create(
    db: Session,
    workspace_id: UUID,
    agent_id: UUID,
    title: str,
    severity: str,
    actor: str,
    p: Principal | None,
    summary: str = "",
    owner: str | None = None,
) -> Incident:
    lock_workspace(db, workspace_id)
    number = (
        db.scalar(select(func.max(Incident.number)).where(Incident.workspace_id == workspace_id)) or 0
    ) + 1
    now = utcnow()
    i = Incident(
        workspace_id=workspace_id,
        number=number,
        agent_id=agent_id,
        title=title[:300],
        summary=summary,
        severity=severity,
        status="open",
        owner=owner,
        opened_at=now,
        created_by=actor,
        updated_at=now,
    )
    db.add(i)
    db.flush()
    return i


def _opened(db: Session, i: Incident, actor: str, p: Principal | None, findings: list[Finding]) -> None:
    _event(
        db,
        i,
        actor,
        "opened",
        title=i.title,
        severity=i.severity,
        findings=[_finding_ref(f) for f in findings],
    )
    record(
        db,
        p,
        "incident.opened",
        "incident",
        i.id,
        workspace_id=i.workspace_id,
        data={"ref": ref(i), "severity": i.severity, "findings": [str(f.id) for f in findings]},
    )
    emit(db, i, "incident.opened")


# ----------------------------------------------------------------------------- automatic grouping


def finding_opened(db: Session, f: Finding) -> Incident | None:
    """A new finding joins its agent's live incident, or a high or critical one opens one.
    Called in the transaction that opened the finding."""
    lock_workspace(db, f.workspace_id)
    live = db.scalar(
        select(Incident)
        .where(Incident.agent_id == f.agent_id, Incident.status.in_(LIVE))
        .order_by(Incident.opened_at.desc(), Incident.number.desc())
        .limit(1)
        .with_for_update()
    )
    if live is None:
        if f.severity not in OPENS_INCIDENT:
            return None
        i = _create(db, f.workspace_id, f.agent_id, f.title, f.severity, "system", None)
        f.incident_id = i.id
        _opened(db, i, "system", None, [f])
        return i
    f.incident_id = live.id
    _event(db, live, "system", "finding_added", **_finding_ref(f))
    _raise_severity(db, live, f, "system")
    if live.status == "mitigated":
        live.status, live.mitigated_at = "open", None
        _event(db, live, "system", "reopened", reason="a new finding while mitigated", finding_id=str(f.id))
        record(db, None, "incident.reopened", "incident", live.id, workspace_id=live.workspace_id)
    live.updated_at = utcnow()
    return live


def finding_changed(db: Session, p: Principal, f: Finding, kind: str, note: str = "") -> None:
    """A person acknowledged or resolved a finding that is part of an incident."""
    if f.incident_id is None:
        return
    i = db.get(Incident, f.incident_id)
    if i is not None:
        _event(db, i, _actor(p), kind, **_finding_ref(f), note=note)


# ----------------------------------------------------------------------------- reading


def get(db: Session, p: Principal, key: str) -> Incident:
    q = select(Incident).where(Incident.workspace_id == p.workspace_id)
    m = _REF.match(key.strip())
    if m:
        q = q.where(Incident.number == int(m.group(1)))
    else:
        try:
            q = q.where(Incident.id == UUID(key))
        except ValueError:
            raise NotFound("incident not found") from None
    i = db.scalar(q)
    if i is None:
        raise NotFound("incident not found")
    return i


def _locked(db: Session, i: Incident) -> Incident:
    lock_workspace(db, i.workspace_id)
    db.refresh(i, with_for_update=True)
    return i


def finding_counts(db: Session, ids: list[UUID]) -> dict[UUID, tuple[int, int]]:
    """Per incident: (findings, live findings)."""
    rows = db.execute(
        select(
            Finding.incident_id,
            func.count(),
            func.count().filter(Finding.status != "resolved"),
        )
        .where(Finding.incident_id.in_(ids))
        .group_by(Finding.incident_id)
    ).all()
    return {r[0]: (r[1], r[2]) for r in rows if r[0] is not None}


def out(i: Incident, agent: Agent | None, counts: tuple[int, int] = (0, 0)) -> dict[str, Any]:
    return {
        "id": i.id,
        "number": i.number,
        "ref": ref(i),
        "title": i.title,
        "summary": i.summary,
        "severity": i.severity,
        "status": i.status,
        "owner": i.owner,
        "agent": {"id": i.agent_id, "slug": agent.slug, "name": agent.name} if agent else None,
        "opened_at": i.opened_at,
        "acknowledged_at": i.acknowledged_at,
        "mitigated_at": i.mitigated_at,
        "resolved_at": i.resolved_at,
        "updated_at": i.updated_at,
        "created_by": i.created_by,
        "resolution": i.resolution,
        "findings_count": counts[0],
        "live_findings": counts[1],
    }


RELATED_SHOWN = 5


def related(db: Session, i: Incident) -> dict[str, dict[str, Any]]:
    """The agent's other incidents about the same thing: one of their findings has the source, kind and key
    of one of this incident's. `before` are the earlier ones and `after` those that came since, the nearest
    first. Read each time, so findings that people move between incidents count where they are now."""
    mine, theirs = aliased(Finding), aliased(Finding)
    same = (
        select(theirs.incident_id)
        .join(
            mine,
            (mine.kind == theirs.kind)
            & (mine.key == theirs.key)
            & mine.monitor_id.is_not_distinct_from(theirs.monitor_id)
            & mine.gateway_id.is_not_distinct_from(theirs.gateway_id),
        )
        .where(mine.incident_id == i.id, theirs.incident_id == Incident.id)
        .exists()
    )
    out: dict[str, dict[str, Any]] = {}
    for name, side, order in (
        ("before", Incident.number < i.number, Incident.number.desc()),
        ("after", Incident.number > i.number, Incident.number.asc()),
    ):
        rows = db.execute(
            select(Incident, func.count().over())
            .where(Incident.agent_id == i.agent_id, side, same)
            .order_by(order)
            .limit(RELATED_SHOWN)
        ).all()
        out[name] = {
            "count": rows[0][1] if rows else 0,
            "items": [
                {
                    "id": o.id,
                    "ref": ref(o),
                    "title": o.title,
                    "status": o.status,
                    "opened_at": o.opened_at,
                    "resolved_at": o.resolved_at,
                    "note": (o.resolution or {}).get("note"),
                    "root_cause": (o.resolution or {}).get("root_cause") or None,
                }
                for o, _ in rows
            ],
        }
    return out


def events(db: Session, i: Incident) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(IncidentEvent)
        .where(IncidentEvent.incident_id == i.id)
        .order_by(IncidentEvent.created_at, IncidentEvent.id)
    ).all()
    return [{"id": e.id, "at": e.created_at, "actor": e.actor, "kind": e.kind, "data": e.data} for e in rows]


# ----------------------------------------------------------------------------- changes by people


def _member(db: Session, workspace_id: UUID, email: str) -> str:
    from agentrel_api.modules.identity.models import Membership, User

    found = db.scalar(
        select(User.email)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == workspace_id, func.lower(User.email) == email.strip().lower())
    )
    if found is None:
        raise ValidationFailed(f"{email} is not a member of this workspace")
    return found


def _agent(db: Session, p: Principal, key: str) -> Agent:
    q = select(Agent).where(Agent.workspace_id == p.workspace_id)
    try:
        q = q.where(Agent.id == UUID(key))
    except ValueError:
        q = q.where(Agent.slug == key)
    a = db.scalar(q)
    if a is None:
        raise NotFound("agent not found")
    return a


def _findings_to_add(db: Session, p: Principal, ids: list[UUID], agent_id: UUID | None) -> list[Finding]:
    rows = db.scalars(
        select(Finding)
        .where(Finding.workspace_id == p.workspace_id, Finding.id.in_(ids))
        .order_by(Finding.first_seen_at)
        .with_for_update()
    ).all()
    if len(rows) != len(set(ids)):
        raise NotFound("finding not found")
    agents = {f.agent_id for f in rows} | ({agent_id} if agent_id else set())
    if len(agents) > 1:
        raise ValidationFailed("an incident groups findings of one agent")
    taken = [f for f in rows if f.incident_id is not None]
    if taken:
        raise Conflict(f"{len(taken)} finding(s) are already part of an incident; remove them from it first")
    return list(rows)


def create(db: Session, p: Principal, body: IncidentIn) -> Incident:
    lock_workspace(db, p.workspace_id)  # before the findings it groups (lock order)
    agent_id = _agent(db, p, body.agent).id if body.agent else None
    findings = _findings_to_add(db, p, body.finding_ids, agent_id)
    if agent_id is None:
        if not findings:
            raise ValidationFailed("name the agent, or start from its findings")
        agent_id = findings[0].agent_id
    worst: str = max((f.severity for f in findings), key=lambda s: SEVERITY_RANK[s], default="medium")
    severity: str = body.severity or worst
    owner = _member(db, p.workspace_id, body.owner) if body.owner else None
    i = _create(db, p.workspace_id, agent_id, body.title.strip(), severity, p.email, p, body.summary, owner)
    for f in findings:
        f.incident_id = i.id
    _opened(db, i, p.email, p, findings)
    if owner:
        _event(db, i, p.email, "owner_changed", **{"from": None, "to": owner})
    return i


def _not_resolved(i: Incident) -> None:
    if i.status == "resolved":
        raise Conflict(f"{ref(i)} is resolved; a recurrence opens a new incident")


def update(db: Session, p: Principal, i: Incident, body: IncidentPatch) -> Incident:
    i = _locked(db, i)
    _not_resolved(i)
    given = body.model_fields_set
    changes: dict[str, Any] = {}
    if body.title is not None and body.title.strip() != i.title:
        _event(db, i, p.email, "title_changed", **{"from": i.title, "to": body.title.strip()})
        changes["title"] = i.title = body.title.strip()
    if body.summary is not None and body.summary != i.summary:
        _event(db, i, p.email, "summary_changed", summary=body.summary)
        changes["summary"] = i.summary = body.summary
    if body.severity is not None and body.severity != i.severity:
        _event(db, i, p.email, "severity_changed", **{"from": i.severity, "to": body.severity})
        changes["severity"] = i.severity = body.severity
    if "owner" in given:
        owner = _member(db, i.workspace_id, body.owner) if body.owner else None
        if owner != i.owner:
            _event(db, i, p.email, "owner_changed", **{"from": i.owner, "to": owner})
            changes["owner"] = i.owner = owner
    if changes:
        i.updated_at = utcnow()
        record(db, p, "incident.updated", "incident", i.id, data=changes)
    return i


def acknowledge(db: Session, p: Principal, i: Incident, note: str) -> Incident:
    i = _locked(db, i)
    if i.status != "open":
        raise Conflict(f"{ref(i)} is {i.status}")
    now = utcnow()
    i.status, i.acknowledged_at, i.updated_at = "acknowledged", now, now
    _event(db, i, p.email, "acknowledged", note=note.strip())
    if i.owner is None:  # whoever picks it up owns it until someone else is named
        i.owner = p.email
        _event(db, i, p.email, "owner_changed", **{"from": None, "to": p.email})
    record(db, p, "incident.acknowledged", "incident", i.id, data={"note": note.strip()})
    return i


def mitigate(db: Session, p: Principal, i: Incident, note: str) -> Incident:
    i = _locked(db, i)
    if i.status not in ("open", "acknowledged"):
        raise Conflict(f"{ref(i)} is {i.status}")
    now = utcnow()
    i.status, i.mitigated_at, i.updated_at = "mitigated", now, now
    i.acknowledged_at = i.acknowledged_at or now
    _event(db, i, p.email, "mitigated", note=note.strip())
    record(db, p, "incident.mitigated", "incident", i.id, data={"note": note.strip()})
    return i


def resolve(db: Session, p: Principal, i: Incident, body: Resolve) -> Incident:
    from agentrel_api.modules.monitoring import service

    i = _locked(db, i)
    _not_resolved(i)
    note = body.note.strip()
    if not note:
        raise ValidationFailed("say how it was resolved")
    live = db.scalars(
        select(Finding)
        .where(Finding.incident_id == i.id, Finding.status != "resolved")
        .order_by(Finding.first_seen_at)
        .with_for_update()
    ).all()
    if live and not body.resolve_findings:
        raise Conflict(
            f"{ref(i)} has {len(live)} live finding(s); resolve them, or ask to resolve them with this note"
        )
    for f in live:
        service.resolve(db, p, f, note, None)
    now = utcnow()
    i.status, i.resolved_at, i.updated_at = "resolved", now, now
    i.acknowledged_at = i.acknowledged_at or now
    i.resolution = {
        "resolved_by": p.email,
        "resolved_at": now.isoformat(),
        "note": note,
        "root_cause": body.root_cause.strip(),
        "findings_resolved": [str(f.id) for f in live],
    }
    _event(
        db, i, p.email, "resolved", note=note, root_cause=body.root_cause.strip(), findings_resolved=len(live)
    )
    record(db, p, "incident.resolved", "incident", i.id, data={"note": note, "findings_resolved": len(live)})
    emit(db, i, "incident.resolved")
    return i


def add_note(db: Session, p: Principal, i: Incident, note: str) -> Incident:
    if not note.strip():
        raise ValidationFailed("the note is empty")
    i = _locked(db, i)
    _event(db, i, p.email, "note", note=note.strip())
    i.updated_at = utcnow()
    return i


def add_findings(db: Session, p: Principal, i: Incident, ids: list[UUID]) -> Incident:
    i = _locked(db, i)
    _not_resolved(i)
    for f in _findings_to_add(db, p, ids, i.agent_id):
        f.incident_id = i.id
        _event(db, i, p.email, "finding_added", **_finding_ref(f))
        _raise_severity(db, i, f, p.email)
    i.updated_at = utcnow()
    record(db, p, "incident.findings_added", "incident", i.id, data={"findings": [str(x) for x in ids]})
    return i


def remove_finding(db: Session, p: Principal, i: Incident, finding_id: UUID) -> Incident:
    i = _locked(db, i)
    _not_resolved(i)
    f = db.scalar(
        select(Finding).where(Finding.id == finding_id, Finding.incident_id == i.id).with_for_update()
    )
    if f is None:
        raise NotFound("the finding is not part of this incident")
    f.incident_id = None
    _event(db, i, p.email, "finding_removed", **_finding_ref(f))
    i.updated_at = utcnow()
    record(db, p, "incident.finding_removed", "incident", i.id, data={"finding": str(f.id)})
    return i


# ----------------------------------------------------------------------------- alerts


def payload(db: Session, i: Incident) -> dict[str, Any]:
    agent = db.get(Agent, i.agent_id)
    counts = finding_counts(db, [i.id]).get(i.id, (0, 0))
    before = related(db, i)["before"]
    return {
        "incident": {
            "id": str(i.id),
            "ref": ref(i),
            "title": i.title,
            "severity": i.severity,
            "status": i.status,
            "owner": i.owner,
            "opened_at": _iso(i.opened_at),
            "resolved_at": _iso(i.resolved_at),
            "findings": counts[0],
            "agent": {"id": str(agent.id), "slug": agent.slug, "name": agent.name} if agent else None,
            "resolution": i.resolution,
            "happened_before": {"count": before["count"], "refs": [o["ref"] for o in before["items"]]},
        },
        "url": f"{get_settings().console_url.rstrip('/')}/incidents/{i.id}",
    }


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


def emit(db: Session, i: Incident, event_type: str) -> int:
    db.flush()  # findings linked in this transaction count
    return alerts.emit(
        db,
        i.workspace_id,
        event_type,
        resource_type="incident",
        resource_id=i.id,
        severity=i.severity,
        agent_id=i.agent_id,
        payload=payload(db, i),
    )
