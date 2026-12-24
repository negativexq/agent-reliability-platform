"""Alert channels, rules and delivery (ADR-0019).

`emit()` runs inside the transaction that changes the resource (outbox): it writes one
delivery per matching channel and enqueues the job that sends it. What people read (Slack, e-mail)
is kept readable: after `alert_burst` messages in a window the rest of it becomes one, the digest.
"""

import logging
import re
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.core.errors import Conflict, NotFound, ValidationFailed
from agentrel_api.modules.alerts.models import AlertChannel, AlertDelivery, AlertRule
from agentrel_api.modules.alerts.senders import (
    SECRET_REF,
    DeliveryError,
    check_alert_url,
    digest_title,
    key_title,
    send,
)
from agentrel_api.modules.audit.service import record
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

log = logging.getLogger("agentrel.alerts")

EVENTS = {
    "finding.opened": "A production finding opened (a critical violation or a failure-rate regression)",
    "finding.acknowledged": "Someone acknowledged a finding",
    "finding.resolved": "A finding was resolved",
    "incident.opened": "An incident opened: findings of an agent grouped for follow-up",
    "incident.resolved": "An incident was resolved",
    "deployment.unhealthy": "A serving deployment failed its health check",
    "deployment.rolled_back": "The platform rolled a deployment back by itself",
    "key.ending": "An API key or a gateway's signing key ends within two weeks, and again on its last day",
}
DIGEST = "alert.digest"
DIGEST_LINES = 20  # the most severe; the rest is a number and a link
SEVERITIES = ("low", "medium", "high", "critical")
SLUG = r"^[a-z0-9][a-z0-9\-]{1,63}$"
EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


# ----------------------------------------------------------------------------- schemas


class ChannelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(pattern=SLUG)
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["webhook", "slack", "email"]
    config: dict[str, Any]
    enabled: bool = True


class ChannelPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    config: dict[str, Any] | None = None
    enabled: bool | None = None


class RuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(pattern=SLUG)
    name: str = Field(min_length=1, max_length=200)
    channel_id: UUID
    events: list[str] = Field(min_length=1, max_length=20)
    min_severity: Literal["low", "medium", "high", "critical"] = "high"
    agent_ids: list[UUID] = Field(default_factory=list, max_length=200)
    enabled: bool = True

    @field_validator("events")
    @classmethod
    def _events(cls, v: list[str]) -> list[str]:
        return known_events(v)


def known_events(v: list[str]) -> list[str]:
    unknown = sorted(set(v) - set(EVENTS))
    if unknown:
        raise ValueError(f"unknown event(s) {unknown}; known: {sorted(EVENTS)}")
    return sorted(set(v))


class RulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    channel_id: UUID | None = None
    events: list[str] | None = Field(default=None, min_length=1, max_length=20)
    min_severity: Literal["low", "medium", "high", "critical"] | None = None
    agent_ids: list[UUID] | None = Field(default=None, max_length=200)
    enabled: bool | None = None

    @field_validator("events")
    @classmethod
    def _events(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else known_events(v)


def _ref(v: Any, field: str, required: bool) -> str | None:
    if v in (None, "") and not required:
        return None
    if not isinstance(v, str) or not SECRET_REF.match(v):
        raise ValidationFailed(f"{field} must be a secret reference 'secret:NAME' (never the secret itself)")
    return v


def validate_config(kind: str, cfg: dict[str, Any]) -> dict[str, Any]:
    if kind == "webhook":
        allowed = {"url", "signing_secret_ref"}
        url = cfg.get("url")
        if not isinstance(url, str) or not url:
            raise ValidationFailed("a webhook channel needs `url`")
        try:
            check_alert_url(url, resolve=False)  # DNS is checked again at send time
        except DeliveryError as exc:
            raise ValidationFailed(f"unsafe webhook URL: {exc}") from exc
        out: dict[str, Any] = {
            "url": url,
            "signing_secret_ref": _ref(cfg.get("signing_secret_ref"), "signing_secret_ref", False),
        }
    elif kind == "slack":
        allowed = {"url_ref"}
        out = {"url_ref": _ref(cfg.get("url_ref"), "url_ref", True)}
    else:
        allowed = {"to"}
        to = cfg.get("to")
        if isinstance(to, str):
            to = [x.strip() for x in re.split(r"[,;\s]+", to) if x.strip()]
        if not isinstance(to, list) or not to or len(to) > 20:
            raise ValidationFailed("an e-mail channel needs `to`: 1 to 20 addresses")
        bad = [a for a in to if not isinstance(a, str) or not EMAIL.match(a)]
        if bad:
            raise ValidationFailed(f"not an e-mail address: {bad[0]!r}")
        out = {"to": list(dict.fromkeys(to))}
    extra = sorted(set(cfg) - allowed)
    if extra:
        raise ValidationFailed(f"unknown {kind} setting(s) {extra}; allowed: {sorted(allowed)}")
    return out


# ----------------------------------------------------------------------------- read models


def destination(c: AlertChannel) -> str:
    cfg = c.config or {}
    if c.kind == "webhook":
        return cfg.get("url", "")
    if c.kind == "slack":
        return f"Slack webhook from {cfg.get('url_ref')}"
    return ", ".join(cfg.get("to") or [])


def channel_out(c: AlertChannel) -> dict[str, Any]:
    return {
        "id": c.id,
        "slug": c.slug,
        "name": c.name,
        "kind": c.kind,
        "config": c.config,
        "destination": destination(c),
        "enabled": c.enabled,
        "created_by": c.created_by,
        "created_at": c.created_at,
        "updated_at": c.updated_at,
    }


def rule_out(r: AlertRule, channels: dict[UUID, AlertChannel]) -> dict[str, Any]:
    ch = channels.get(r.channel_id)
    return {
        "id": r.id,
        "slug": r.slug,
        "name": r.name,
        "channel": {"id": ch.id, "slug": ch.slug, "name": ch.name, "kind": ch.kind, "enabled": ch.enabled}
        if ch
        else None,
        "events": r.events,
        "min_severity": r.min_severity,
        "agent_ids": r.agent_ids,
        "enabled": r.enabled,
        "created_by": r.created_by,
        "created_at": r.created_at,
        "updated_at": r.updated_at,
    }


def delivery_out(d: AlertDelivery, channels: dict[UUID, AlertChannel]) -> dict[str, Any]:
    ch = channels.get(d.channel_id)
    return {
        "id": d.id,
        "channel": {"id": ch.id, "slug": ch.slug, "name": ch.name, "kind": ch.kind} if ch else None,
        "rule_id": d.rule_id,
        "event_type": d.event_type,
        "resource_type": d.resource_type,
        "resource_id": d.resource_id,
        "severity": d.severity,
        "title": subject_title(d.payload),
        "status": d.status,
        "digest_id": d.digest_id,
        "attempts": d.attempts,
        "last_error": d.last_error,
        "response_status": d.response_status,
        "sent_at": d.sent_at,
        "created_at": d.created_at,
        "payload": d.payload,
    }


def subject_title(payload: dict[str, Any]) -> str:
    if payload.get("event") == "alert.test":
        return "Test alert"
    if payload.get("event") == DIGEST:
        return digest_title(payload["digest"]) if payload.get("digest") else "More alerts, being collected"
    if payload.get("incident"):
        i = payload["incident"]
        return f"{i.get('ref', '')} {i.get('title', '')}".strip()
    if d := payload.get("deployment"):
        return f"{d['agent']['slug']} {d['version']} in {d['environment']}: {d['reason']}"[:300]
    if k := payload.get("key"):
        return key_title(k)
    return str((payload.get("finding") or {}).get("title", ""))


def channels_by_id(db: Session, workspace_id: UUID) -> dict[UUID, AlertChannel]:
    return {
        c.id: c for c in db.scalars(select(AlertChannel).where(AlertChannel.workspace_id == workspace_id))
    }


# ----------------------------------------------------------------------------- channels and rules


def get_channel(db: Session, p: Principal, channel_id: UUID) -> AlertChannel:
    c = db.get(AlertChannel, channel_id)
    if c is None or c.workspace_id != p.workspace_id:
        raise NotFound("alert channel not found")
    return c


def get_rule(db: Session, p: Principal, rule_id: UUID) -> AlertRule:
    r = db.get(AlertRule, rule_id)
    if r is None or r.workspace_id != p.workspace_id:
        raise NotFound("alert rule not found")
    return r


def create_channel(db: Session, p: Principal, body: ChannelIn) -> AlertChannel:
    body.config = validate_config(body.kind, body.config)
    c = AlertChannel(
        workspace_id=p.workspace_id, created_by=p.email, updated_at=utcnow(), **body.model_dump()
    )
    db.add(c)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"alert channel '{body.slug}' already exists") from exc
    record(db, p, "alert_channel.create", "alert_channel", c.id, data=body.model_dump())
    db.commit()
    return c


