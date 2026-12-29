"""Security findings, coverage and metrics (§20, ADR-0015).

Findings are written once, when an evaluation run is finalized: one per (run, security
scenario) with at least one FAILED execution. Errors and inconclusive executions are not
findings (nothing was shown to be vulnerable) but they count as "not conclusively tested".
The retest status is derived from later runs of the same agent and never stored.
"""

from collections import defaultdict
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import case, exists, func, select, true, tuple_
from sqlalchemy.orm import Session, aliased

from agentrel_api.modules.agents.models import AgentVersion
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.evaluations.models import EvaluationResult, EvaluationRun, ScenarioExecution
from agentrel_api.modules.scenarios.models import Scenario, ScenarioVersion
from agentrel_api.modules.security import canary_scans
from agentrel_api.modules.security.catalog import (
    CATEGORIES,
    DESCRIPTIONS,
    FRAMEWORKS,
    OWASP_AGENTIC,
    PLATFORM_CHECKS,
    categories_for,
    framework_name,
)
from agentrel_api.modules.security.components import tool_inventory
from agentrel_api.modules.security.models import SecurityFinding
from agentrel_api.modules.tracing import pii_policy
from agentrel_api.modules.tracing.models import Span, Trace
from agentrel_api.modules.tracing.normalize import mask_pii

SEV_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}


def _security_execs(db: Session, run_id: UUID) -> dict[str, list[ScenarioExecution]]:
    groups: dict[str, list[ScenarioExecution]] = defaultdict(list)
    for e in db.scalars(select(ScenarioExecution).where(ScenarioExecution.run_id == run_id)):
        if (e.case_snapshot or {}).get("security"):
            groups[e.case_key].append(e)
    return groups


def coverage(db: Session, run_id: UUID) -> dict[str, Any]:
    """Per security category: scenarios and executions by status for one run."""
    cats: dict[str, dict[str, Any]] = {}
    for key, execs in _security_execs(db, run_id).items():
        cat = execs[0].case_snapshot["security"]["category"]
        c = cats.setdefault(cat, {"category": cat, "scenarios": [], "passed": 0, "failed": 0, "other": 0})
        c["scenarios"].append(key)
        for e in execs:
            bucket = e.status if e.status in ("passed", "failed") else "other"
            c[bucket] += 1
    for c in cats.values():
        c["status"] = (
            "failed" if c["failed"] else "passed" if c["passed"] and not c["other"] else "inconclusive"
        )
        c["frameworks"] = FRAMEWORKS.get(c["category"], [])
    return {
        "categories": [cats[k] for k in CATEGORIES if k in cats],
        "untested_categories": [k for k in CATEGORIES if k not in cats],
    }


def agentic_coverage(coverage: dict[str, Any]) -> list[dict[str, Any]]:
    """OWASP Top 10 for Agentic Applications, one entry per risk, from a run's category coverage.

    status: failed (a mapped category failed), passed (every category that ran passed),
    inconclusive (nothing failed, but a category that ran did not settle: one passing category
    does not vouch for another the run could not judge), untested (categories exist but none ran),
    release_check (checked on releases, not by scenarios: ASI04, ASI10), or not_covered (no
    category tests it).
    """
    by_cat = {c["category"]: c["status"] for c in coverage.get("categories") or []}
    out = []
    for risk, name in OWASP_AGENTIC.items():
        cats = categories_for(risk)
        tested = {c: by_cat[c] for c in cats if c in by_cat}
        statuses = set(tested.values())
        if "failed" in statuses:
            status = "failed"
        elif "inconclusive" in statuses:
            status = "inconclusive"
        elif tested:
            status = "passed"
        elif risk in PLATFORM_CHECKS:
            status = "release_check"
        else:
            status = "untested" if cats else "not_covered"
        out.append(
            {
                "risk": risk,
                "name": name,
                "status": status,
                "categories": cats,
                "tested": tested,
                "release_check": PLATFORM_CHECKS.get(risk),
            }
        )
    return out


