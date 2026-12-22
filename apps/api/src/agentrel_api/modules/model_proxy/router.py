from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, proxy_sender, reader
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import NotFound
from agentrel_api.modules.agents.models import Agent
from agentrel_api.modules.model_proxy import service

router = APIRouter(tags=["model proxy"])


@router.post("/model-requests", status_code=202)
def report(
    body: service.ReportIn, p: Principal = Depends(proxy_sender), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """What a model proxy saw since its last report. An empty report says that it still runs."""
    return service.add(db, p, body)


@router.get("/agents/{agent_id}/model-proxy")
def proxy_status(
    agent_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)
) -> dict[str, Any]:
    agent = db.get(Agent, agent_id)
    if agent is None or agent.workspace_id != p.workspace_id:
        raise NotFound("agent not found")
    return service.status(db, agent.id)
