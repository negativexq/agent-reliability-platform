from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import NotFound
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.evaluations.models import EvaluationRun
from agentrel_api.modules.experiments import service
from agentrel_api.modules.experiments.models import Experiment
from agentrel_api.modules.scenarios.models import TestSuite

router = APIRouter(tags=["experiments"])


class ExperimentIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    hypothesis: str = Field(default="", max_length=4000)
    description: str = Field(default="", max_length=4000)
    baseline_version_id: UUID
    candidate_version_id: UUID
    suite_id: UUID | None = None
    dataset_version_id: UUID | None = None
    repeat: int | None = Field(default=None, ge=1, le=50)
    environment: Literal["sandbox", "test"] = "sandbox"


class AttachIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    hypothesis: str = Field(default="", max_length=4000)
    description: str = Field(default="", max_length=4000)
    baseline_run_id: UUID
    candidate_run_id: UUID
    environment: Literal["sandbox", "test"] = "sandbox"


def exp_out(db: Session, e: Experiment) -> dict[str, Any]:
    agent = db.get(Agent, e.agent_id)
    vb, vc = db.get(AgentVersion, e.baseline_version_id), db.get(AgentVersion, e.candidate_version_id)
    rb, rc = db.get(EvaluationRun, e.baseline_run_id), db.get(EvaluationRun, e.candidate_run_id)
    suite = db.get(TestSuite, e.suite_id) if e.suite_id else None

    def run_brief(r: EvaluationRun | None) -> dict[str, Any] | None:
        if r is None:
            return None
        return {
            "id": r.id,
            "status": r.status,
            "total": r.total_executions,
            "pass_rate": ((r.summary or {}).get("task_success") or {}).get("rate"),
        }

    return {
        "id": e.id,
        "name": e.name,
        "hypothesis": e.hypothesis,
        "description": e.description,
        "environment": e.environment,
        "repeat": e.repeat,
        "mode": (e.config or {}).get("mode"),
        "created_by": e.created_by,
        "created_at": e.created_at,
        "status": service.status_of(db, e),
        "agent": {"id": agent.id, "slug": agent.slug, "name": agent.name} if agent else None,
        "baseline": {
            "version": vb.version if vb else None,
            "version_id": e.baseline_version_id,
            "run": run_brief(rb),
        },
        "candidate": {
            "version": vc.version if vc else None,
            "version_id": e.candidate_version_id,
            "run": run_brief(rc),
        },
        "suite": {"id": suite.id, "slug": suite.slug} if suite else None,
    }


def get_exp(db: Session, p: Principal, exp_id: UUID) -> Experiment:
    e = db.get(Experiment, exp_id)
    if e is None or e.workspace_id != p.workspace_id:
        raise NotFound("experiment not found")
    return e


@router.get("/experiments")
def list_experiments(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(Experiment)
        .where(Experiment.workspace_id == p.workspace_id)
        .order_by(Experiment.created_at.desc())
    ).all()
    return [exp_out(db, e) for e in rows]


@router.post("/experiments", status_code=201)
def create(
    body: ExperimentIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return exp_out(db, service.create(db, p, body))


@router.post("/experiments/attach", status_code=201)
def attach(body: AttachIn, p: Principal = Depends(writer), db: Session = Depends(get_db)) -> dict[str, Any]:
    return exp_out(db, service.attach(db, p, body))


@router.get("/experiments/{exp_id}")
def get(exp_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    e = get_exp(db, p, exp_id)
    return {
        **exp_out(db, e),
        "comparison": service.compare_runs(db, p, e.baseline_run_id, e.candidate_run_id),
    }


@router.get("/experiments/{exp_id}/cases/{case_key:path}")
def case(
    exp_id: UUID, case_key: str, p: Principal = Depends(reader), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return service.side_by_side(db, p, get_exp(db, p, exp_id), case_key)


@router.get("/compare/runs")
def compare_runs(
    baseline: UUID, candidate: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return service.compare_runs(db, p, baseline, candidate)