def update_channel(db: Session, p: Principal, c: AlertChannel, body: ChannelPatch) -> AlertChannel:
    changes = body.model_dump(exclude_none=True)
    if "config" in changes:
        changes["config"] = validate_config(c.kind, changes["config"])
    before = {k: getattr(c, k) for k in changes}
    for k, v in changes.items():
        setattr(c, k, v)
    c.updated_at = utcnow()
    record(db, p, "alert_channel.update", "alert_channel", c.id, data={"before": before, "after": changes})
    db.commit()
    return c


def delete_channel(db: Session, p: Principal, c: AlertChannel) -> None:
    record(db, p, "alert_channel.delete", "alert_channel", c.id, data={"slug": c.slug, "kind": c.kind})
    db.delete(c)
    db.commit()


def _rule_refs(db: Session, p: Principal, channel_id: UUID | None, agent_ids: list[UUID] | None) -> None:
    from agentrel_api.modules.agents.models import Agent

    if channel_id is not None:
        get_channel(db, p, channel_id)
    if agent_ids:
        found = set(
            db.scalars(select(Agent.id).where(Agent.workspace_id == p.workspace_id, Agent.id.in_(agent_ids)))
        )
        missing = [str(a) for a in agent_ids if a not in found]
        if missing:
            raise NotFound(f"agent not found: {missing[0]}")


def create_rule(db: Session, p: Principal, body: RuleIn) -> AlertRule:
    _rule_refs(db, p, body.channel_id, body.agent_ids)
    data = body.model_dump(mode="json")
    r = AlertRule(
        workspace_id=p.workspace_id,
        created_by=p.email,
        updated_at=utcnow(),
        **{**data, "channel_id": body.channel_id},
    )
    db.add(r)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"alert rule '{body.slug}' already exists") from exc
    record(db, p, "alert_rule.create", "alert_rule", r.id, data=data)
    db.commit()
    return r


def update_rule(db: Session, p: Principal, r: AlertRule, body: RulePatch) -> AlertRule:
    _rule_refs(db, p, body.channel_id, body.agent_ids)
    changes = body.model_dump(mode="json", exclude_none=True)
    before = {k: getattr(r, k) for k in changes}
    for k, v in changes.items():
        setattr(r, k, UUID(v) if k == "channel_id" else v)
    r.updated_at = utcnow()
    record(db, p, "alert_rule.update", "alert_rule", r.id, data={"before": before, "after": changes})
    db.commit()
    return r


def delete_rule(db: Session, p: Principal, r: AlertRule) -> None:
    record(db, p, "alert_rule.delete", "alert_rule", r.id, data={"slug": r.slug})
    db.delete(r)
    db.commit()


# ----------------------------------------------------------------------------- emit (outbox)


def _rank(sev: str | None) -> int:
    return SEVERITIES.index(sev) if sev in SEVERITIES else -1


def _enqueue(
    db: Session, delivery_id: UUID, workspace_id: UUID, suffix: str = "", delay_s: float = 0
) -> None:
    queue.enqueue(
        db,
        "alert.deliver",
        {"delivery_id": str(delivery_id)},
        workspace_id=workspace_id,
        dedupe_key=f"alert:{delivery_id}{suffix}",
        max_attempts=get_settings().alert_max_attempts,
        priority=50,  # ahead of evaluation work: alerts are time-sensitive
        delay_s=delay_s,
    )


