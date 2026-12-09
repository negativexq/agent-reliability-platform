from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import NotFound, ValidationFailed
from agentrel_api.core.pagination import page
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.chaos.faults import catalog
from agentrel_api.modules.evaluations.models import EvaluationRun
from agentrel_api.modules.mutations import service
from agentrel_api.modules.mutations.contract_operators import CONTRACT_OPERATORS
from agentrel_api.modules.mutations.models import MutationResult, MutationRun
from agentrel_api.modules.mutations.operators import OPERATORS

router = APIRouter(tags=["chaos & mutation"])


@router.get("/chaos/catalog")
def chaos_catalog(p: Principal = Depends(reader)) -> dict[str, Any]:
    return catalog()


class MutationRunCreate(BaseModel):
    kind: str = Field(pattern=r"^(trace|behavioral)$")
    source_run_id: UUID
    name: str = Field(default="", max_length=200)
    operators: list[str] | None = None  # trace
    contract: dict[str, Any] | None = None  # trace: a profile from `agentrel contract mutate`
    mutants: list[service.BehavioralMutant] | None = None  # behavioral
    mutants_yaml: str | None = Field(default=None, max_length=50_000)  # behavioral, alternative
    repeat: int | None = Field(default=None, ge=1, le=10)


def _out(db: Session, mr: MutationRun, detail: bool = False) -> dict[str, Any]:
    av = db.get(AgentVersion, mr.agent_version_id)
    agent = db.get(Agent, av.agent_id) if av else None
    src = db.get(EvaluationRun, mr.source_run_id)
    s = mr.summary or {}
    out: dict[str, Any] = {
        "id": mr.id,
        "kind": mr.kind,
        "name": mr.name,
        "status": mr.status,
        "error": mr.error,
        "created_by": mr.created_by,
        "created_at": mr.created_at,
        "finished_at": mr.finished_at,
        "agent": {"slug": agent.slug, "name": agent.name} if agent else None,
        "agent_version": av.version if av else None,
        "source_run": {"id": src.id, "name": src.name} if src else None,
        "score": s.get("score"),
        "killed": s.get("killed"),
        "survived": s.get("survived"),
        "total": s.get("total"),
    }
    if detail:
        out["summary"] = s
        out["config"] = mr.config
    return out


@router.get("/mutation-operators")
def operators(p: Principal = Depends(reader)) -> list[dict[str, Any]]:
    ops = [{"name": k, "doc": (f.__doc__ or "").strip().split("\n")[0]} for k, f in OPERATORS.items()]
    return ops + [
        {"name": k, "doc": (f.__doc__ or "").strip().split("\n")[0], "needs": "contract"}
        for k, f in CONTRACT_OPERATORS.items()
    ]


@router.post("/mutation-runs", status_code=201)
def create(body: MutationRunCreate, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    if body.kind == "trace":
        mr = service.create_trace_run(
            db,
            p,
            source_run_id=body.source_run_id,
            operators=body.operators,
            name=body.name,
            contract=body.contract,
        )
    else:
        mutants = body.mutants or (
            service.load_yaml_mutants(body.mutants_yaml) if body.mutants_yaml else None
        )
        if not mutants:
            raise ValidationFailed("behavioural mutation runs need `mutants` or `mutants_yaml`")
        mr = service.create_behavioral_run(
            db, p, source_run_id=body.source_run_id, mutants=mutants, repeat=body.repeat, name=body.name
        )
    return _out(db, mr, detail=True)


@router.get("/mutation-runs")
def list_runs(
    source_run_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Newest first, paged with `cursor`."""
    q = select(MutationRun).where(MutationRun.workspace_id == p.workspace_id)
    if source_run_id:
        q = q.where(MutationRun.source_run_id == source_run_id)
    rows, next_cursor = page(db, q, MutationRun.created_at, MutationRun.id, cursor, limit)
    # Load the related rows once; `_out` then finds them in the session instead of querying per
    # run. The session's identity map holds rows weakly, so keep references while `_out` runs.
    versions = db.scalars(
        select(AgentVersion).where(AgentVersion.id.in_({r.agent_version_id for r in rows}))
    ).all()
    agents = db.scalars(select(Agent).where(Agent.id.in_({v.agent_id for v in versions}))).all()
    sources = db.scalars(
        select(EvaluationRun).where(EvaluationRun.id.in_({r.source_run_id for r in rows}))
    ).all()
    items = [_out(db, mr) for mr in rows]
    del versions, agents, sources
    return {"items": items, "next_cursor": next_cursor}


@router.get("/mutation-runs/{mutation_run_id}")
def get_run(mutation_run_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    mr = db.get(MutationRun, mutation_run_id)
    if mr is None or mr.workspace_id != p.workspace_id:
        raise NotFound("mutation run not found")
    out = _out(db, mr, detail=True)
    out["results"] = [
        {
            "id": r.id,
            "mutant_key": r.mutant_key,
            "operator": r.operator,
            "target": r.target,
            "case_key": r.case_key,
            "execution_id": r.execution_id,
            "evaluation_run_id": r.evaluation_run_id,
            "status": r.status,
            "reason": r.reason,
            "killed_by": r.killed_by,
            "hint": r.hint,
            "evidence": r.evidence,
        }
        for r in db.scalars(
            select(MutationResult)
            .where(MutationResult.mutation_run_id == mr.id)
            .order_by(MutationResult.status.desc(), MutationResult.mutant_key)
        )
    ]
    return out
