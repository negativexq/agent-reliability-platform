"""Agent business approvals (§22, ADR-0015).

Agents (through an API key) request an approval for one specific action; a human with the
reviewer role decides; the agent consumes it right before acting. Consumption re-computes
the binding from what the agent is about to do: other parameters, another execution or a
second use are refused (and audited). The requester can never approve its own request.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from agentrel_guardrails.approvals import (
    ApprovalError,
    binding_digest,
    check_consumable,
    check_transition,
    effective_status,
)
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, require, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from agentrel_api.core.pagination import page
from agentrel_api.modules.agents.models import Agent
from agentrel_api.modules.approvals import pace
from agentrel_api.modules.approvals.models import ApprovalRequest
from agentrel_api.modules.audit.service import record

router = APIRouter(tags=["business approvals"])


class Binding(BaseModel):
    action: str = Field(min_length=1, max_length=100)
    actor: str = Field(min_length=1, max_length=200)
    tenant: str = Field(min_length=1, max_length=200)
    execution: str = Field(min_length=1, max_length=200)
    params: dict[str, Any]

    @model_validator(mode="after")
    def _size(self) -> "Binding":
        if len(str(self.params)) > 10_000:
            raise ValueError("params too large")
        return self

    def digest(self) -> str:
        return binding_digest(
            actor=self.actor,
            tenant=self.tenant,
            execution=self.execution,
            action=self.action,
            params=self.params,
        )


class ApprovalCreate(Binding):
    reason: str = Field(default="", max_length=2000)
    ttl_seconds: int = Field(default=900, ge=30, le=7 * 86400)
    agent: str | None = Field(default=None, max_length=64)  # agent slug, informational


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str = Field(default="", max_length=2000)


class Consume(Binding):
    consumed_ref: str = Field(default="", max_length=200)


def _now() -> datetime:
    return datetime.now(UTC)


def _get(db: Session, p: Principal, approval_id: UUID, lock: bool = False) -> ApprovalRequest:
    a = db.get(ApprovalRequest, approval_id, with_for_update=lock)
    if a is None or a.workspace_id != p.workspace_id:
        raise NotFound("approval request not found")
    return a


def _expire_if_due(db: Session, a: ApprovalRequest) -> None:
    if effective_status(a.state, a.expires_at) == "EXPIRED" and a.state != "EXPIRED":
        a.state = "EXPIRED"
        record(db, None, "approval.expired", "approval_request", a.id, workspace_id=a.workspace_id)


def out(db: Session, a: ApprovalRequest) -> dict[str, Any]:
    agent = db.get(Agent, a.agent_id) if a.agent_id else None
    return {
        "id": a.id,
        "agent": agent.slug if agent else None,
        "action": a.action,
        "actor": a.actor,
        "tenant": a.tenant,
        "execution": a.execution,
        "params": a.params,
        "binding_digest": a.binding_digest,
        "reason": a.reason,
        "state": effective_status(a.state, a.expires_at),
        "requested_by": a.requested_by,
        "created_at": a.created_at,
        "expires_at": a.expires_at,
        "decided_by": a.decided_by,
        "decided_at": a.decided_at,
        "decision_comment": a.decision_comment,
        "pace": pace.out(a),  # None: not decided, or decided before this was written down
        "consumed_at": a.consumed_at,
        "consumed_ref": a.consumed_ref,
    }


@router.post("/approvals", status_code=201)
def create(body: ApprovalCreate, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    agent_id = None
    if body.agent:
        agent = db.scalar(select(Agent).where(Agent.workspace_id == p.workspace_id, Agent.slug == body.agent))
        if agent is None:
            raise ValidationFailed(f"unknown agent {body.agent!r}")
        agent_id = agent.id
    now = _now()
    a = ApprovalRequest(
        created_at=now,
        workspace_id=p.workspace_id,
        agent_id=agent_id,
        action=body.action,
        actor=body.actor,
        tenant=body.tenant,
        execution=body.execution,
        params=body.params,
        binding_digest=body.digest(),
        reason=body.reason,
        state="REQUESTED",
        requested_by=p.email,
        expires_at=now + timedelta(seconds=body.ttl_seconds),
    )
    db.add(a)
    db.flush()
    record(db, p, "approval.requested", "approval_request", a.id, data={"action": a.action, "actor": a.actor})
    db.commit()
    return out(db, a)


@router.get("/approvals")
def list_(
    state: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    cursor: str | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    q = select(ApprovalRequest).where(ApprovalRequest.workspace_id == p.workspace_id)
    now = _now()
    # The effective state: a REQUESTED or APPROVED approval past its expiry is EXPIRED, for the
    # filter and the counts alike (the row is only rewritten when it is next touched).
    effective = case(
        (
            ApprovalRequest.state.in_(("REQUESTED", "APPROVED")) & (ApprovalRequest.expires_at <= now),
            "EXPIRED",
        ),
        else_=ApprovalRequest.state,
    )
    if state:
        q = q.where(effective == state)
    rows, next_cursor = page(db, q, ApprovalRequest.created_at, ApprovalRequest.id, cursor, limit)
    counts: dict[str, int] = dict(
        db.execute(
            select(effective, func.count())
            .where(ApprovalRequest.workspace_id == p.workspace_id)
            .group_by(effective)
        ).all()
    )
    return {"items": [out(db, a) for a in rows], "counts": counts, "next_cursor": next_cursor}


@router.get("/approvals/pace")
def pace_(
    days: int = Query(default=30, ge=1, le=365),
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Whether what is approved can have been read (ADR-0060): per action for everyone who may read, per
    person for an admin; anybody else sees their own row."""
    return pace.summary(db, p.workspace_id, _now(), days, None if p.has_role("admin") else p.email)


