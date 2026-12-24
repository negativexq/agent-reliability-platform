from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, require, writer
from agentrel_api.core.db import get_db
from agentrel_api.modules.deployments import service
from agentrel_api.modules.deployments.lifecycle import DEPLOYMENT_STATES, TRANSITIONS
from agentrel_api.modules.deployments.models import ENV_KINDS, Deployment
from agentrel_api.modules.deployments.targets import describe, load_targets

router = APIRouter(tags=["deployments"])
admin = require("admin", person=True)  # what an environment asks of a release


class EnvironmentCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    name: str = Field(default="", max_length=200)
    kind: Literal["development", "test", "staging", "production", "onprem"]
    description: str = Field(default="", max_length=2000)
    target: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{1,62}$")
    gate: Literal["none", "release"] = "release"
    promote_from: str | None = None
    required_role: Literal["engineer", "reviewer", "admin"] = "engineer"
    auto_rollback: bool = True
    # when a version that has worked is rolled back by itself (0: never, ADR-0047)
    rollback_after_minutes: int = Field(default=0, ge=0, le=1440)
    # left out: on for a new production or on-premise environment (ADR-0035, ADR-0036)
    require_approved_policy: bool | None = None
    require_approved_tests: bool | None = None
    position: int = Field(default=0, ge=0, le=1000)


class EnvironmentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    require_approved_policy: bool | None = None
    require_approved_tests: bool | None = None
    rollback_after_minutes: int | None = Field(default=None, ge=0, le=1440)


class DeploymentCreate(BaseModel):
    environment: str = Field(min_length=1, max_length=64)
    release_id: UUID | None = None
    agent_version_id: UUID | None = None
    reason: str = Field(default="", max_length=2000)


class RollbackBody(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)
    to_deployment_id: UUID | None = None


@router.get("/deployment-targets")
def list_targets(p: Principal = Depends(reader)):
    """Operator-configured targets (names, adapters, non-secret settings). Read-only."""
    return [describe(n, t) for n, t in sorted(load_targets().items())]


@router.get("/deployment-lifecycle")
def lifecycle(p: Principal = Depends(reader)):
    return {
        "states": list(DEPLOYMENT_STATES),
        "transitions": {k: sorted(v) for k, v in TRANSITIONS.items()},
        "environment_kinds": list(ENV_KINDS),
    }


@router.get("/environments")
def list_environments(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return service.environments_out(db, service.list_environments(db, p))


@router.post("/environments", status_code=201)
def create_environment(body: EnvironmentCreate, db: Session = Depends(get_db), p: Principal = Depends(admin)):
    env = service.create_environment(db, p, body.model_dump())
    return service.environment_out(db, env)


@router.patch("/environments/{ref}")
def update_environment(
    ref: str, body: EnvironmentUpdate, db: Session = Depends(get_db), p: Principal = Depends(admin)
):
    env = service.update_environment(db, p, ref, body.model_dump(exclude_none=True))
    return service.environment_out(db, env)


@router.get("/environments/{ref}")
def get_environment(ref: str, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    env = service.get_environment(db, p, ref)
    out = service.environment_out(db, env)
    deps = db.scalars(
        select(Deployment)
        .where(Deployment.environment_id == env.id)
        .order_by(Deployment.created_at.desc())
        .limit(50)
    ).all()
    refs = service.load_refs(db, list(deps))
    out["deployments"] = [service.deployment_brief(db, d, refs) for d in deps]
    return out


@router.get("/deployments")
def list_deployments(
    environment: str | None = None,
    agent_id: UUID | None = None,
    release_id: UUID | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    q = select(Deployment).where(Deployment.workspace_id == p.workspace_id)
    if environment:
        q = q.where(Deployment.environment_id == service.get_environment(db, p, environment).id)
    if agent_id:
        q = q.where(Deployment.agent_id == agent_id)
    if release_id:
        q = q.where(Deployment.release_id == release_id)
    rows = db.scalars(q.order_by(Deployment.created_at.desc()).limit(max(1, min(limit, 200)))).all()
    refs = service.load_refs(db, list(rows))
    return [service.deployment_out(db, d, refs=refs) for d in rows]


@router.post("/deployments", status_code=201)
def create_deployment(body: DeploymentCreate, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    dep = service.request_deployment(
        db,
        p,
        environment=body.environment,
        release_id=body.release_id,
        agent_version_id=body.agent_version_id,
        reason=body.reason,
    )
    return service.deployment_out(db, dep, detail=True)


@router.get("/deployments/{dep_id}")
def get_deployment(dep_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return service.deployment_out(db, service.get_deployment(db, p, dep_id), detail=True)


@router.post("/deployments/{dep_id}/rollback", status_code=201)
def rollback(dep_id: UUID, body: RollbackBody, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    dep = service.request_rollback(db, p, dep_id, reason=body.reason, to_deployment_id=body.to_deployment_id)
    return service.deployment_out(db, dep, detail=True)


@router.post("/deployments/{dep_id}/health-check", status_code=202)
def health_check(dep_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    return service.deployment_out(db, service.request_health_check(db, p, dep_id))
