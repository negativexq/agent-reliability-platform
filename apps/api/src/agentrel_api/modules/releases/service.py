"""Release candidates, deterministic gate evaluation, human review and evidence."""

from dataclasses import asdict
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.db import utcnow
from agentrel_api.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.agents.service import ensure_active
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.datasets.models import DatasetVersion
from agentrel_api.modules.deployments.service import run_provenance
from agentrel_api.modules.evaluations.models import EvaluationRun
from agentrel_api.modules.evaluations.service import run_metrics
from agentrel_api.modules.experiments.compare import comparability
from agentrel_api.modules.experiments.service import bundle
from agentrel_api.modules.identity.models import Workspace
from agentrel_api.modules.judges.service import calibration_for_versions
from agentrel_api.modules.model_proxy import tools as proxy_tools
from agentrel_api.modules.mutations.service import latest_trace_mutation, mutation_categories
from agentrel_api.modules.policies.engine import PolicyContext, evaluate_policy
from agentrel_api.modules.policies.models import Policy, PolicyVersion
from agentrel_api.modules.policies.schema import PolicyDefinition
from agentrel_api.modules.releases.attestation import sign_decision
from agentrel_api.modules.releases.gate import GateDecision, Review, decide, evidence_document
from agentrel_api.modules.releases.models import Release, ReleaseDecision, ReleaseReview
from agentrel_api.modules.security.service import policy_security_context


def _runs(db: Session, p: Principal, run_ids: list[UUID]) -> list[EvaluationRun]:
    runs = list(db.scalars(select(EvaluationRun).where(EvaluationRun.id.in_(run_ids))).all())
    if len(runs) != len(set(run_ids)) or any(r.workspace_id != p.workspace_id for r in runs):
        raise NotFound("evaluation run not found")
    mutated = [str(r.id) for r in runs if r.mode == "mutation"]
    if mutated:
        raise ValidationFailed(
            "behavioural mutation runs execute a deliberately modified agent config and cannot be "
            f"release evidence: {', '.join(mutated)}"
        )
    return runs


def _run_info(db: Session, r: EvaluationRun) -> dict[str, Any]:
    s = r.summary or {}
    return {
        "id": str(r.id),
        "status": r.status,
        "agent_version_id": str(r.agent_version_id),
        "total": s.get("total", r.total_executions),
        "terminal": s.get("terminal", 0),
        "provenance": run_provenance(db, r),
    }


