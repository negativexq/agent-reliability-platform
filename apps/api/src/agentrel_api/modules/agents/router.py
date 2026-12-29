from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, require, writer
from agentrel_api.core.db import get_db
from agentrel_api.modules.agents import service
from agentrel_api.modules.agents.schemas import (
    AgentCreate,
    AgentDetail,
    AgentOut,
    AgentSummary,
    AgentUpdate,
    AgentVersionCreate,
    AgentVersionOut,
)
from agentrel_api.modules.monitoring import answering

router = APIRouter(tags=["agents"])


@router.get("/agents", response_model=list[AgentSummary])
def list_agents(
    risk: str | None = None,
    team: str | None = None,
    archived: bool = False,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    return service.summaries(db, p, service.list_agents(db, p, risk, team, archived))


@router.post("/agents", response_model=AgentOut, status_code=201)
def create_agent(body: AgentCreate, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    return service.create_agent(db, p, body)


@router.get("/agents/{agent_id}", response_model=AgentDetail)
def get_agent(agent_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return service.summaries(db, p, [service.get_agent(db, p, agent_id)])[0]


@router.patch("/agents/{agent_id}", response_model=AgentOut)
def update_agent(
    agent_id: UUID, body: AgentUpdate, db: Session = Depends(get_db), p: Principal = Depends(writer)
):
    return service.update_agent(db, p, service.get_agent(db, p, agent_id), body)


@router.delete("/agents/{agent_id}", status_code=204)
def delete_agent(agent_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(require("admin"))):
    service.delete_agent(db, p, service.get_agent(db, p, agent_id))


@router.post("/agents/{agent_id}/archive", response_model=AgentOut)
def archive_agent(agent_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(require("admin"))):
    return service.set_archived(db, p, service.get_agent(db, p, agent_id), True)


@router.post("/agents/{agent_id}/restore", response_model=AgentOut)
def restore_agent(agent_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(require("admin"))):
    return service.set_archived(db, p, service.get_agent(db, p, agent_id), False)


@router.post("/agents/{agent_id}/versions", response_model=AgentVersionOut, status_code=201)
def create_version(
    agent_id: UUID, body: AgentVersionCreate, db: Session = Depends(get_db), p: Principal = Depends(writer)
):
    return service.create_version(db, p, service.get_agent(db, p, agent_id), body)


@router.get("/agent-versions/{version_id}", response_model=AgentVersionOut)
def get_version(version_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return service.get_version(db, p, version_id)


@router.get("/agent-versions/{version_id}/models")
def get_models(version_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """Which models the version asked and which answered, in its tests and in production (ADR-0061)."""
    return {"items": answering.of_version(db, service.get_version(db, p, version_id))}


@router.post("/agent-versions/{version_id}/health")
def health(version_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return service.health(service.get_version(db, p, version_id))