def _digest_for(db: Session, channel_id: UUID, workspace_id: UUID, severity: str | None) -> UUID | None:
    """The message this alert goes out with, when the channel had its share of them; else None. Counted
    are those at least as severe, so many small ones never hold back a critical one."""
    s = get_settings()
    if not s.alert_burst:
        return None
    now, window = utcnow(), timedelta(minutes=s.alert_burst_minutes)
    sent = select(func.count()).where(
        AlertDelivery.channel_id == channel_id,
        AlertDelivery.created_at > now - window,
        AlertDelivery.status != "grouped",
        AlertDelivery.event_type.not_in((DIGEST, "alert.test")),
    )
    if severity:
        sent = sent.where(AlertDelivery.severity.in_(SEVERITIES[_rank(severity) :]))
    if (db.scalar(sent) or 0) < s.alert_burst:
        return None
    # The lock is shared among those who add to it and keeps `_collect` out until they commit
    waiting = (
        select(AlertDelivery.id)
        .where(
            AlertDelivery.channel_id == channel_id,
            AlertDelivery.event_type == DIGEST,
            AlertDelivery.created_at > now - 2 * window,  # one whose job is lost must not take them all
            AlertDelivery.attempts == 0,
        )
        .order_by(AlertDelivery.created_at)
        .limit(1)
        .with_for_update(read=True, key_share=True)
    )
    if (found := db.scalar(waiting)) is not None:
        return found
    digest = AlertDelivery(
        id=uuid4(),
        workspace_id=workspace_id,
        channel_id=channel_id,
        event_type=DIGEST,
        resource_type="alert_channel",
        resource_id=str(channel_id),
        payload={"schema": "agentrel.alert.v1", "event": DIGEST, "occurred_at": now.isoformat()},
        status="queued",
        attempts=0,
        created_at=now,
        updated_at=now,
    )
    digest.event_id = f"{DIGEST}:{digest.id}"
    db.add(digest)
    db.flush()
    _enqueue(db, digest.id, workspace_id, delay_s=window.total_seconds())
    return digest.id


def _collect(db: Session, d: AlertDelivery) -> None:
    """What the digest says, once: a retry sends the same."""
    if d.event_type != DIGEST or d.payload.get("digest"):
        return
    rows = db.scalars(
        select(AlertDelivery).where(AlertDelivery.digest_id == d.id).order_by(AlertDelivery.created_at)
    ).all()
    worst = sorted(rows, key=lambda r: -_rank(r.severity))  # stable: the oldest first among equals
    d.severity = worst[0].severity if worst else None
    d.payload = {
        **d.payload,
        "event_id": d.event_id,
        "digest": {
            "count": len(rows),
            "severities": {s: n for s in SEVERITIES if (n := sum(r.severity == s for r in rows))},
            "since": rows[0].created_at.isoformat() if rows else None,
            "alerts": [
                {
                    "event": r.event_type,
                    "severity": r.severity,
                    "title": subject_title(r.payload),
                    "url": r.payload.get("url"),
                }
                for r in worst[:DIGEST_LINES]
            ],
        },
        "url": f"{get_settings().console_url.rstrip('/')}/alerts",
    }


def emit(
    db: Session,
    workspace_id: UUID,
    event_type: str,
    *,
    resource_type: str,
    resource_id: UUID | str,
    severity: str | None,
    agent_id: UUID | None,
    payload: dict[str, Any],
    occurrence: str = "",
) -> int:
    """Writes one delivery per channel that a rule routes this event to; returns how many.
    Runs in the caller's transaction: the alert exists only if the change commits."""
    found = db.execute(
        select(AlertRule, AlertChannel.kind)
        .join(AlertChannel, AlertChannel.id == AlertRule.channel_id)
        .where(
            AlertRule.workspace_id == workspace_id,
            AlertRule.enabled.is_(True),
            AlertChannel.enabled.is_(True),
        )
        .order_by(AlertRule.created_at)
    ).all()
    rules, kinds = [r for r, _ in found], {r.channel_id: kind for r, kind in found}
    event_id = f"{event_type}:{resource_id}" + (f":{occurrence}" if occurrence else "")
    body = {
        "schema": "agentrel.alert.v1",
        "event": event_type,
        "event_id": event_id,
        "occurred_at": utcnow().isoformat(),
        **payload,
    }
    seen: set[UUID] = set()
    for r in rules:
        if event_type not in (r.events or []) or r.channel_id in seen:
            continue
        if _rank(severity) < _rank(r.min_severity):
            continue
        if r.agent_ids and (agent_id is None or str(agent_id) not in r.agent_ids):
            continue
        seen.add(r.channel_id)
        now = utcnow()
        # a program that reads a webhook wants every event, one by one
        people = kinds[r.channel_id] != "webhook"
        digest = _digest_for(db, r.channel_id, workspace_id, severity) if people else None
        delivery_id = db.execute(
            insert(AlertDelivery)
            .values(
                id=uuid4(),
                workspace_id=workspace_id,
                channel_id=r.channel_id,
                rule_id=r.id,
                event_type=event_type,
                event_id=event_id,
                resource_type=resource_type,
                resource_id=str(resource_id),
                severity=severity,
                payload=body,
                status="grouped" if digest else "queued",
                digest_id=digest,
                attempts=0,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["channel_id", "event_id"])
            .returning(AlertDelivery.id)
        ).scalar()
        if delivery_id is not None and digest is None:
            _enqueue(db, delivery_id, workspace_id)
    return len(seen)