def _baseline(
    db: Session, p: Principal, agent: Agent, runs: list[EvaluationRun], baseline_run_id: UUID
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Baseline metrics and how it compares with the candidate evidence (ADR-0018).

    A baseline is only a baseline for the same agent, run over the same cases (same scenario
    versions, dataset version, fault profile, evaluator versions and repeats) as a candidate
    run. The candidate run it matches best is the one the regression is measured against.
    """
    base_run = _runs(db, p, [baseline_run_id])[0]
    if base_run.status != "completed":
        raise ValidationFailed("baseline run is not completed")
    if any(r.id == base_run.id for r in runs):
        raise ValidationFailed("the baseline run cannot also be candidate evidence")
    base_av = db.get(AgentVersion, base_run.agent_version_id)
    if base_av is None or base_av.agent_id != agent.id:
        raise ValidationFailed("the baseline run tested another agent")
    base = bundle(db, base_run)
    best: tuple[EvaluationRun, list[str], dict[str, Any]] | None = None
    for r in runs:
        cand = bundle(db, r)
        reasons, _ = comparability(base, cand)
        if best is None or len(reasons) < len(best[1]):
            best = (r, reasons, cand["metrics"])
    assert best is not None
    run, reasons, cand_metrics = best
    return base["metrics"], {
        "baseline_run_id": str(base_run.id),
        "baseline_version": base_av.version,
        "candidate_run_id": str(run.id),
        "comparable": not reasons,
        "reasons": reasons,
        "candidate": cand_metrics,
    }


def _evaluate(
    db: Session,
    p: Principal,
    policy: PolicyDefinition,
    *,
    agent: Agent,
    av: AgentVersion,
    release_digest: str,
    release_av_id: UUID,
    run_ids: list[UUID],
    baseline_run_id: UUID | None,
    reviews: list[Review],
) -> tuple[GateDecision, dict[str, Any], list[EvaluationRun]]:
    runs = _runs(db, p, run_ids)
    metrics = run_metrics(db, run_ids)
    baseline = comparison = None
    if baseline_run_id:
        baseline, comparison = _baseline(db, p, agent, runs, baseline_run_id)
    ctx = PolicyContext(
        agent_risk_level=agent.risk_level,
        release_artifact_digest=release_digest,
        version_artifact_digest=av.artifact_digest,
        release_agent_version_id=str(release_av_id),
        runs=[_run_info(db, r) for r in runs],
        baseline=baseline,
        baseline_comparison=comparison,
        judge_calibration=calibration_for_versions(
            db, p.workspace_id, list(metrics.get("judges_used") or {})
        ),
        mutation=latest_trace_mutation(db, p.workspace_id, [r.id for r in runs]),
        mutation_categories=mutation_categories(
            db, p.workspace_id, [r.id for r in runs], list(policy.mutation.categories)
        ),
        security={
            **policy_security_context(
                db, [r.id for r in runs], av, log_scans=policy.security.require_canary_log_scan
            ),
            # only when the policy asks: a review stands for the evidence it was given for
            **(
                {
                    "tool_definitions": proxy_tools.policy_context(
                        db, av, [r.id for r in runs], baseline_run_id
                    )
                }
                if policy.security.require_stable_tool_definitions
                else {}
            ),
        },
    )
    rules = evaluate_policy(policy, metrics, ctx)
    bound = {"policy": sha256_digest(policy.model_dump(mode="json")), "context": asdict(ctx)}
    return decide(policy, rules, release_digest, reviews, bound=bound), metrics, runs


def simulate(
    db: Session, p: Principal, policy: PolicyDefinition, run_ids: list[UUID], baseline_run_id: UUID | None
) -> dict[str, Any]:
    runs = _runs(db, p, run_ids)
    av = db.get(AgentVersion, runs[0].agent_version_id)
    assert av is not None
    agent = db.get(Agent, av.agent_id)
    assert agent is not None
    gd, metrics, _ = _evaluate(
        db,
        p,
        policy,
        agent=agent,
        av=av,
        release_digest=av.artifact_digest,
        release_av_id=av.id,
        run_ids=run_ids,
        baseline_run_id=baseline_run_id,
        reviews=[],
    )
    return {
        "decision": gd.decision,
        "reason": gd.reason,
        "simulated": True,
        "rule_results": [r.as_dict() for r in gd.rules],
        "metrics": {k: v for k, v in metrics.items() if k != "per_case"},
    }


def get_release(db: Session, p: Principal, release_id: UUID) -> Release:
    rel = db.get(Release, release_id)
    if rel is None or rel.workspace_id != p.workspace_id:
        raise NotFound("release not found")
    return rel


def create_release(
    db: Session,
    p: Principal,
    *,
    name: str,
    agent_version_id: UUID,
    policy_version_id: UUID,
    run_ids: list[UUID],
    baseline_run_id: UUID | None,
    artifact_digest: str | None,
) -> Release:
    av = db.get(AgentVersion, agent_version_id)
    if av is None or av.workspace_id != p.workspace_id:
        raise NotFound("agent version not found")
    ensure_active(db, av.agent_id)
    pv = db.get(PolicyVersion, policy_version_id)
    if pv is None or pv.workspace_id != p.workspace_id:
        raise NotFound("policy version not found")
    _runs(db, p, run_ids + ([baseline_run_id] if baseline_run_id else []))
    rel = Release(
        workspace_id=p.workspace_id,
        name=name or f"{av.version}",
        agent_version_id=av.id,
        artifact_digest=artifact_digest or av.artifact_digest,
        policy_version_id=pv.id,
        evaluation_run_ids=[str(r) for r in run_ids],
        baseline_run_id=baseline_run_id,
        created_by=p.email,
    )
    db.add(rel)
    db.flush()
    record(
        db,
        p,
        "release.create",
        "release",
        rel.id,
        resource_version=av.version,
        data={
            "artifact_digest": rel.artifact_digest,
            "policy_version_id": str(pv.id),
            "runs": rel.evaluation_run_ids,
        },
    )
    db.commit()
    return rel


def _reviews(db: Session, rel: Release) -> list[Review]:
    rows = db.execute(
        select(ReleaseReview, ReleaseDecision)
        .join(ReleaseDecision, ReleaseDecision.id == ReleaseReview.decision_id)
        .where(ReleaseReview.release_id == rel.id)
    ).all()
    return [
        Review(r.verdict, r.reviewer, d.evidence.get("fingerprint", ""), r.artifact_digest) for r, d in rows
    ]


def evaluate_release(db: Session, p: Principal, rel: Release) -> ReleaseDecision:
    # Serialize concurrent evaluations of the same release.
    db.execute(select(Release.id).where(Release.id == rel.id).with_for_update())
    av = db.get(AgentVersion, rel.agent_version_id)
    pv = db.get(PolicyVersion, rel.policy_version_id)
    assert av is not None and pv is not None
    agent = db.get(Agent, av.agent_id)
    pol = db.get(Policy, pv.policy_id)
    assert agent is not None and pol is not None
    policy = PolicyDefinition.model_validate(pv.definition)
    run_ids = [UUID(r) for r in rel.evaluation_run_ids]
    reviews = _reviews(db, rel)
    gd, metrics, runs = _evaluate(
        db,
        p,
        policy,
        agent=agent,
        av=av,
        release_digest=rel.artifact_digest,
        release_av_id=rel.agent_version_id,
        run_ids=run_ids,
        baseline_run_id=rel.baseline_run_id,
        reviews=reviews,
    )
    run_evidence = []
    for r in runs:
        dv = db.get(DatasetVersion, r.dataset_version_id) if r.dataset_version_id else None
        run_evidence.append(
            {
                "id": str(r.id),
                "status": r.status,
                "suite_id": str(r.suite_id) if r.suite_id else None,
                "dataset_version": {"id": str(dv.id), "version": dv.version, "digest": dv.content_digest}
                if dv
                else None,
                "evaluator_versions": (r.summary or {}).get("evaluator_versions", {}),
                "provenance": run_provenance(db, r),
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            }
        )
    evidence, digest = evidence_document(
        release={"id": str(rel.id), "name": rel.name, "artifact_digest": rel.artifact_digest},
        agent={"id": str(agent.id), "slug": agent.slug, "risk_level": agent.risk_level},
        agent_version={
            "id": str(av.id),
            "version": av.version,
            "artifact_digest": av.artifact_digest,
            "artifact": av.artifact or {},
            "source_commit": av.source_commit,
            "prompt_version": av.prompt_version,
            "model_identifier": av.model_identifier,
            "model_parameters": av.model_parameters,
            "agent_config": av.agent_config,
        },
        policy={"id": str(pol.id), "slug": pol.slug, "version": pv.version, "digest": pv.digest},
        evaluation_runs=run_evidence,
        baseline_run_id=str(rel.baseline_run_id) if rel.baseline_run_id else None,
        metrics={k: v for k, v in metrics.items() if k != "per_case"},
        per_case=metrics["per_case"],
        reviews=[r.__dict__ for r in reviews],
        decision=gd.decision,
        reason=gd.reason,
        fingerprint=gd.fingerprint,
        decided_by=p.email,
        decided_at=utcnow().isoformat(),
        decision_authority="deterministic policy engine (no LLM)",
    )
    rule_results = [r.as_dict() for r in gd.rules]
    # Decisions are immutable rows: the attestation names the decision's id, so the id is chosen
    # here and the decision is written once, already signed (ADR-0025).
    decision_id = uuid4()
    ws = db.get(Workspace, p.workspace_id)
    dec = ReleaseDecision(
        id=decision_id,
        release_id=rel.id,
        workspace_id=p.workspace_id,
        decision=gd.decision,
        reason=gd.reason,
        rule_results=rule_results,
        evidence=evidence,
        evidence_digest=digest,
        created_by=p.email,
        attestation=sign_decision(
            decision_id=str(decision_id),
            workspace=ws.slug if ws else str(p.workspace_id),
            evidence=evidence,
            evidence_digest=digest,
            rule_results=rule_results,
        ),
    )
    db.add(dec)
    db.flush()
    record(
        db,
        p,
        "release.evaluate",
        "release",
        rel.id,
        resource_version=av.version,
        data={"decision": gd.decision, "reason": gd.reason, "evidence_digest": digest},
    )
    db.commit()
    return dec


def latest_decision(db: Session, rel: Release) -> ReleaseDecision | None:
    return db.scalars(
        select(ReleaseDecision)
        .where(ReleaseDecision.release_id == rel.id)
        .order_by(ReleaseDecision.created_at.desc())
        .limit(1)
    ).first()


def review_release(db: Session, p: Principal, rel: Release, verdict: str, comment: str) -> ReleaseDecision:
    if rel.created_by == p.email:
        raise Forbidden("separation of duties: the release creator cannot review it")
    dec = latest_decision(db, rel)
    if dec is None:
        raise Conflict("evaluate the release before reviewing it")
    if verdict == "approve" and dec.decision != "REVIEW":
        raise Conflict(f"only a REVIEW decision can be approved (current: {dec.decision})")
    db.add(
        ReleaseReview(
            release_id=rel.id,
            decision_id=dec.id,
            workspace_id=p.workspace_id,
            artifact_digest=rel.artifact_digest,
            reviewer=p.email,
            verdict=verdict,
            comment=comment,
        )
    )
    record(
        db,
        p,
        f"release.review.{verdict}",
        "release",
        rel.id,
        data={"decision_id": str(dec.id), "comment": comment, "artifact_digest": rel.artifact_digest},
    )
    db.commit()
    return evaluate_release(db, p, rel)