@router.get("/approvals/{approval_id}")
def get(approval_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return out(db, _get(db, p, approval_id))


@router.post("/approvals/{approval_id}/decide")
def decide(
    approval_id: UUID,
    body: Decision,
    db: Session = Depends(get_db),
    p: Principal = Depends(require("reviewer", person=True)),
):
    a = _get(db, p, approval_id, lock=True)
    _expire_if_due(db, a)
    if a.requested_by == p.email:
        raise Forbidden("the requester cannot decide its own approval request (four-eyes rule)")
    if body.decision == "reject" and not body.comment.strip():
        raise ValidationFailed("a rejection needs a comment")
    target = "APPROVED" if body.decision == "approve" else "REJECTED"
    try:
        check_transition(a.state, target)
    except ApprovalError as exc:
        db.commit()  # keep a lazily recorded expiry
        raise Conflict(str(exc), {"code": exc.code, "state": a.state}) from exc
    pace.lock_person(db, a.workspace_id, p.email)
    at = _now()
    pace.note(db, a, p.email, at)
    a.state, a.decided_by, a.decided_at, a.decision_comment = target, p.email, at, body.comment or None
    record(
        db, p, f"approval.{target.lower()}", "approval_request", a.id, data={"comment": body.comment[:500]}
    )
    db.flush()
    pace.tell(db, a)
    db.commit()
    return out(db, a)


@router.post("/approvals/{approval_id}/cancel")
def cancel(approval_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    a = _get(db, p, approval_id, lock=True)
    _expire_if_due(db, a)
    if a.requested_by != p.email and not p.has_role("admin"):
        raise Forbidden("only the requester or an admin can cancel")
    try:
        check_transition(a.state, "CANCELLED")
    except ApprovalError as exc:
        db.commit()
        raise Conflict(str(exc), {"code": exc.code, "state": a.state}) from exc
    a.state = "CANCELLED"
    record(db, p, "approval.cancelled", "approval_request", a.id)
    db.commit()
    return out(db, a)


@router.post("/approvals/{approval_id}/consume")
def consume(approval_id: UUID, body: Consume, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    """Single use, under a row lock: the binding is re-computed from the action the agent is
    about to perform, so changed parameters or a replay are refused."""
    a = _get(db, p, approval_id, lock=True)
    _expire_if_due(db, a)
    try:
        check_consumable(
            {"status": a.state, "binding_digest": a.binding_digest, "expires_at": a.expires_at}, body.digest()
        )
    except ApprovalError as exc:
        record(
            db,
            p,
            "approval.consume_rejected",
            "approval_request",
            a.id,
            data={"code": exc.code, "state": a.state, "presented_digest": body.digest()},
        )
        db.commit()  # the refusal itself is audit evidence
        raise Conflict(str(exc), {"code": exc.code, "state": a.state}) from exc
    a.state, a.consumed_at, a.consumed_ref = "CONSUMED", _now(), body.consumed_ref or None
    record(db, p, "approval.consumed", "approval_request", a.id, data={"ref": body.consumed_ref})
    db.commit()
    return out(db, a)