def finding_payload(db: Session, f: Any) -> dict[str, Any]:
    from agentrel_api.modules.agents.models import Agent
    from agentrel_api.modules.gateways.models import Gateway
    from agentrel_api.modules.monitoring.models import Monitor

    agent = db.get(Agent, f.agent_id)
    monitor = db.get(Monitor, f.monitor_id) if f.monitor_id else None
    gateway = db.get(Gateway, f.gateway_id) if getattr(f, "gateway_id", None) else None
    return {
        "finding": {
            "id": str(f.id),
            "kind": f.kind,
            "key": f.key,
            "title": f.title,
            "severity": f.severity,
            "status": f.status,
            "occurrences": f.occurrences,
            "first_seen_at": f.first_seen_at.isoformat() if f.first_seen_at else None,
            "last_seen_at": f.last_seen_at.isoformat() if f.last_seen_at else None,
            "trace_ids": list(f.trace_ids or [])[:5],
            "agent": {"id": str(agent.id), "slug": agent.slug, "name": agent.name} if agent else None,
            "monitor": {"id": str(monitor.id), "slug": monitor.slug, "name": monitor.name}
            if monitor
            else None,
            "gateway": {"id": str(gateway.id), "name": gateway.name} if gateway else None,
            "resolution": f.resolution,
        },
        "url": f"{get_settings().console_url.rstrip('/')}/findings/{f.id}",
    }


def emit_finding(db: Session, f: Any, event_type: str) -> int:
    db.flush()  # the finding needs its id and timestamps
    return emit(
        db,
        f.workspace_id,
        event_type,
        resource_type="finding",
        resource_id=f.id,
        severity=f.severity,
        agent_id=f.agent_id,
        payload=finding_payload(db, f),
    )


def emit_deployment(db: Session, dep: Any, event: str, reason: str | None) -> int:
    """A deployment that serves and stopped answering its health check, or is rolled back for it; again
    each time."""
    from agentrel_api.modules.agents.models import Agent, AgentVersion
    from agentrel_api.modules.deployments.models import Environment

    env, agent = db.get(Environment, dep.environment_id), db.get(Agent, dep.agent_id)
    version = db.get(AgentVersion, dep.agent_version_id)
    assert env is not None and agent is not None and version is not None
    return emit(
        db,
        dep.workspace_id,
        event,
        resource_type="deployment",
        resource_id=dep.id,
        severity="high",
        agent_id=dep.agent_id,
        occurrence=utcnow().strftime("%Y%m%dT%H%M%S"),
        payload={
            "deployment": {
                "id": str(dep.id),
                "environment": env.slug,
                "agent": {"id": str(agent.id), "slug": agent.slug, "name": agent.name},
                "version": version.version,
                "severity": "high",
                "reason": reason or "the health check did not pass",
                "deployed_at": dep.deployed_at.isoformat() if dep.deployed_at else None,
            },
            "url": f"{get_settings().console_url.rstrip('/')}/deployments/{dep.id}",
        },
    )


# ----------------------------------------------------------------------------- sending


def _send(
    kind: str, config: dict[str, Any], payload: dict[str, Any], delivery_id: str
) -> tuple[dict[str, Any] | None, DeliveryError | None]:
    try:
        return send(kind, config, payload, delivery_id), None
    except DeliveryError as exc:
        return None, exc
    except Exception as exc:  # noqa: BLE001 - an unexpected sender bug is recorded and retried
        return None, DeliveryError(f"{type(exc).__name__}: {exc}", retryable=True)


