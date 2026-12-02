"""Fleet overview: every number is computed from recorded rows (no synthetic metrics)."""

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader
from agentrel_api.core.db import get_db
from agentrel_api.modules.agents import service as agents
from agentrel_api.modules.agents.models import AgentVersion
from agentrel_api.modules.evaluations.models import (
    EvaluationResult,
    EvaluationRun,
    ScenarioExecution,
)
from agentrel_api.modules.evaluations.router import runs_out
from agentrel_api.modules.releases.models import Release, ReleaseDecision
from agentrel_api.modules.scenarios.models import TestSuite

router = APIRouter(tags=["overview"])


@router.get("/overview")
def overview(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    ws = p.workspace_id
    fleet = agents.summaries(db, p, agents.list_agents(db, p, None, None))
    for a in fleet:
        a.pop("versions", None)
    trends = _trends(db, ws, [a["id"] for a in fleet])
    for a in fleet:
        a["trend"] = trends.get(a["id"])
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


TREND_POINTS = 12
# Runs read per agent to find the latest suite's points among runs of other suites.
TREND_WINDOW = 60


def _trends(db: Session, ws, agent_ids: list) -> dict:
    """Pass rates of each agent's recent runs of one suite (the suite of its latest counted run),
    oldest first. A run counts when it measures the agent as written: completed, scored, without
    injected faults and not a mutant. One query for the whole fleet."""
    if not agent_ids:
        return {}
    rate = EvaluationRun.summary["task_success"]["rate"].as_float()
    ranked = (
        select(
            AgentVersion.agent_id.label("agent_id"),
            EvaluationRun.id.label("run_id"),
            EvaluationRun.created_at.label("created_at"),
            EvaluationRun.suite_id.label("suite_id"),
            AgentVersion.version.label("version"),
            rate.label("pass_rate"),
            EvaluationRun.summary["critical_failures"].as_integer().label("critical_failures"),
            func.row_number()
            .over(partition_by=AgentVersion.agent_id, order_by=EvaluationRun.created_at.desc())
            .label("n"),
        )
        .join(AgentVersion, AgentVersion.id == EvaluationRun.agent_version_id)
        .where(
            EvaluationRun.workspace_id == ws,
            AgentVersion.agent_id.in_(agent_ids),
            EvaluationRun.status == "completed",
            EvaluationRun.mode != "mutation",
            EvaluationRun.has_faults.is_(False),
            EvaluationRun.suite_id.is_not(None),
            rate.is_not(None),
        )
        .subquery()
    )
    rows = db.execute(
        select(ranked, TestSuite.slug.label("suite"))
        .join(TestSuite, TestSuite.id == ranked.c.suite_id)
        .where(ranked.c.n <= TREND_WINDOW)
        .order_by(ranked.c.agent_id, ranked.c.n)
    ).all()
    out: dict = {}
    for r in rows:  # newest first per agent
        t = out.setdefault(r.agent_id, {"suite_id": r.suite_id, "suite": r.suite, "points": []})
        if r.suite_id == t["suite_id"] and len(t["points"]) < TREND_POINTS:
            t["points"].append(
                {
                    "run_id": r.run_id,
                    "created_at": r.created_at,
                    "version": r.version,
                    "pass_rate": r.pass_rate,
                    "critical_failures": r.critical_failures or 0,
                }
            )
    for t in out.values():
        t["points"].reverse()
    return out
