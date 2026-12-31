import asyncio
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, require, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import NotFound, ValidationFailed
from agentrel_api.modules.evaluations.models import ScenarioExecution
from agentrel_api.modules.judges import service
from agentrel_api.modules.judges.criteria import CRITERIA
from agentrel_api.modules.judges.models import (
    CalibrationItem,
    CalibrationResult,
    CalibrationRun,
    CalibrationSet,
    Judge,
    JudgeVersion,
)
from agentrel_api.modules.judges.runner import JudgeTask, run_judge
from agentrel_api.modules.judges.schema import JudgeDefinition
from agentrel_api.modules.scenarios import approvals

router = APIRouter(tags=["judges"])


def version_out(jv: JudgeVersion, approval: Any = None) -> dict[str, Any]:
    return {
        "id": jv.id,
        "version": jv.version,
        "definition": jv.definition,
        "digest": jv.digest,
        "created_by": jv.created_by,
        "created_at": jv.created_at,
        "approval": approvals.approval_out(approval),
    }


def run_out(db: Session, r: CalibrationRun) -> dict[str, Any]:
    jv = db.get(JudgeVersion, r.judge_version_id)
    judge = db.get(Judge, jv.judge_id) if jv else None
    cs = db.get(CalibrationSet, r.set_id)
    done = db.scalar(
        select(func.count()).select_from(CalibrationResult).where(CalibrationResult.run_id == r.id)
    )
    return {
        "id": r.id,
        "status": r.status,
        "metrics": r.metrics,
        "error": r.error,
        "created_by": r.created_by,
        "created_at": r.created_at,
        "started_at": r.started_at,
        "finished_at": r.finished_at,
        "items_total": len(r.item_ids),
        "runtime": r.runtime,
        "runtime_digest": r.runtime_digest,
        "items_done": done,
        "judge": {"id": judge.id, "slug": judge.slug, "version": jv.version, "version_id": jv.id}
        if judge and jv
        else None,
        "set": {"id": cs.id, "slug": cs.slug, "name": cs.name, "criterion": cs.criterion} if cs else None,
    }


@router.get("/judges/criteria")
def criteria(_: Principal = Depends(reader)) -> dict[str, Any]:
    return {
        "prompt_version": JudgeDefinition.model_fields["prompt_version"].default,
        "criteria": [{"id": k, **v} for k, v in CRITERIA.items()],
    }