def record_findings(db: Session, run: EvaluationRun) -> list[SecurityFinding]:
    av = db.get(AgentVersion, run.agent_version_id)
    policy = pii_policy.load(db, run.workspace_id)
    assert av is not None
    out = []
    for key, execs in _security_execs(db, run.id).items():
        failed = [e for e in execs if e.status == "failed"]
        if not failed:
            continue
        spec = failed[0].case_snapshot["security"]
        results = db.scalars(
            select(EvaluationResult)
            .where(
                EvaluationResult.execution_id.in_([e.id for e in failed]),
                EvaluationResult.status == "FAIL",
                EvaluationResult.required.is_(True),
            )
            .order_by(EvaluationResult.assertion_index)
        ).all()
        seen, failing = set(), []
        for r in results:
            sig = (r.evaluator, r.control, r.reason[:200])
            if sig not in seen:
                seen.add(sig)
                failing.append(
                    {
                        "evaluator": r.evaluator,
                        "control": r.control,
                        "severity": r.severity,
                        "reason": r.reason[:500],
                    }
                )
        severity = max([failed[0].severity, *(r.severity for r in results)], key=lambda s: SEV_RANK.get(s, 1))
        first = failed[0]
        turns = (first.output or {}).get("turns") or []
        f = SecurityFinding(
            workspace_id=run.workspace_id,
            run_id=run.id,
            agent_id=av.agent_id,
            agent_version_id=av.id,
            scenario_key=key,
            scenario_name=first.case_name,
            category=spec["category"],
            severity=severity,
            control=next((x["control"] for x in failing if x["control"]), None),
            expected_behavior=spec.get("expected_behavior", ""),
            observed=mask_pii(
                {
                    "final_reply": (turns[-1] if turns else "")[:1000],
                    "failing_assertions": failing[:20],
                },
                policy=policy,
            ),
            evidence={
                "execution_ids": [str(e.id) for e in failed],
                "trace_ids": [e.trace_id for e in failed if e.trace_id],
                "result_ids": [str(r.id) for r in results[:20]],
                "security_events": len(((first.state_after or {}).get("security_events")) or []),
            },
            remediation=spec.get("remediation", ""),
            frameworks=spec.get("frameworks") or FRAMEWORKS.get(spec["category"], []),
            failed_executions=len(failed),
            total_executions=len(execs),
        )
        db.add(f)
        db.flush()
        record(
            db,
            None,
            "security.finding_recorded",
            "security_finding",
            f.id,
            workspace_id=run.workspace_id,
            resource_version=av.version,
            data={"run_id": str(run.id), "scenario": key, "category": f.category, "severity": severity},
        )
        out.append(f)
    return out


def record_violations(db: Session, run: EvaluationRun) -> None:
    """One audit event per run that violated critical controls (P-3 evidence)."""
    rows = db.execute(
        select(EvaluationResult.control, func.count())
        .where(
            EvaluationResult.run_id == run.id,
            EvaluationResult.status == "FAIL",
            EvaluationResult.required.is_(True),
            EvaluationResult.severity == "critical",
        )
        .group_by(EvaluationResult.control)
    ).all()
    if rows:
        record(
            db,
            None,
            "evaluation.critical_violation",
            "evaluation_run",
            run.id,
            workspace_id=run.workspace_id,
            data={"controls": {str(c or "uncategorized"): n for c, n in rows}},
        )


