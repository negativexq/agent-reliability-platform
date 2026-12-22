from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.errors import Conflict, Forbidden, NotFound
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.policies.models import Policy, PolicyApproval, PolicyVersion
from agentrel_api.modules.policies.schema import parse_policy_yaml


def get_policy(db: Session, p: Principal, policy_id: UUID) -> Policy:
    pol = db.get(Policy, policy_id)
    if pol is None or pol.workspace_id != p.workspace_id:
        raise NotFound("policy not found")
    return pol


def get_version(db: Session, p: Principal, version_id: UUID) -> PolicyVersion:
    pv = db.get(PolicyVersion, version_id)
    if pv is None or pv.workspace_id != p.workspace_id:
        raise NotFound("policy version not found")
    return pv


def upsert(db: Session, p: Principal, source: str) -> tuple[Policy, PolicyVersion, bool]:
    definition = parse_policy_yaml(source)
    data = definition.model_dump(mode="json")
    # Digest over what the author specified: adding a defaulted field to the schema must not
    # turn every unchanged definition into a "new version" (ADR-0013).
    digest = sha256_digest(definition.model_dump(mode="json", exclude_defaults=True))
    pol = db.scalar(
        select(Policy)
        .where(Policy.workspace_id == p.workspace_id, Policy.slug == definition.id)
        .with_for_update()
    )
    if pol is None:
        pol = Policy(
            workspace_id=p.workspace_id,
            slug=definition.id,
            name=definition.name or definition.id,
            risk_level=definition.risk_level,
            latest_version=0,
        )
        db.add(pol)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise Conflict("policy created concurrently; retry") from exc
    else:
        cur = db.scalar(
            select(PolicyVersion).where(
                PolicyVersion.policy_id == pol.id, PolicyVersion.version == pol.latest_version
            )
        )
        if cur and cur.digest == digest:
            db.commit()
            return pol, cur, False
    pol.latest_version += 1
    pol.name, pol.risk_level = definition.name or definition.id, definition.risk_level
    pv = PolicyVersion(
        policy_id=pol.id,
        workspace_id=p.workspace_id,
        version=pol.latest_version,
        source_yaml=source,
        definition=data,
        digest=digest,
        created_by=p.email,
    )
    db.add(pv)
    db.flush()
    record(
        db,
        p,
        "policy_version.create",
        "policy",
        pol.id,
        resource_version=str(pv.version),
        data={"slug": pol.slug, "digest": digest},
    )
    db.commit()
    return pol, pv, True


def approvals_of(db: Session, version_ids: Sequence[UUID]) -> dict[UUID, PolicyApproval]:
    """The approval that counts for each of the versions; a version without one is not in it."""
    if not version_ids:
        return {}
    last = db.scalars(
        select(PolicyApproval)
        .where(PolicyApproval.policy_version_id.in_(version_ids))
        .ext(distinct_on(PolicyApproval.policy_version_id))
        .order_by(PolicyApproval.policy_version_id, PolicyApproval.seq.desc())
    )
    return {a.policy_version_id: a for a in last if a.verdict == "approve"}


def decide_approval(
    db: Session, p: Principal, version_id: UUID, verdict: str, comment: str
) -> tuple[PolicyVersion, PolicyApproval | None]:
    """A reviewer approves a version they did not write, or an approval is withdrawn (ADR-0035)."""
    pv = get_version(db, p, version_id)
    # one at a time per version: two people must not both read "not approved yet"
    db.execute(select(PolicyVersion.id).where(PolicyVersion.id == pv.id).with_for_update())
    current = approvals_of(db, [pv.id]).get(pv.id)
    if verdict == "approve":
        if pv.created_by == p.email:
            raise Forbidden("separation of duties: the author of a policy version cannot approve it")
        if current is not None:
            raise Conflict(f"version {pv.version} is already approved by {current.reviewer}")
    elif current is None:
        raise Conflict(f"version {pv.version} is not approved")
    row = PolicyApproval(
        policy_version_id=pv.id,
        workspace_id=p.workspace_id,
        digest=pv.digest,
        verdict=verdict,
        reviewer=p.email,
        comment=comment,
    )
    db.add(row)
    record(
        db,
        p,
        f"policy_version.{verdict}",
        "policy",
        pv.policy_id,
        resource_version=str(pv.version),
        data={"digest": pv.digest, "comment": comment},
    )
    db.commit()
    return pv, row if verdict == "approve" else None


def versions(db: Session, pol: Policy) -> list[PolicyVersion]:
    return list(
        db.scalars(
            select(PolicyVersion)
            .where(PolicyVersion.policy_id == pol.id)
            .order_by(PolicyVersion.version.desc())
        ).all()
    )


def approval_out(a: PolicyApproval | None) -> dict[str, Any] | None:
    if a is None:
        return None
    return {"reviewer": a.reviewer, "at": a.created_at, "comment": a.comment}


def version_out(pv: PolicyVersion, approval: PolicyApproval | None) -> dict[str, Any]:
    return {
        "id": pv.id,
        "version": pv.version,
        "digest": pv.digest,
        "definition": pv.definition,
        "source_yaml": pv.source_yaml,
        "created_by": pv.created_by,
        "created_at": pv.created_at,
        "approval": approval_out(approval),
    }


def policies_out(db: Session, pols: Sequence[Policy]) -> list[dict[str, Any]]:
    """Policies with their latest version, in the same queries for any number."""
    latest = (
        {
            pv.policy_id: pv
            for pv in db.scalars(
                select(PolicyVersion)
                .where(PolicyVersion.policy_id.in_([p.id for p in pols]))
                .ext(distinct_on(PolicyVersion.policy_id))
                .order_by(PolicyVersion.policy_id, PolicyVersion.version.desc())
            )
        }
        if pols
        else {}
    )
    approvals = approvals_of(db, [pv.id for pv in latest.values()])
    return [_policy_dict(pol, latest.get(pol.id), approvals) for pol in pols]


def _policy_dict(
    pol: Policy, latest: PolicyVersion | None, approvals: dict[UUID, PolicyApproval]
) -> dict[str, Any]:
    return {
        "id": pol.id,
        "slug": pol.slug,
        "name": pol.name,
        "risk_level": pol.risk_level,
        "latest_version": pol.latest_version,
        "latest": version_out(latest, approvals.get(latest.id)) if latest else None,
        "created_at": pol.created_at,
    }


def policy_out(db: Session, pol: Policy, with_versions: bool = False) -> dict[str, Any]:
    vs = versions(db, pol)
    approvals = approvals_of(db, [v.id for v in vs])
    out = _policy_dict(pol, vs[0] if vs else None, approvals)
    if with_versions:
        out["versions"] = [version_out(v, approvals.get(v.id)) for v in vs]
    return out
