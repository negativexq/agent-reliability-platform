from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.db import utcnow
from agentrel_api.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from agentrel_api.modules.annotations.models import Annotation, AnnotationTask
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.evaluations.evaluators.semantic import SEMANTIC_NAMES
from agentrel_api.modules.evaluations.models import EvaluationResult, EvaluationRun, ScenarioExecution
from agentrel_api.modules.judges import service as judges
from agentrel_api.modules.judges.agreement import inter_rater, judge_agreement
from agentrel_api.modules.judges.criteria import CRITERIA

MAX_BULK = 500


def get_task(db: Session, p: Principal, task_id: UUID, lock: bool = False) -> AnnotationTask:
    t = db.get(AnnotationTask, task_id, with_for_update=lock)
    if t is None or t.workspace_id != p.workspace_id:
        raise NotFound("annotation task not found")
    return t


def criterion_question(ex: ScenarioExecution, r: EvaluationResult) -> str:
    """What the reviewer is asked: the assertion's rubric, else the criterion's. Never the
    judge's reason, which carries its verdict and score and would anchor a blind review."""
    assertions = (ex.case_snapshot or {}).get("assertions") or []
    a = assertions[r.assertion_index] if 0 <= (r.assertion_index or 0) < len(assertions) else {}
    rubric = a.get("rubric") if isinstance(a, dict) else None
    crit = CRITERIA.get(r.evaluator, CRITERIA["custom"])
    if rubric:
        return str(rubric)[:500]
    return f"{crit['title']}: {crit['rubric']}"[:500] if r.evaluator in CRITERIA else ""


def _new_task(
    p: Principal,
    ex: ScenarioExecution,
    criterion: str,
    question: str,
    required: int,
    assignees: list[str],
    result_id: UUID | None,
) -> AnnotationTask:
    if criterion not in CRITERIA:
        raise ValidationFailed(f"unknown criterion '{criterion}'")
    return AnnotationTask(
        workspace_id=p.workspace_id,
        run_id=ex.run_id,
        execution_id=ex.id,
        evaluation_result_id=result_id,
        dedupe_key=f"{ex.id}:{criterion}:{result_id or '-'}",
        criterion=criterion,
        question=question,
        required_annotations=required,
        assignees=sorted({a.strip().lower() for a in assignees if a.strip()}),
        status="open",
        created_by=p.email,
    )


def create_task(
    db: Session,
    p: Principal,
    execution_id: UUID,
    criterion: str,
    question: str,
    required: int,
    assignees: list[str],
    result_id: UUID | None,
) -> AnnotationTask:
    ex = db.get(ScenarioExecution, execution_id)
    if ex is None or ex.workspace_id != p.workspace_id:
        raise NotFound("execution not found")
    if result_id:
        r = db.get(EvaluationResult, result_id)
        if r is None or r.execution_id != ex.id:
            raise ValidationFailed("evaluation result does not belong to this execution")
    task = _new_task(p, ex, criterion, question, required, assignees, result_id)
    db.add(task)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict("an annotation task for this execution and criterion already exists") from exc
    record(
        db,
        p,
        "annotation_task.create",
        "annotation_task",
        task.id,
        data={"execution_id": str(ex.id), "criterion": criterion},
    )
    db.commit()
    return task


def bulk_from_run(
    db: Session,
    p: Principal,
    run_id: UUID,
    scope: str,
    criterion: str,
    question: str,
    required: int,
    assignees: list[str],
) -> dict[str, Any]:
    run = db.get(EvaluationRun, run_id)
    if run is None or run.workspace_id != p.workspace_id:
        raise NotFound("evaluation run not found")
    existing = set(db.scalars(select(AnnotationTask.dedupe_key).where(AnnotationTask.run_id == run_id)))
    tasks: list[AnnotationTask] = []
    if scope == "semantic":
        rows = db.execute(
            select(EvaluationResult, ScenarioExecution)
            .join(ScenarioExecution, ScenarioExecution.id == EvaluationResult.execution_id)
            .where(EvaluationResult.run_id == run_id, EvaluationResult.evaluator.in_(SEMANTIC_NAMES))
        ).all()
        for r, ex in rows:
            crit = r.evaluator if r.evaluator in CRITERIA else "custom"
            tasks.append(
                _new_task(p, ex, crit, question or criterion_question(ex, r), required, assignees, r.id)
            )
    else:
        statuses = {
            "failed": ["failed"],
            "inconclusive": ["inconclusive", "error"],
            "all": ["passed", "failed", "inconclusive", "error"],
        }.get(scope)
        if statuses is None:
            raise ValidationFailed("scope must be semantic | failed | inconclusive | all")
        execs = db.scalars(
            select(ScenarioExecution).where(
                ScenarioExecution.run_id == run_id, ScenarioExecution.status.in_(statuses)
            )
        ).all()
        tasks = [_new_task(p, ex, criterion, question, required, assignees, None) for ex in execs]
    new = [t for t in tasks if t.dedupe_key not in existing]
    fresh = new[:MAX_BULK]
    db.add_all(fresh)
    record(
        db,
        p,
        "annotation_task.bulk_create",
        "evaluation_run",
        run_id,
        data={"scope": scope, "created": len(fresh)},
    )
    db.commit()
    return {
        "created": len(fresh),
        "skipped_existing": len(tasks) - len(new),
        "truncated": len(new) > MAX_BULK,
    }


