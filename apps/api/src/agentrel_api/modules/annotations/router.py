from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, reviewer, writer
from agentrel_api.core.db import get_db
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
    ex = db.get(ScenarioExecution, t.execution_id)
    run = db.get(EvaluationRun, t.run_id)
    av = db.get(AgentVersion, run.agent_version_id) if run else None
    agent = db.get(Agent, av.agent_id) if av else None
    n = db.scalar(select(func.count()).select_from(Annotation).where(Annotation.task_id == t.id))
    mine = (
        db.scalar(select(Annotation.id).where(Annotation.task_id == t.id, Annotation.reviewer == p.email))
        if p
        else None
    )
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
    limit: int = 100,
    offset: int = 0,
    p: Principal = Depends(reader),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    q = select(AnnotationTask).where(AnnotationTask.workspace_id == p.workspace_id)
    if status:
        q = q.where(AnnotationTask.status == status)
    if run_id:
        q = q.where(AnnotationTask.run_id == run_id)
    rows = db.scalars(q.order_by(AnnotationTask.created_at.desc())).all()
    items = [task_out(db, t, p) for t in rows]
    if mine:
        items = [
            i for i in items if i["assigned_to_me"] and not i["annotated_by_me"] and i["status"] == "open"
        ]
    return {"items": items[offset : offset + min(limit, 500)], "total": len(items)}


@router.post("/annotation-tasks", status_code=201)
def create_task(
    body: TaskIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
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
    task_id: UUID, body: AnnotationIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    t = service.annotate(db, p, task_id, body.verdict, body.score, body.comment, body.evidence)
    return task_out(db, t, p)


@router.post("/annotation-tasks/{task_id}/adjudicate")
def adjudicate(
    task_id: UUID, body: AdjudicationIn, p: Principal = Depends(reviewer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    t = service.adjudicate(db, p, task_id, body.verdict, body.score, body.comment)
    return task_out(db, t, p)


@router.post("/annotation-tasks/{task_id}/promote")
def promote(
    task_id: UUID, body: PromoteIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return service.promote(db, p, task_id, body.calibration_set_id)