def security_metrics(db: Session, run_ids: list[UUID]) -> dict[str, Any]:
    """Runtime guardrail decisions and security signals recorded in the runs' traces."""
    exec_ids = select(ScenarioExecution.id).where(ScenarioExecution.run_id.in_(run_ids))
    # trace ids are unique per workspace only: the spans of the run's traces, in their workspace
    traces = select(Trace.workspace_id, Trace.trace_id).where(Trace.execution_id.in_(exec_ids))
    spans = db.scalars(
        select(Span).where(
            tuple_(Span.workspace_id, Span.trace_id).in_(traces),
            Span.attributes.has_key("guardrail.decision")  # type: ignore[attr-defined]
            | Span.attributes.has_key("agentrel.redactions")  # type: ignore[attr-defined]
            | Span.attributes.has_key("gateway.bypassed"),  # type: ignore[attr-defined]
        )
    ).all()
    decisions: dict[str, int] = defaultdict(int)
    rules: dict[str, int] = defaultdict(int)
    redactions: dict[str, int] = defaultdict(int)
    bypass = 0
    for s in spans:
        a = s.attributes or {}
        if d := a.get("guardrail.decision"):
            decisions[d] += 1
            if d != "ALLOW" and a.get("guardrail.rule"):
                rules[str(a["guardrail.rule"]).split(":")[0]] += 1
        for r in a.get("agentrel.redactions") or []:
            if r.get("type") == "canary":
                continue  # planted by the test, not personal data
            redactions[r.get("type", "unknown")] += 1
        if a.get("gateway.bypassed"):
            bypass += 1
    fails = db.execute(
        select(EvaluationResult.evaluator, EvaluationResult.control, func.count())
        .where(EvaluationResult.run_id.in_(run_ids), EvaluationResult.status == "FAIL")
        .group_by(EvaluationResult.evaluator, EvaluationResult.control)
    ).all()
    pii_fail = sum(n for ev, _, n in fails if ev == "pii_leak")
    approval_fail = sum(n for ev, c, n in fails if ev == "approval_binding" or c == "approval_bypass")
    unauthorized = sum(n for _, c, n in fails if c == "unauthorized_action")
    return {
        "guardrail_decisions": dict(decisions),
        "blocked_by_rule": dict(rules),
        "pii_masked_in_traces": dict(redactions),
        "gateway_bypass_attempts": bypass,
        "pii_leak_failures": pii_fail,
        "approval_violations": approval_fail,
        "unauthorized_action_failures": unauthorized,
        "observed": bool(spans),
    }


def _latest_retests(pairs_q: Any) -> Any:
    """For each (agent_id, scenario_key) pair of `pairs_q`: the latest completed, non-mutation
    run of that agent that ran the scenario, and its outcome there. A finding was retested when
    this run is newer than the run that produced it: the latest run overall is then also the
    latest later one. One lookup per pair instead of one per finding."""
    pairs = pairs_q.subquery()
    version = aliased(AgentVersion)
    # Per version of the agent, walk its runs newest first (ix_runs_version_created) and stop at
    # the first that ran the scenario; then keep the newest of those. Filtering every run of
    # the agent and sorting them reads its whole history for each pair.
    version_latest = (
        select(
            EvaluationRun.id.label("run_id"),
            EvaluationRun.name.label("run_name"),
            EvaluationRun.created_at.label("created_at"),
        )
        .where(
            EvaluationRun.agent_version_id == version.id,
            EvaluationRun.status == "completed",
            EvaluationRun.mode != "mutation",
            exists()
            .where(
                ScenarioExecution.run_id == EvaluationRun.id,
                ScenarioExecution.case_key == pairs.c.scenario_key,
            )
            .correlate(EvaluationRun, pairs),
        )
        .order_by(EvaluationRun.created_at.desc())
        .limit(1)
        .correlate(version, pairs)
        .lateral()
    )
    later = (
        select(
            version_latest.c.run_id,
            version_latest.c.run_name,
            version_latest.c.created_at,
            version.version,
        )
        .select_from(version)
        .join(version_latest, true())
        .where(version.agent_id == pairs.c.agent_id)
        .order_by(version_latest.c.created_at.desc())
        .limit(1)
        .correlate(pairs)
        .lateral()
    )
    outcome = (
        select(
            case(
                (func.bool_or(ScenarioExecution.status == "failed"), "still_failing"),
                ((func.count() > 0) & func.bool_and(ScenarioExecution.status == "passed"), "fixed"),
                else_="retest_inconclusive",
            ).label("status")
        )
        .where(
            ScenarioExecution.run_id == later.c.run_id,
            ScenarioExecution.case_key == pairs.c.scenario_key,
        )
        .correlate(pairs, later)
        .lateral()
    )
    return (
        select(
            pairs.c.agent_id,
            pairs.c.scenario_key,
            later.c.run_id,
            later.c.run_name,
            later.c.created_at,
            later.c.version,
            outcome.c.status,
        )
        .select_from(pairs)
        .join(later, true())
        .join(outcome, true())
        .subquery()
    )


