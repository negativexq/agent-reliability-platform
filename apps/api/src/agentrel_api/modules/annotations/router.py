from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, labeler, mcp_writer, reader, require, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.pagination import page
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.annotations import service
from agentrel_api.modules.annotations.models import Annotation, AnnotationTask
from agentrel_api.modules.evaluations.models import EvaluationResult, EvaluationRun, ScenarioExecution
from agentrel_api.modules.judges.service import execution_material

router = APIRouter(tags=["annotations"])

Verdict = Literal["pass", "fail"]


class TaskIn(BaseModel):
    execution_id: UUID
    criterion: str = "task_completion"
    question: str = Field(default="", max_length=4000)
    required_annotations: int = Field(default=1, ge=1, le=5)
    assignees: list[str] = Field(default_factory=list, max_length=20)
    evaluation_result_id: UUID | None = None


class BulkIn(BaseModel):
    scope: Literal["semantic", "failed", "inconclusive", "all"] = "semantic"
    criterion: str = "task_completion"
    question: str = Field(default="", max_length=4000)
    required_annotations: int = Field(default=1, ge=1, le=5)
    assignees: list[str] = Field(default_factory=list, max_length=20)


class AnnotationIn(BaseModel):
    verdict: Verdict
    score: float | None = None
    comment: str = Field(default="", max_length=8000)
    evidence: list[dict[str, Any]] = Field(default_factory=list, max_length=20)


class AdjudicationIn(BaseModel):
    verdict: Verdict
    score: float | None = None
    comment: str = Field(min_length=1, max_length=8000)


class PromoteIn(BaseModel):
    calibration_set_id: UUID


def task_out(db: Session, t: AnnotationTask, p: Principal | None = None) -> dict[str, Any]:
    return tasks_out(db, [t], p)[0]


def tasks_out(
    db: Session, tasks: Sequence[AnnotationTask], p: Principal | None = None
) -> list[dict[str, Any]]:
    """Tasks with their execution, agent and annotation counts: a fixed number of queries for
    the whole list. The session holds rows weakly, so the loaded rows are kept in locals."""
    if not tasks:
        return []
    ids = [t.id for t in tasks]
    execs = {
        e.id: e
        for e in db.scalars(
            select(ScenarioExecution).where(ScenarioExecution.id.in_({t.execution_id for t in tasks}))
        )
    }
    runs = {
        r.id: r
        for r in db.scalars(select(EvaluationRun).where(EvaluationRun.id.in_({t.run_id for t in tasks})))
    }
    versions = {
        v.id: v
        for v in db.scalars(
            select(AgentVersion).where(AgentVersion.id.in_({r.agent_version_id for r in runs.values()}))
        )
    }
    agents = {
        a.id: a
        for a in db.scalars(select(Agent).where(Agent.id.in_({v.agent_id for v in versions.values()})))
    }
    counts = {
        task_id: n
        for task_id, n in db.execute(
            select(Annotation.task_id, func.count())
            .where(Annotation.task_id.in_(ids))
            .group_by(Annotation.task_id)
        )
    }
    mine = (
        set(
            db.scalars(
                select(Annotation.task_id).where(Annotation.task_id.in_(ids), Annotation.reviewer == p.email)
            )
        )
        if p
        else set()
    )
    out = []
    for t in tasks:
        ex = execs.get(t.execution_id)
        run = runs.get(t.run_id)
        av = versions.get(run.agent_version_id) if run else None
        agent = agents.get(av.agent_id) if av else None
        out.append(_task_dict(t, p, ex, av, agent, counts.get(t.id, 0), t.id in mine))
    return out


def _task_dict(
    t: AnnotationTask,
    p: Principal | None,
    ex: ScenarioExecution | None,
    av: AgentVersion | None,
    agent: Agent | None,
    n: int,
    mine: bool,
) -> dict[str, Any]:
    return {
        "id": t.id,
        "status": t.status,
        "criterion": t.criterion,
        "question": t.question,
        "required_annotations": t.required_annotations,
        "annotations": n,
        "assignees": t.assignees,
        "final_verdict": t.final_verdict,
        "final_score": t.final_score,
        "resolution": t.resolution,
        "resolved_by": t.resolved_by,
        "resolved_at": t.resolved_at,
        "adjudication_comment": t.adjudication_comment,
        "created_by": t.created_by,
        "created_at": t.created_at,
        "run_id": t.run_id,
        "execution_id": t.execution_id,
        "evaluation_result_id": t.evaluation_result_id,
        "case_key": ex.case_key if ex else None,
        "case_name": ex.case_name if ex else None,
        "execution_status": ex.status if ex else None,
        "agent": f"{agent.slug}@{av.version}" if agent and av else None,
        "annotated_by_me": bool(mine),
        "assigned_to_me": bool(p and (not t.assignees or p.email.lower() in t.assignees)),
    }