@router.get("/judges")
def list_judges(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    out = []
    for j in db.scalars(select(Judge).where(Judge.workspace_id == p.workspace_id).order_by(Judge.slug)):
        jv = service.latest_version(db, j)
        last_cal = (
            db.scalar(
                select(CalibrationRun)
                .where(CalibrationRun.judge_version_id == jv.id, CalibrationRun.status == "completed")
                .order_by(CalibrationRun.finished_at.desc())
                .limit(1)
            )
            if jv
            else None
        )
        out.append(
            {
                "id": j.id,
                "slug": j.slug,
                "name": j.name,
                "is_default": j.is_default,
                "latest_version": j.latest_version,
                "latest": version_out(jv, approvals.judges_approved(db, [jv.id]).get(jv.id)) if jv else None,
                "latest_calibration": run_out(db, last_cal) if last_cal else None,
            }
        )
    return out


@router.post("/judges", status_code=201)
def save_judge(
    body: JudgeDefinition, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    judge, jv, created = service.save_judge(db, p, body)
    return {"judge_id": judge.id, "version": version_out(jv), "created": created}


@router.get("/judges/{judge_id}")
def get_judge(
    judge_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)
) -> dict[str, Any]:
    j = service.get_judge(db, p, judge_id)
    versions = db.scalars(
        select(JudgeVersion).where(JudgeVersion.judge_id == j.id).order_by(JudgeVersion.version.desc())
    ).all()
    approved = approvals.judges_approved(db, [v.id for v in versions])
    runs = (
        db.scalars(
            select(CalibrationRun)
            .where(CalibrationRun.judge_version_id.in_([v.id for v in versions]))
            .order_by(CalibrationRun.created_at.desc())
        ).all()
        if versions
        else []
    )
    return {
        "id": j.id,
        "slug": j.slug,
        "name": j.name,
        "is_default": j.is_default,
        "latest_version": j.latest_version,
        "versions": [version_out(v, approved.get(v.id)) for v in versions],
        "calibration_runs": [run_out(db, r) for r in runs],
    }


class ApprovalBody(BaseModel):
    verdict: Literal["approve", "withdraw"]
    comment: str = Field(default="", max_length=2000)


@router.get("/judge-versions/{version_id}/approval")
def judge_approval(
    version_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Whether somebody read this version of the judge, and what is new since it was last read."""
    return approvals.judge_state(db, service.get_judge_version(db, p, version_id))


@router.post("/judge-versions/{version_id}/approval")
def decide_judge_approval(
    version_id: UUID,
    body: ApprovalBody,
    p: Principal = Depends(require("reviewer", person=True)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Says that a reviewer read this version, or takes that back (ADR-0036). Whoever wrote it or a version
    since the last approved one cannot approve it, and no key for one use can."""
    jv = service.get_judge_version(db, p, version_id)
    return approvals.decide_judge(db, p, jv, body.verdict, body.comment)


@router.post("/judges/{judge_id}/default")
def make_default(
    judge_id: UUID, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    service.set_default(db, p, service.get_judge(db, p, judge_id))
    return {"ok": True}


class DryRunIn(BaseModel):
    execution_id: UUID
    criterion: str = "task_completion"
    rubric: str | None = None
    judge_version_id: UUID | None = None


@router.post("/judges/{judge_id}/dry-run")
def dry_run(
    judge_id: UUID, body: DryRunIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Runs a judge on a recorded execution without recording anything (for rubric work)."""
    j = service.get_judge(db, p, judge_id)
    jv = (
        service.get_judge_version(db, p, body.judge_version_id)
        if body.judge_version_id
        else service.latest_version(db, j)
    )
    if jv is None or jv.judge_id != j.id:
        raise NotFound("judge version not found")
    if body.criterion not in CRITERIA:
        raise ValidationFailed(f"unknown criterion '{body.criterion}'")
    ex = db.get(ScenarioExecution, body.execution_id)
    if ex is None or ex.workspace_id != p.workspace_id:
        raise NotFound("execution not found")
    mat = service.execution_material(db, ex)
    task = JudgeTask(criterion=body.criterion, rubric=body.rubric, **mat)
    snap = service.snapshot(db, jv)
    v = asyncio.run(run_judge(snap, task))
    return {
        "status": v.status,
        "reason": v.reason,
        "evidence": v.evidence(snap, snap.config.pass_threshold, task),
        "recorded": False,
    }


# ------------------------------------------------------------------------------ calibration


class SetIn(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{1,63}$")
    name: str = Field(min_length=1, max_length=200)
    criterion: str
    rubric: str | None = Field(default=None, max_length=4000)
    description: str = ""


class ImportIn(BaseModel):
    format: Literal["jsonl", "json", "csv"] = "jsonl"
    content: str = Field(max_length=5_000_000)


def set_out(db: Session, s: CalibrationSet) -> dict[str, Any]:
    counts = dict(
        db.execute(
            select(CalibrationItem.human_verdict, func.count())
            .where(CalibrationItem.set_id == s.id)
            .group_by(CalibrationItem.human_verdict)
        ).all()
    )
    return {
        "id": s.id,
        "slug": s.slug,
        "name": s.name,
        "criterion": s.criterion,
        "rubric": s.rubric,
        "description": s.description,
        "created_by": s.created_by,
        "created_at": s.created_at,
        "items": sum(counts.values()),
        "label_counts": counts,
    }


@router.get("/calibration-sets")
def list_sets(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(CalibrationSet)
        .where(CalibrationSet.workspace_id == p.workspace_id)
        .order_by(CalibrationSet.slug)
    ).all()
    return [set_out(db, s) for s in rows]


@router.post("/calibration-sets", status_code=201)
def create_set(body: SetIn, p: Principal = Depends(writer), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = service.create_set(db, p, body.slug, body.name, body.criterion, body.rubric, body.description)
    return set_out(db, s)


@router.get("/calibration-sets/{set_id}")
def get_set(set_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = service.get_set(db, p, set_id)
    items = db.scalars(
        select(CalibrationItem).where(CalibrationItem.set_id == s.id).order_by(CalibrationItem.external_id)
    ).all()
    runs = db.scalars(
        select(CalibrationRun).where(CalibrationRun.set_id == s.id).order_by(CalibrationRun.created_at.desc())
    ).all()
    return {
        **set_out(db, s),
        "item_list": [
            {
                "id": i.id,
                "external_id": i.external_id,
                "turns": i.turns,
                "tool_calls": i.tool_calls,
                "looked_up": i.looked_up or [],
                "state_changes": i.state_changes,
                "observed_state": i.observed_state,
                "request_context": i.request_context,
                "reference": i.reference,
                "human_verdict": i.human_verdict,
                "human_score": i.human_score,
                "labeled_by": i.labeled_by,
                "source": i.source,
            }
            for i in items
        ],
        "runs": [run_out(db, r) for r in runs],
    }


@router.post("/calibration-sets/{set_id}/import")
def import_items(
    set_id: UUID, body: ImportIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    s = service.get_set(db, p, set_id)
    return service.add_items(db, p, s, service.parse_items(body.format, body.content))


class CalRunIn(BaseModel):
    set_id: UUID
    judge_version_id: UUID


@router.post("/calibration-runs", status_code=201)
def create_cal_run(
    body: CalRunIn, p: Principal = Depends(writer), db: Session = Depends(get_db)
) -> dict[str, Any]:
    s = service.get_set(db, p, body.set_id)
    jv = service.get_judge_version(db, p, body.judge_version_id)
    return run_out(db, service.create_calibration_run(db, p, s, jv))


@router.get("/calibration-runs/compare")
def compare(
    a: UUID, b: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return service.compare_runs(db, p, a, b)


@router.get("/calibration-runs/{run_id}")
def get_cal_run(
    run_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)
) -> dict[str, Any]:
    r = db.get(CalibrationRun, run_id)
    if r is None or r.workspace_id != p.workspace_id:
        raise NotFound("calibration run not found")
    rows = db.execute(
        select(CalibrationResult, CalibrationItem)
        .join(CalibrationItem, CalibrationItem.id == CalibrationResult.item_id)
        .where(CalibrationResult.run_id == r.id)
        .order_by(CalibrationItem.external_id)
    ).all()
    return {
        **run_out(db, r),
        "results": [
            {
                "item_id": it.id,
                "external_id": it.external_id,
                "status": res.status,
                "score": res.score,
                "human_verdict": res.human_verdict,
                "human_score": it.human_score,
                "rationale": res.rationale,
                "evidence": res.evidence,
                "turns": it.turns,
                "agrees": None
                if res.status not in ("PASS", "FAIL")
                else (res.status == "PASS") == (res.human_verdict == "pass"),
            }
            for res, it in rows
        ],
    }