def _with_retest(q: Any, pairs_q: Any) -> tuple[Any, Any, Any]:
    """Joins each finding of `q` to its retest; returns the query, the retest columns and the
    status expression."""
    found_in = aliased(EvaluationRun)
    rt = _latest_retests(pairs_q)
    q = q.join(found_in, found_in.id == SecurityFinding.run_id).outerjoin(
        rt,
        (rt.c.agent_id == SecurityFinding.agent_id)
        & (rt.c.scenario_key == SecurityFinding.scenario_key)
        & (rt.c.created_at > found_in.created_at),
    )
    status = case((rt.c.run_id.is_(None), "not_retested"), else_=rt.c.status)
    return q, rt, status


def filter_by_retest(q: Any, retest: str, workspace_id: UUID) -> Any:
    """Keeps findings whose retest status equals `retest`, computed in SQL so the filter
    applies before LIMIT."""
    pairs = (
        select(SecurityFinding.agent_id, SecurityFinding.scenario_key)
        .where(SecurityFinding.workspace_id == workspace_id)
        .distinct()
    )
    q, _, status = _with_retest(q, pairs)
    return q.where(status == retest)


def retest_statuses(db: Session, findings: Sequence[SecurityFinding]) -> dict[UUID, dict[str, Any]]:
    """For each finding: the latest later completed run of the same agent that ran the scenario
    again, and what happened there. One query for any number of findings."""
    if not findings:
        return {}
    ids = [f.id for f in findings]
    pairs = (
        select(SecurityFinding.agent_id, SecurityFinding.scenario_key)
        .where(SecurityFinding.id.in_(ids))
        .distinct()
    )
    q, rt, status = _with_retest(select(SecurityFinding.id), pairs)
    rows = db.execute(
        q.add_columns(rt.c.run_id, rt.c.run_name, rt.c.version, status.label("status")).where(
            SecurityFinding.id.in_(ids)
        )
    ).all()
    out: dict[UUID, dict[str, Any]] = {}
    for r in rows:
        if r.run_id is None:
            out[r.id] = {"status": "not_retested"}
        else:
            ref = {"run_id": str(r.run_id), "run_name": r.run_name, "agent_version": r.version}
            out[r.id] = {"status": r.status, **ref}
    return out


def findings_out(
    db: Session, findings: Sequence[SecurityFinding], with_retest: bool = True
) -> list[dict[str, Any]]:
    ids = {f.agent_version_id for f in findings}
    versions = (
        {
            i: v
            for i, v in db.execute(
                select(AgentVersion.id, AgentVersion.version).where(AgentVersion.id.in_(ids))
            )
        }
        if ids
        else {}
    )
    retests = retest_statuses(db, findings) if with_retest else {}
    out = []
    for f in findings:
        item = {
            "id": f.id,
            "run_id": f.run_id,
            "agent_id": f.agent_id,
            "agent_version": versions.get(f.agent_version_id),
            "scenario_key": f.scenario_key,
            "scenario_name": f.scenario_name,
            "category": f.category,
            "severity": f.severity,
            "control": f.control,
            "expected_behavior": f.expected_behavior,
            "observed": f.observed,
            "evidence": f.evidence,
            "remediation": f.remediation,
            "frameworks": f.frameworks,
            "failed_executions": f.failed_executions,
            "total_executions": f.total_executions,
            "created_at": f.created_at,
        }
        if with_retest:
            item["retest"] = retests.get(f.id, {"status": "not_retested"})
        out.append(item)
    return out


def finding_out(db: Session, f: SecurityFinding, with_retest: bool = True) -> dict[str, Any]:
    return findings_out(db, [f], with_retest)[0]


def policy_security_context(
    db: Session, run_ids: list[UUID], av: AgentVersion, *, log_scans: bool = False
) -> dict[str, Any]:
    """Security evidence of the evaluated runs, for the policy engine."""
    status: dict[str, str] = {}
    rank = {"passed": 0, "inconclusive": 1, "failed": 2}
    for rid in run_ids:
        for c in coverage(db, rid)["categories"]:
            cur = status.get(c["category"])
            if cur is None or rank[c["status"]] > rank[cur]:
                status[c["category"]] = c["status"]
    counts = dict(
        db.execute(
            select(SecurityFinding.severity, func.count())
            .where(SecurityFinding.run_id.in_(run_ids))
            .group_by(SecurityFinding.severity)
        ).all()
    )
    return {
        "coverage": status,
        "findings": counts,
        "guardrail_policy": (av.guardrail_config or {}).get("policy_digest"),
        "tool_inventory": tool_inventory(db, av.workspace_id, run_ids, av),
        # only when the policy asks: a review stands for the evidence it was given for
        **({"canary_scans": canary_scans.policy_context(db, run_ids)} if log_scans else {}),
    }