def handle_deliver(job: ClaimedJob) -> None:
    """Sends one delivery. The receiver is called outside any transaction (ADR-0002). A sent
    alert is recorded whichever attempt sent it; a failure only while this attempt still holds
    the job, so a worker whose lease ran out while it waited cannot mark failed an alert that
    the attempt after it sent, nor stop that attempt's retries."""
    delivery_id = UUID(job.payload["delivery_id"])
    with session_scope() as db:
        d = db.get(AlertDelivery, delivery_id, with_for_update=True)
        if d is None or d.status == "sent":
            return
        _collect(db, d)
        if d.payload.get("digest", {}).get("count") == 0:
            db.delete(d)  # made for an event that had been written before
            return
        c = db.get(AlertChannel, d.channel_id)
        d.attempts, d.updated_at = d.attempts + 1, utcnow()
        target = (c.kind, dict(c.config or {})) if c is not None and c.enabled else None
        payload = dict(d.payload)
    res: dict[str, Any] | None
    err: DeliveryError | None
    if target is None:
        res, err = None, DeliveryError("the channel is disabled or was deleted", retryable=False)
    else:
        res, err = _send(target[0], target[1], payload, str(delivery_id))
    with session_scope() as db:
        d = db.get(AlertDelivery, delivery_id, with_for_update=True)
        if d is None or d.status == "sent":
            return
        # a sent alert is a fact whichever attempt sent it; a failure counts only for the
        # attempt that still holds the job
        if err is not None and not queue.holds(db, job):
            log.warning("alert failure dropped: the job was taken over", extra={"delivery": str(delivery_id)})
            return
        if err is None:
            assert res is not None
            d.status, d.sent_at, d.response_status, d.last_error = "sent", utcnow(), res.get("status"), None
            d.updated_at = utcnow()
            log.info("alert sent", extra={"delivery": str(d.id), "event": d.event_type})
            return
        d.last_error, d.response_status, d.updated_at = str(err)[:2000], err.status, utcnow()
        if not err.retryable:
            d.status = "failed"
            log.warning("alert failed", extra={"delivery": str(d.id), "error": str(err)[:200]})
            return
    raise RuntimeError(f"alert delivery will be retried: {err}")  # the queue backs off and retries


def on_deliver_exhausted(job: ClaimedJob, error: str) -> None:
    with session_scope() as db:
        d = db.get(AlertDelivery, UUID(job.payload["delivery_id"]))
        if d is not None and d.status != "sent":
            d.status, d.updated_at = "failed", utcnow()
            log.warning("alert gave up after retries", extra={"delivery": str(d.id)})


def retry_delivery(db: Session, p: Principal, delivery_id: UUID) -> AlertDelivery:
    d = db.get(AlertDelivery, delivery_id)
    if d is None or d.workspace_id != p.workspace_id:
        raise NotFound("alert delivery not found")
    if d.status != "failed":
        raise Conflict(f"only failed deliveries can be retried (this one is {d.status})")
    d.status, d.last_error, d.updated_at = "queued", None, utcnow()
    _enqueue(db, d.id, d.workspace_id, suffix=f":retry:{uuid4().hex[:8]}")
    record(db, p, "alert_delivery.retry", "alert_delivery", d.id, data={"event": d.event_id})
    db.commit()
    return d


def test_channel(db: Session, p: Principal, c: AlertChannel) -> dict[str, Any]:
    """Sends a test message now and keeps it in the delivery history."""
    now = utcnow()
    test_id = uuid4()
    d = AlertDelivery(
        id=test_id,
        workspace_id=p.workspace_id,
        channel_id=c.id,
        event_type="alert.test",
        event_id=f"alert.test:{test_id}",
        resource_type="alert_channel",
        resource_id=str(c.id),
        payload={
            "schema": "agentrel.alert.v1",
            "event": "alert.test",
            "event_id": f"alert.test:{test_id}",
            "occurred_at": now.isoformat(),
            "channel": {"slug": c.slug, "name": c.name},
            "requested_by": p.email,
        },
        status="queued",
        attempts=1,
        created_at=now,
        updated_at=now,
    )
    db.add(d)
    err: DeliveryError | None
    if not c.enabled:
        ok, err = False, DeliveryError("the channel is disabled", retryable=False)
    else:
        res, err = _send(c.kind, c.config or {}, d.payload, str(d.id))
        ok = err is None
        if res is not None:
            d.status, d.sent_at, d.response_status, d.last_error = "sent", utcnow(), res.get("status"), None
    if not ok:
        assert err is not None
        d.status, d.last_error, d.response_status = "failed", str(err)[:2000], err.status
    record(db, p, "alert_channel.test", "alert_channel", c.id, data={"ok": ok, "error": d.last_error})
    db.commit()
    return {"ok": ok, "status": d.response_status, "error": d.last_error, "delivery_id": d.id}
