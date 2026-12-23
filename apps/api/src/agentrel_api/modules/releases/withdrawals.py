"""Taking back what was decided about an artifact (ADR-0037).

A withdrawal is for the artifact, not for one release of it: otherwise a second release of the same image
would pass again at once. It takes back every decision made about the artifact until then. Inside the platform
each release gets a new decision, BLOCK, which is the one everything reads. Outside, where a signed PASS is
still in somebody's hands, a signed list says which artifacts were withdrawn.
"""

import logging
from collections.abc import Iterable
from typing import Any
from uuid import UUID, uuid4

from agentrel_guardrails import attestation as fmt
from agentrel_guardrails.vault import SignerUnavailable
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import utcnow
from agentrel_api.core.errors import Conflict, NotFound
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.identity.models import Workspace
from agentrel_api.modules.policies.engine import RuleResult
from agentrel_api.modules.releases.attestation import sign_decision, signer
from agentrel_api.modules.releases.models import ArtifactWithdrawal, Release, ReleaseDecision

log = logging.getLogger("agentrel_api")


def lock_artifact(db: Session, workspace_id: UUID, digest: str) -> None:
    """Decisions about an artifact and its withdrawal, one at a time: a decision is made either before a
    withdrawal, which then takes it back, or after it, and knows about it."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"artifact:{workspace_id}:{digest}"})


def last_withdrawals(
    db: Session, workspace_id: UUID, digests: Iterable[str] | None = None
) -> dict[str, ArtifactWithdrawal]:
    """The newest withdrawal of each artifact (of all of the workspace's without `digests`)."""
    q = select(ArtifactWithdrawal).where(ArtifactWithdrawal.workspace_id == workspace_id)
    if digests is not None:
        q = q.where(ArtifactWithdrawal.artifact_digest.in_(list(digests)))
    rows = db.scalars(
        q.ext(distinct_on(ArtifactWithdrawal.artifact_digest)).order_by(
            ArtifactWithdrawal.artifact_digest, ArtifactWithdrawal.seq.desc()
        )
    )
    return {w.artifact_digest: w for w in rows}


def reference(w: ArtifactWithdrawal | None) -> dict[str, str] | None:
    """What a decision and its signed statement say about a withdrawal they were made after."""
    return None if w is None else {"id": str(w.id), "at": w.created_at.isoformat()}


def withdrawal_out(w: ArtifactWithdrawal, latest: ReleaseDecision | None) -> dict[str, Any]:
    known = ((latest.evidence or {}).get("withdrawal") or {}).get("id") if latest else None
    return {
        "id": w.id,
        "by": w.actor,
        "at": w.created_at,
        "reason": w.reason,
        # a reviewer let it through again, knowing about this withdrawal
        "signed_off": bool(latest and latest.decision == "PASS" and known == str(w.id)),
    }


def withdraw(db: Session, p: Principal, rel: Release, reason: str) -> ArtifactWithdrawal:
    digest = rel.artifact_digest
    lock_artifact(db, p.workspace_id, digest)
    releases = db.scalars(
        select(Release).where(Release.workspace_id == p.workspace_id, Release.artifact_digest == digest)
    ).all()
    latest = {
        d.release_id: d
        for d in db.scalars(
            select(ReleaseDecision)
            .where(ReleaseDecision.release_id.in_([r.id for r in releases]))
            .ext(distinct_on(ReleaseDecision.release_id))
            .order_by(ReleaseDecision.release_id, ReleaseDecision.created_at.desc())
        )
    }
    if not latest:
        raise Conflict("nothing was decided about this artifact yet: there is nothing to withdraw")
    before = last_withdrawals(db, p.workspace_id, [digest]).get(digest)
    if before is not None and not _let_through(db, list(latest), before):
        raise Conflict(f"this artifact was already withdrawn by {before.actor}")
    w = ArtifactWithdrawal(
        id=uuid4(),
        workspace_id=p.workspace_id,
        artifact_digest=digest,
        actor=p.email,
        reason=reason,
        created_at=utcnow(),
    )
    db.add(w)
    db.flush()
    ws = db.get(Workspace, p.workspace_id)
    for d in latest.values():
        _block(db, p, d, w, ws.slug if ws else str(p.workspace_id))
    record(
        db,
        p,
        "release.withdraw",
        "release",
        rel.id,
        data={"artifact_digest": digest, "reason": reason, "releases": sorted(str(i) for i in latest)},
    )
    db.commit()
    return w


def _let_through(db: Session, releases: list[UUID], w: ArtifactWithdrawal) -> bool:
    """Whether any decision passed the artifact again after this withdrawal."""
    return bool(
        db.scalar(
            select(ReleaseDecision.id)
            .where(
                ReleaseDecision.release_id.in_(releases),
                ReleaseDecision.decision == "PASS",
                ReleaseDecision.evidence["withdrawal"]["id"].astext == str(w.id),
            )
            .limit(1)
        )
    )


def _block(db: Session, p: Principal, d: ReleaseDecision, w: ArtifactWithdrawal, workspace: str) -> None:
    """The release's next decision: what was decided stays in the history, and is no longer the latest."""
    # the reason a person typed stays inside: the decision's own reason is signed and leaves the platform
    why = f"the artifact was withdrawn on {w.created_at:%Y-%m-%d}: every decision about it until then is void"
    evidence = {
        **d.evidence,
        "withdrawal": reference(w),
        "decision": "BLOCK",
        "reason": why,
        "decided_by": p.email,
        "decided_at": w.created_at.isoformat(),
        "decision_authority": "withdrawn by a person",
    }
    rules = [
        RuleResult(
            "not_withdrawn", "review", "FAIL", "critical", "not withdrawn", "withdrawn", why
        ).as_dict(),
        *(r for r in d.rule_results if r.get("rule") != "not_withdrawn"),
    ]
    decision_id, digest = uuid4(), sha256_digest(evidence)
    try:
        envelope = sign_decision(
            decision_id=str(decision_id),
            workspace=workspace,
            evidence=evidence,
            evidence_digest=digest,
            rule_results=rules,
        )
    except SignerUnavailable as exc:
        # taking an artifact back does not wait for a signature: this decision allows nothing, and the
        # signed list of withdrawals names the artifact once there is a key again
        log.error("a withdrawal is recorded without a signature: %s", exc)
        envelope = None
    db.add(
        ReleaseDecision(
            id=decision_id,
            release_id=d.release_id,
            workspace_id=d.workspace_id,
            decision="BLOCK",
            reason=why,
            rule_results=rules,
            evidence=evidence,
            evidence_digest=digest,
            created_by=p.email,
            attestation=envelope,
        )
    )


def signed_list(db: Session, p: Principal) -> dict[str, Any]:
    """Every withdrawn artifact of the workspace, signed now. A verifier compares it with a signed decision
    it holds: the decision counts only when it names the artifact's last withdrawal itself."""
    key = signer()
    if key is None:
        raise NotFound("the platform has no attestation key (AGENTREL_ATTESTATION_KEY)")
    ws = db.get(Workspace, p.workspace_id)
    found = last_withdrawals(db, p.workspace_id)
    return fmt.sign_withdrawals(
        {
            "version": 1,
            "issuer": get_settings().attestation_verifier_id,
            "workspace": ws.slug if ws else str(p.workspace_id),
            "issuedAt": utcnow().isoformat(),
            "withdrawn": [
                {"artifact": digest, "id": str(w.id), "at": w.created_at.isoformat()}
                for digest, w in sorted(found.items())
            ],
        },
        *key,
    )