def annotate(
    db: Session,
    p: Principal,
    task_id: UUID,
    verdict: str,
    score: float | None,
    comment: str,
    evidence: list[dict[str, Any]],
) -> AnnotationTask:
    task = get_task(db, p, task_id, lock=True)
    if task.status != "open":
        raise Conflict(f"task is {task.status}; annotations are closed")
    if task.assignees and p.email.lower() not in task.assignees:
        raise Forbidden("this task is assigned to other reviewers")
    db.add(
        Annotation(
            task_id=task.id,
            workspace_id=p.workspace_id,
            reviewer=p.email,
            verdict=verdict,
            score=score,
            comment=comment,
            evidence=evidence,
        )
    )
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict("you already annotated this task (annotations are immutable)") from exc
    labels = list(db.scalars(select(Annotation).where(Annotation.task_id == task.id)))
    if len(labels) >= task.required_annotations:
        verdicts = {a.verdict for a in labels}
        if len(verdicts) == 1:
            scores = [a.score for a in labels if a.score is not None]
            task.status, task.resolution = "resolved", "consensus"
            task.final_verdict = verdicts.pop()
            task.final_score = sum(scores) / len(scores) if scores else None
            task.resolved_by = ", ".join(sorted(a.reviewer for a in labels))
            task.resolved_at = utcnow()
        else:
            task.status = "disagreement"
    record(db, p, "annotation.create", "annotation_task", task.id, data={"verdict": verdict, "score": score})
    db.commit()
    return task


def adjudicate(
    db: Session, p: Principal, task_id: UUID, verdict: str, score: float | None, comment: str
) -> AnnotationTask:
    task = get_task(db, p, task_id, lock=True)
    if task.status != "disagreement":
        raise Conflict("only tasks with disagreeing annotations can be adjudicated")
    annotators = set(db.scalars(select(Annotation.reviewer).where(Annotation.task_id == task.id)))
    if p.email in annotators:
        raise Forbidden("the adjudicator must be independent of the annotators")
    if not comment.strip():
        raise ValidationFailed("adjudication requires a comment explaining the decision")
    task.status, task.resolution = "resolved", "adjudication"
    task.final_verdict, task.final_score = verdict, score
    task.resolved_by, task.resolved_at, task.adjudication_comment = p.email, utcnow(), comment
    record(db, p, "annotation_task.adjudicate", "annotation_task", task.id, data={"verdict": verdict})
    db.commit()
    return task


def promote(db: Session, p: Principal, task_id: UUID, set_id: UUID) -> dict[str, Any]:
    task = get_task(db, p, task_id)
    if task.status != "resolved" or task.final_verdict is None:
        raise Conflict("only resolved tasks can become calibration items")
    cs = judges.get_set(db, p, set_id)
    if cs.criterion != task.criterion:
        raise ValidationFailed(
            f"set criterion '{cs.criterion}' differs from task criterion '{task.criterion}'"
        )
    ex = db.get(ScenarioExecution, task.execution_id)
    assert ex is not None
    mat = judges.execution_material(db, ex)
    row = {
        "id": f"task-{task.id}",
        "turns": mat["turns"],
        "tool_calls": mat["tool_calls"],
        "state_changes": mat["state_changes"],
        # without what the prompts since judge-v2 show, the item would measure a judge on less than it saw
        "looked_up": mat["looked_up"],
        "observed_state": mat["observed_state"],
        "request_context": mat["request_context"],
        "human_verdict": task.final_verdict,
        "human_score": task.final_score,
        "labeled_by": task.resolved_by,
    }
    res = judges.add_items(
        db,
        p,
        cs,
        [row],
        source={
            "type": "annotation",
            "task_id": str(task.id),
            "execution_id": str(ex.id),
            "resolution": task.resolution,
        },
    )
    return {**res, "calibration_set_id": str(cs.id)}


def stats(db: Session, p: Principal) -> dict[str, Any]:
    counts = dict(
        db.execute(
            select(AnnotationTask.status, func.count())
            .where(AnnotationTask.workspace_id == p.workspace_id)
            .group_by(AnnotationTask.status)
        ).all()
    )
    labels: dict[UUID, list[str]] = {}
    for a in db.scalars(select(Annotation).where(Annotation.workspace_id == p.workspace_id)):
        labels.setdefault(a.task_id, []).append(a.verdict)
    rows = db.execute(
        select(AnnotationTask, EvaluationResult)
        .join(EvaluationResult, EvaluationResult.id == AnnotationTask.evaluation_result_id)
        .where(AnnotationTask.workspace_id == p.workspace_id, AnnotationTask.status == "resolved")
    ).all()
    judge_rows = [
        {"status": r.status, "human_verdict": t.final_verdict, "score": None, "human_score": None}
        for t, r in rows
        if r.evaluator in SEMANTIC_NAMES
    ]
    return {
        "tasks": counts,
        "inter_rater": inter_rater(list(labels.values())),
        "judge_vs_human": judge_agreement(judge_rows),
        "note": "Judge-vs-human here uses live review labels; "
        "calibration runs give the controlled measurement.",
    }
