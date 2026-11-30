"""Fleet overview: every number is computed from recorded rows (no synthetic metrics)."""

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader
from agentrel_api.core.db import get_db
from agentrel_api.modules.agents import service as agents
from agentrel_api.modules.evaluations.models import (
    EvaluationResult,
    EvaluationRun,
    ScenarioExecution,
)
from agentrel_api.modules.evaluations.router import runs_out
from agentrel_api.modules.releases.models import Release, ReleaseDecision

router = APIRouter(tags=["overview"])


@router.get("/overview")
def overview(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    ws = p.workspace_id
    fleet = agents.summaries(db, p, agents.list_agents(db, p, None, None))
    for a in fleet:
        a.pop("versions", None)
    runs = db.scalars(
        select(EvaluationRun)
        .where(EvaluationRun.workspace_id == ws)
        .order_by(EvaluationRun.created_at.desc())
        .limit(8)
    ).all()
    latest_decisions = db.execute(
        select(ReleaseDecision.release_id, ReleaseDecision.decision)
        .ext(distinct_on(ReleaseDecision.release_id))
        .where(ReleaseDecision.workspace_id == ws)
        .order_by(ReleaseDecision.release_id, ReleaseDecision.created_at.desc())
    ).all()
    decision_counts: dict[str, int] = {}
    for _, d in latest_decisions:
        decision_counts[d] = decision_counts.get(d, 0) + 1
    findings = db.execute(
        select(
            EvaluationResult,
            ScenarioExecution.case_key,
            ScenarioExecution.case_name,
            ScenarioExecution.trace_id,
        )
        .join(ScenarioExecution, ScenarioExecution.id == EvaluationResult.execution_id)
        .where(
            EvaluationResult.workspace_id == ws,
            EvaluationResult.status == "FAIL",
            EvaluationResult.severity == "critical",
        )
        .order_by(EvaluationResult.created_at.desc())
        .limit(10)
    ).all()
    return {
        "counts": {
            "agents": len(fleet),
            "runs": db.scalar(
                select(func.count()).select_from(EvaluationRun).where(EvaluationRun.workspace_id == ws)
            )
            or 0,
            "releases": db.scalar(select(func.count()).select_from(Release).where(Release.workspace_id == ws))
            or 0,
            "release_decisions": decision_counts,
            "agents_attention": sum(
                1
                for a in fleet
                if (a["last_run"] or {}).get("critical_failures")
                or a["release_status"] in ("BLOCK", "INCONCLUSIVE")
            ),
        },
        "fleet": fleet,
        "recent_runs": runs_out(db, runs),
        "critical_findings": [
            {
                "execution_id": r.execution_id,
                "run_id": r.run_id,
                "case_key": case_key,
                "case_name": case_name,
                "trace_id": trace_id,
                "evaluator": r.evaluator,
                "control": r.control,
                "reason": r.reason,
                "created_at": r.created_at,
            }
            for r, case_key, case_name, trace_id in findings
        ],
    }