@router.get("/annotation-tasks")
def list_tasks(
    status: str | None = None,
    mine: bool = False,
    run_id: UUID | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int | None = Query(default=None, ge=0, le=10**9),
    cursor: str | None = None,
    p: Principal = Depends(reader),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Newest first, paged with `cursor` (`offset` still works for old clients). `mine` keeps
    open tasks assigned to the caller (or to anyone) that the caller has not annotated yet."""
    q = select(AnnotationTask).where(AnnotationTask.workspace_id == p.workspace_id)
    if status:
        q = q.where(AnnotationTask.status == status)
    if run_id:
        q = q.where(AnnotationTask.run_id == run_id)
    if mine:
        q = q.where(
            AnnotationTask.status == "open",
            or_(
                func.coalesce(func.jsonb_array_length(AnnotationTask.assignees), 0) == 0,
                AnnotationTask.assignees.contains([p.email.lower()]),
            ),
            ~exists().where(Annotation.task_id == AnnotationTask.id, Annotation.reviewer == p.email),
        )
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    if offset is not None and not cursor:
        rows: Sequence[AnnotationTask] = db.scalars(
            q.order_by(AnnotationTask.created_at.desc(), AnnotationTask.id.desc()).offset(offset).limit(limit)
        ).all()
        next_cursor = None
    else:
        rows, next_cursor = page(db, q, AnnotationTask.created_at, AnnotationTask.id, cursor, limit)
    return {"items": tasks_out(db, rows, p), "total": total, "next_cursor": next_cursor}


@router.post("/annotation-tasks", status_code=201)
def create_task(
    body: TaskIn, p: Principal = Depends(mcp_writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    t = service.create_task(
        db,
        p,
        body.execution_id,
        body.criterion,
        body.question,
        body.required_annotations,
        body.assignees,
        body.evaluation_result_id,
    )
    return task_out(db, t, p)


@router.post("/evaluation-runs/{run_id}/annotation-tasks", status_code=201)
def bulk_create(
    run_id: UUID, body: BulkIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return service.bulk_from_run(
        db, p, run_id, body.scope, body.criterion, body.question, body.required_annotations, body.assignees
    )


@router.get("/annotations/stats")
def stats(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    return service.stats(db, p)


@router.get("/annotation-tasks/{task_id}")
def get_task(task_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    t = service.get_task(db, p, task_id)
    out = task_out(db, t, p)
    ex = db.get(ScenarioExecution, t.execution_id)
    assert ex is not None
    labels = db.scalars(
        select(Annotation).where(Annotation.task_id == t.id).order_by(Annotation.created_at)
    ).all()
    # Blind review: annotations of others and the judge's verdict are hidden until you have
    # submitted your own label (or the task is resolved) to avoid anchoring bias.
    reveal = out["annotated_by_me"] or t.status != "open" or not out["assigned_to_me"]
    judge = None
    if t.evaluation_result_id:
        r = db.get(EvaluationResult, t.evaluation_result_id)
        if r:
            judge = {
                "evaluator": r.evaluator,
                "status": r.status,
                "score": r.score,
                "reason": r.reason,
                "evidence": r.evidence,
            }
    out.update(
        {
            "material": execution_material(db, ex),
            "execution": {
                "id": ex.id,
                "status": ex.status,
                "trace_id": ex.trace_id,
                "simulation": (ex.output or {}).get("simulation"),
            },
            "revealed": reveal,
            "judge_result": judge if reveal else None,
            "has_judge_result": judge is not None,
            "annotation_list": [
                {
                    "reviewer": a.reviewer,
                    "verdict": a.verdict,
                    "score": a.score,
                    "comment": a.comment,
                    "evidence": a.evidence,
                    "created_at": a.created_at,
                }
                for a in labels
            ]
            if reveal
            else [],
        }
    )
    return out


@router.post("/annotation-tasks/{task_id}/annotations", status_code=201)
def annotate(
    task_id: UUID, body: AnnotationIn, p: Principal = Depends(labeler), db: Session = Depends(get_db)
) -> dict[str, Any]:
    t = service.annotate(db, p, task_id, body.verdict, body.score, body.comment, body.evidence)
    return task_out(db, t, p)


@router.post("/annotation-tasks/{task_id}/adjudicate")
def adjudicate(
    task_id: UUID,
    body: AdjudicationIn,
    p: Principal = Depends(require("reviewer", person=True)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    t = service.adjudicate(db, p, task_id, body.verdict, body.score, body.comment)
    return task_out(db, t, p)


@router.post("/annotation-tasks/{task_id}/promote")
def promote(
    task_id: UUID, body: PromoteIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return service.promote(db, p, task_id, body.calibration_set_id)
