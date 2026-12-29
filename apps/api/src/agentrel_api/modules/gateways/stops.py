"""Stopping an agent (ADR-0056).

A person stops the agent here. Each of its gateways asks for that every few seconds, and refuses every tool
call until a person lets the agent go on. A gateway counts as holding the stop only when a checkpoint it
signed says so: what a gateway has not confirmed is shown as not confirmed.
"""

from typing import Any
from uuid import UUID

from agentrel_guardrails.receipts import BoundaryResult
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, receipt_sender, require, writer
from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import Conflict, Forbidden, NotFound
from agentrel_api.modules.agents.models import Agent
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.gateways.models import AgentStop, Gateway

router = APIRouter(tags=["tool gateways"])
lets_go_on = require("reviewer", person=True)
PAST = 20


class ReasonIn(BaseModel):
    reason: str = Field(max_length=500, description="for the people here; the agent does not see it")

    @field_validator("reason")
    @classmethod
    def _says_something(cls, v: str) -> str:
        if not (v := v.strip()):
            raise ValueError("say why")
        return v


def active_stop(db: Session, agent_id: UUID) -> AgentStop | None:
    return db.scalar(select(AgentStop).where(AgentStop.agent_id == agent_id, AgentStop.ended_at.is_(None)))


def _stop_out(s: AgentStop) -> dict[str, Any]:
    return {
        "id": s.id,
        "reason": s.reason,
        "stopped_by": s.stopped_by,
        "stopped_at": s.created_at,
        "ended_at": s.ended_at,
        "ended_by": s.ended_by,
        "ended_reason": s.ended_reason,
    }


def _held_by(g: Gateway, stop: AgentStop | None) -> dict[str, Any]:
    """What this gateway said about the stop in its last checkpoint."""
    says = g.stopped or {}
    return {
        "id": g.id,
        "name": g.name,
        # holds: this stop. Without one it may still hold the last: `holds` is then what it has yet to let go
        "holds": bool(says) and (stop is None or says["stop_id"] == str(stop.id)),
        "said_at": g.checkpoint_at if says else None,
        "under_way": says.get("under_way"),
        "open": says.get("open"),
        "last_heard_at": g.last_received_at,
        "way_around": any(BoundaryResult(**g.boundary).ways.values()) if g.boundary else False,
    }


def _state(db: Session, agent: Agent) -> dict[str, Any]:
    stop = active_stop(db, agent.id)
    gateways = db.scalars(select(Gateway).where(Gateway.agent_id == agent.id).order_by(Gateway.name))
    past = db.scalars(
        select(AgentStop)
        .where(AgentStop.agent_id == agent.id, AgentStop.ended_at.is_not(None))
        .order_by(AgentStop.created_at.desc())
        .limit(PAST)
    )
    return {
        "active": _stop_out(stop) if stop else None,
        "gateways": [_held_by(g, stop) for g in gateways],
        "past": [_stop_out(s) for s in past],
    }


def _agent(db: Session, p: Principal, agent_id: UUID, *, lock: bool = False) -> Agent:
    agent = db.get(Agent, agent_id, with_for_update=lock)
    if agent is None or agent.workspace_id != p.workspace_id:
        raise NotFound("agent not found")
    return agent


@router.get("/agents/{agent_id}/stops")
def stops(agent_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _state(db, _agent(db, p, agent_id))


@router.post("/agents/{agent_id}/stops")
def stop(
    agent_id: UUID, body: ReasonIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Stops the agent. One that is stopped already stays as it is: the first stop counts."""
    agent = _agent(db, p, agent_id, lock=True)  # two people press at the same moment: one stop
    if db.scalar(select(Gateway.id).where(Gateway.agent_id == agent.id).limit(1)) is None:
        raise Conflict(
            f"'{agent.slug}' has no tool gateway, so nothing here can stop it: end its program, or take its "
            "tools' credentials away"
        )
    if active_stop(db, agent.id) is None:
        row = AgentStop(
            workspace_id=p.workspace_id, agent_id=agent.id, reason=body.reason, stopped_by=p.email
        )
        db.add(row)
        db.flush()
        record(
            db,
            p,
            "agent.stop",
            "agent",
            agent.id,
            data={"slug": agent.slug, "stop_id": str(row.id), "reason": row.reason},
        )
        db.commit()
    return _state(db, agent)


@router.post("/agents/{agent_id}/stops/{stop_id}/end")
def end(
    agent_id: UUID,
    stop_id: UUID,
    body: ReasonIn,
    p: Principal = Depends(lets_go_on),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Lets the agent go on. It names the stop: a click on an old page does not end a newer one."""
    agent = _agent(db, p, agent_id, lock=True)
    row = db.get(AgentStop, stop_id)
    if row is None or row.agent_id != agent.id:
        raise NotFound("stop not found")
    if row.ended_at is not None:
        raise Conflict(f"this stop was ended by {row.ended_by} already")
    row.ended_at, row.ended_by, row.ended_reason = utcnow(), p.email, body.reason
    record(
        db,
        p,
        "agent.go_on",
        "agent",
        agent.id,
        data={"slug": agent.slug, "stop_id": str(row.id), "reason": body.reason},
    )
    db.commit()
    return _state(db, agent)


@router.get("/gateway/stop")
def asked_by_a_gateway(
    p: Principal = Depends(receipt_sender), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """What a gateway asks every few seconds: whether its agent is stopped. The reason is for people."""
    if p.gateway_id is None:
        raise Forbidden("only a gateway key asks this")
    found = db.execute(
        select(AgentStop.id, AgentStop.created_at)
        .join(Gateway, Gateway.agent_id == AgentStop.agent_id)
        .where(
            Gateway.id == p.gateway_id,
            Gateway.workspace_id == p.workspace_id,
            AgentStop.ended_at.is_(None),
        )
    ).first()
    return {"stopped": {"id": found.id, "at": found.created_at} if found else None}
