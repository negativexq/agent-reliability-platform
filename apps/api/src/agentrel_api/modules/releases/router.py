from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from agentrel_api.core import one_agent
from agentrel_api.core.auth import Principal, reader, require, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import NotFound
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.policies.models import Policy, PolicyVersion
from agentrel_api.modules.policies.service import approval_out, approvals_of
from agentrel_api.modules.releases import attestation, service, withdrawals
from agentrel_api.modules.releases.models import Release, ReleaseDecision, ReleaseReview
from agentrel_api.modules.scenarios.approvals import release_tests

router = APIRouter(tags=["releases"])


class ReleaseCreate(BaseModel):
    name: str = ""
    agent_version_id: UUID
    policy_version_id: UUID
    evaluation_run_ids: list[UUID] = Field(min_length=1, max_length=20)
    baseline_run_id: UUID | None = None
    artifact_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")


class ReviewBody(BaseModel):
    verdict: Literal["approve", "reject"]
    comment: str = Field(default="", max_length=4000)


class WithdrawBody(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


def decision_out(d: ReleaseDecision, full: bool = False) -> dict[str, Any]:
    out = {
        "id": d.id,
        "decision": d.decision,
        "reason": d.reason,
        "created_at": d.created_at,
        "created_by": d.created_by,
        "evidence_digest": d.evidence_digest,
        "rule_results": d.rule_results,
        "attestation": attestation.summary(d.attestation),
    }
    if full:
        out["evidence"] = d.evidence
    return out


def completeness(d: ReleaseDecision) -> dict[str, Any]:
    """What the decision's evidence leaves out, whatever the policy made of it. None: the decision is
    from before this was recorded."""
    m = (d.evidence or {}).get("metrics") or {}
    judges = m.get("judge_evidence")
    return {
        "other_runs": (d.evidence or {}).get("other_runs"),
        "judges": judges
        and {k: v if isinstance(v, int) else {"total": len(v), "first": v[:20]} for k, v in judges.items()},
        "undecided": {
            "total": len(m.get("undecided_results") or []),
            "first": (m.get("undecided_results") or [])[:20],
        },
        "incomplete_traces": len(m.get("incomplete_traces") or []),
    }


_UNSET: Any = object()


def release_out(
    db: Session, rel: Release, detail: bool = False, latest: ReleaseDecision | None = _UNSET
) -> dict[str, Any]:
    av = db.get(AgentVersion, rel.agent_version_id)
    agent = db.get(Agent, av.agent_id) if av else None
    pv = db.get(PolicyVersion, rel.policy_version_id)
    pol = db.get(Policy, pv.policy_id) if pv else None
    if latest is _UNSET:
        latest = service.latest_decision(db, rel)
    out: dict[str, Any] = {
        "id": rel.id,
        "name": rel.name,
        "created_by": rel.created_by,
        "created_at": rel.created_at,
        "artifact_digest": rel.artifact_digest,
        "agent": {"id": agent.id, "slug": agent.slug, "name": agent.name, "risk_level": agent.risk_level}
        if agent
        else None,
        "agent_version": {"id": av.id, "version": av.version, "artifact_digest": av.artifact_digest}
        if av
        else None,
        "policy": {"id": pol.id, "slug": pol.slug, "version": pv.version, "version_id": pv.id}
        if pol and pv
        else None,
        "evaluation_run_ids": rel.evaluation_run_ids,
        "baseline_run_id": rel.baseline_run_id,
        "decision": decision_out(latest) if latest else None,
    }
    if detail:
        from agentrel_api.modules.deployments.models import Deployment, Environment
        from agentrel_api.modules.deployments.service import deployment_brief, load_refs

        if pv and out["policy"]:
            out["policy"]["approval"] = approval_out(approvals_of(db, [pv.id]).get(pv.id))
        if w := withdrawals.last_withdrawals(db, rel.workspace_id, [rel.artifact_digest]).get(
            rel.artifact_digest
        ):
            out["withdrawal"] = {
                **withdrawals.withdrawal_out(w, latest),
                "serving": [
                    {"id": i, "environment": slug}
                    for i, slug in db.execute(
                        select(Deployment.id, Environment.slug)
                        .join(Environment, Environment.id == Deployment.environment_id)
                        .where(
                            Deployment.workspace_id == rel.workspace_id,
                            Deployment.artifact_digest == rel.artifact_digest,
                            Deployment.active,
                        )
                        .order_by(Environment.slug)
                    )
                ],
            }
        if latest:
            out["decision"]["completeness"] = completeness(latest)
            out["tests"] = release_tests(db, latest.evidence or {})
        from agentrel_api.modules.evaluations.models import EvaluationRun

        ids = [UUID(str(r)) for r in rel.evaluation_run_ids] + (
            [UUID(str(rel.baseline_run_id))] if rel.baseline_run_id else []
        )
        # run names, so the page can say which runs are the evidence instead of bare ids
        runs = db.scalars(select(EvaluationRun).where(EvaluationRun.id.in_(ids))).all()
        out["run_names"] = {str(r.id): r.name for r in runs}
        out["history"] = [
            decision_out(d)
            for d in db.scalars(
                select(ReleaseDecision)
                .where(ReleaseDecision.release_id == rel.id)
                .order_by(ReleaseDecision.created_at.desc())
            ).all()
        ]
        deps = db.scalars(
            select(Deployment).where(Deployment.release_id == rel.id).order_by(Deployment.created_at.desc())
        ).all()
        refs = load_refs(db, list(deps))
        out["deployments"] = [deployment_brief(db, d, refs) for d in deps]
        out["reviews"] = [
            {
                "id": r.id,
                "reviewer": r.reviewer,
                "verdict": r.verdict,
                "comment": r.comment,
                "decision_id": r.decision_id,
                "created_at": r.created_at,
            }
            for r in db.scalars(
                select(ReleaseReview)
                .where(ReleaseReview.release_id == rel.id)
                .order_by(ReleaseReview.created_at)
            ).all()
        ]
    return out


@router.get("/releases")
def list_releases(
    agent_id: UUID | None = None, db: Session = Depends(get_db), p: Principal = Depends(reader)
):
    q = select(Release).where(Release.workspace_id == p.workspace_id)
    if agent_id:
        q = q.join(AgentVersion, AgentVersion.id == Release.agent_version_id).where(
            AgentVersion.agent_id == agent_id
        )
    rows = db.scalars(q.order_by(Release.created_at.desc()).limit(200)).all()
    if not rows:
        return []
    # Load the related rows once; `release_out` then finds them in the session. The identity
    # map holds rows weakly, so keep references until the list is built.
    versions = db.scalars(
        select(AgentVersion).where(AgentVersion.id.in_({r.agent_version_id for r in rows}))
    ).all()
    agents = db.scalars(select(Agent).where(Agent.id.in_({v.agent_id for v in versions}))).all()
    pvs = db.scalars(
        select(PolicyVersion).where(PolicyVersion.id.in_({r.policy_version_id for r in rows}))
    ).all()
    pols = db.scalars(select(Policy).where(Policy.id.in_({v.policy_id for v in pvs}))).all()
    latest = {
        d.release_id: d
        for d in db.scalars(
            select(ReleaseDecision)
            .where(ReleaseDecision.release_id.in_([r.id for r in rows]))
            .ext(distinct_on(ReleaseDecision.release_id))
            .order_by(ReleaseDecision.release_id, ReleaseDecision.created_at.desc())
        )
    }
    items = [release_out(db, r, latest=latest.get(r.id)) for r in rows]
    del versions, agents, pvs, pols
    return items


@router.post("/releases", status_code=201)
def create_release(body: ReleaseCreate, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    rel = service.create_release(
        db,
        p,
        name=body.name,
        agent_version_id=body.agent_version_id,
        policy_version_id=body.policy_version_id,
        run_ids=body.evaluation_run_ids,
        baseline_run_id=body.baseline_run_id,
        artifact_digest=body.artifact_digest,
    )
    return release_out(db, rel)


@router.get("/releases/{release_id}")
def get_release(release_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return release_out(db, service.get_release(db, p, release_id), detail=True)


@router.get("/releases/{release_id}/tool-drift")
def tool_drift(release_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """How the candidate's tool use differs from the baseline run on the same scenarios."""
    from agentrel_api.modules.evaluations.tool_drift import compare

    rel = service.get_release(db, p, release_id)
    return compare(db, p.workspace_id, [UUID(str(r)) for r in rel.evaluation_run_ids], rel.baseline_run_id)


@router.get("/releases/{release_id}/components")
def components(release_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """Declared vs used tools of the candidate, and components changed since the baseline version."""
    from agentrel_api.modules.evaluations.models import EvaluationRun
    from agentrel_api.modules.model_proxy.tools import compared
    from agentrel_api.modules.security.components import component_changes, tool_inventory

    rel = service.get_release(db, p, release_id)
    av = db.get(AgentVersion, rel.agent_version_id)
    if av is None:
        raise NotFound("agent version not found")
    run_ids = [UUID(str(r)) for r in rel.evaluation_run_ids]
    out: dict[str, Any] = {
        "inventory": tool_inventory(db, p.workspace_id, run_ids, av),
        "tool_definitions": compared(db, av, run_ids, rel.baseline_run_id),
        "baseline": None,
    }
    base_run = db.get(EvaluationRun, rel.baseline_run_id) if rel.baseline_run_id else None
    base_av = (
        db.get(AgentVersion, base_run.agent_version_id)
        if base_run is not None and base_run.workspace_id == p.workspace_id
        else None
    )
    if base_av is not None:
        out["baseline"] = {
            "version": base_av.version,
            "changes": component_changes(av, base_av) if base_av.id != av.id else [],
        }
    return out


@router.post("/releases/{release_id}/evaluate")
def evaluate(release_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    rel = service.get_release(db, p, release_id)
    with one_agent.seeing_all(db):  # the same decision, whatever the key may see
        return decision_out(service.evaluate_release(db, p, rel))


@router.post("/releases/{release_id}/reviews")
def review(
    release_id: UUID,
    body: ReviewBody,
    db: Session = Depends(get_db),
    p: Principal = Depends(require("reviewer", person=True)),
):
    rel = service.get_release(db, p, release_id)
    return decision_out(service.review_release(db, p, rel, body.verdict, body.comment))


@router.post("/releases/{release_id}/withdraw")
def withdraw(
    release_id: UUID,
    body: WithdrawBody,
    db: Session = Depends(get_db),
    p: Principal = Depends(require("reviewer", person=True)),
):
    """Takes back every decision about this release's artifact until now (ADR-0037). Each release of it is
    BLOCK, a new PASS needs a person, and `/attestation-withdrawals` tells whoever holds a signed one.
    What is running keeps running: roll it back separately."""
    rel = service.get_release(db, p, release_id)
    withdrawals.withdraw(db, p, rel, body.reason)
    return release_out(db, rel, detail=True)


@router.get("/releases/{release_id}/evidence")
def evidence(release_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    rel = service.get_release(db, p, release_id)
    dec = service.latest_decision(db, rel)
    if dec is None:
        raise NotFound("release has not been evaluated")
    return JSONResponse(
        {
            "evidence_digest": dec.evidence_digest,
            "decision_id": str(dec.id),
            "rule_results": dec.rule_results,
            "evidence": dec.evidence,
        },
        headers={"Content-Disposition": f'attachment; filename="release-{rel.id}-evidence.json"'},
    )


@router.get("/releases/{release_id}/attestation")
def get_attestation(
    release_id: UUID,
    decision_id: UUID | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """The decision signed as an in-toto statement in a DSSE envelope (ADR-0025): the latest
    decision's, or the one named. Verify it with `agentrel attestation verify`."""
    rel = service.get_release(db, p, release_id)
    if decision_id is None:
        dec = service.latest_decision(db, rel)
        if dec is None:
            raise NotFound("release has not been evaluated")
    else:
        dec = db.get(ReleaseDecision, decision_id)
        if dec is None or dec.release_id != rel.id:
            raise NotFound("decision not found for this release")
    if not dec.attestation:
        raise NotFound(
            "this decision is not signed: the platform had no attestation key when it decided "
            "(AGENTREL_ATTESTATION_KEY), and a decision is never signed afterwards"
        )
    name = f"release-{rel.id}-{dec.decision.lower()}.intoto.json"
    return JSONResponse(
        dec.attestation,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/attestation-withdrawals")
def attestation_withdrawals(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """The artifacts whose decisions were taken back, as a list signed now (ADR-0037). Whoever checks a
    signed decision without the platform needs a recent one."""
    return withdrawals.signed_list(db, p)


@router.get("/attestation-keys")
def attestation_keys(p: Principal = Depends(reader)):
    """Public keys release attestations verify with (ADR-0025). Hand them to the operator who
    verifies out of band: checking a platform's attestation with a key the same platform serves
    proves only that the file was not changed in transit."""
    return attestation.keys()