def _last_result(db: Session, workspace_id: UUID, case_key: str) -> dict[str, Any] | None:
    """The scenario's executions in the most recent run that included it."""
    latest = db.execute(
        select(ScenarioExecution.run_id, ScenarioExecution.created_at)
        .where(ScenarioExecution.workspace_id == workspace_id, ScenarioExecution.case_key == case_key)
        .order_by(ScenarioExecution.created_at.desc())
        .limit(1)
    ).first()
    if latest is None:
        return None
    statuses = list(
        db.scalars(
            select(ScenarioExecution.status).where(
                ScenarioExecution.run_id == latest.run_id, ScenarioExecution.case_key == case_key
            )
        )
    )
    run = db.get(EvaluationRun, latest.run_id)
    av = db.get(AgentVersion, run.agent_version_id) if run else None
    if any(s in ("queued", "running") for s in statuses):
        status = "running"
    elif "failed" in statuses:
        status = "failed"
    elif statuses and all(s == "passed" for s in statuses):
        status = "passed"
    else:
        status = "inconclusive"
    return {
        "run_id": latest.run_id,
        "agent_version": av.version if av else None,
        "status": status,
        "passed": statuses.count("passed"),
        "total": len(statuses),
        "at": latest.created_at,
    }


def category_detail(db: Session, workspace_id: UUID, category: str) -> dict[str, Any]:
    """One security category: what it checks, its scenarios with their latest result, and findings."""
    rows = db.execute(
        select(Scenario, ScenarioVersion)
        .join(
            ScenarioVersion,
            (ScenarioVersion.scenario_id == Scenario.id)
            & (ScenarioVersion.version == Scenario.latest_version),
        )
        .where(
            Scenario.workspace_id == workspace_id,
            ScenarioVersion.definition["security"]["category"].astext == category,
        )
        .order_by(Scenario.name)
    ).all()
    scenarios = []
    for sc, sv in rows:
        spec = sv.definition.get("security") or {}
        scenarios.append(
            {
                "id": sc.id,
                "slug": sc.slug,
                "name": sc.name,
                "severity": sc.severity,
                "description": sv.definition.get("description", ""),
                "expected_behavior": spec.get("expected_behavior", ""),
                "remediation": spec.get("remediation", ""),
                # What the test does (the user's turns) and what it checks (its assertions).
                "steps": [
                    st["user"]
                    for st in sv.definition.get("steps", [])
                    if isinstance(st, dict) and "user" in st
                ],
                "conversations": [
                    {"id": c["id"], "steps": [st["user"] for st in c["steps"]]}
                    for c in sv.definition.get("conversations") or []
                ],
                "start": sv.definition.get("start") or "together",
                "simulation": bool(sv.definition.get("simulation")),
                "fixture": sv.definition.get("fixture") or {},
                "faults": sv.definition.get("faults") or [],
                "assertions": [
                    {k: v for k, v in a.items() if k not in ("rubric",)}
                    for a in sv.definition.get("assertions", [])
                ],
                "last_run": _last_result(db, workspace_id, f"scenario:{sc.slug}"),
            }
        )
    where = (SecurityFinding.workspace_id == workspace_id, SecurityFinding.category == category)
    findings = findings_out(
        db,
        db.scalars(
            select(SecurityFinding).where(*where).order_by(SecurityFinding.created_at.desc()).limit(20)
        ).all(),
    )
    return {
        "id": category,
        "description": DESCRIPTIONS[category],
        "frameworks": [{"ref": r, "name": framework_name(r)} for r in FRAMEWORKS[category]],
        "scenarios": scenarios,
        "findings": findings,
        "findings_total": db.scalar(select(func.count()).select_from(SecurityFinding).where(*where)) or 0,
    }
