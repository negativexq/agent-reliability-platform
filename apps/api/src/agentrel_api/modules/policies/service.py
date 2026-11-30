from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.errors import Conflict, NotFound
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.policies.models import Policy, PolicyVersion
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


def versions(db: Session, pol: Policy) -> list[PolicyVersion]:
    return list(
        db.scalars(
            select(PolicyVersion)
            .where(PolicyVersion.policy_id == pol.id)
            .order_by(PolicyVersion.version.desc())
        ).all()
    )


def version_out(pv: PolicyVersion) -> dict[str, Any]:
    return {
        "id": pv.id,
        "version": pv.version,
        "digest": pv.digest,
        "definition": pv.definition,
        "source_yaml": pv.source_yaml,
        "created_by": pv.created_by,
        "created_at": pv.created_at,
    }


def policies_out(db: Session, pols: Sequence[Policy]) -> list[dict[str, Any]]:
    """Policies with their latest version, in one query for the whole list."""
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
    return [_policy_dict(pol, latest.get(pol.id)) for pol in pols]


def _policy_dict(pol: Policy, latest: PolicyVersion | None) -> dict[str, Any]:
    return {
        "id": pol.id,
        "slug": pol.slug,
        "name": pol.name,
        "risk_level": pol.risk_level,
        "latest_version": pol.latest_version,
        "latest": version_out(latest) if latest else None,
        "created_at": pol.created_at,
    }


def policy_out(db: Session, pol: Policy, with_versions: bool = False) -> dict[str, Any]:
    vs = versions(db, pol)
    out: dict[str, Any] = {
        "id": pol.id,
        "slug": pol.slug,
        "name": pol.name,
        "risk_level": pol.risk_level,
        "latest_version": pol.latest_version,
        "latest": version_out(vs[0]) if vs else None,
        "created_at": pol.created_at,
    }
    if with_versions:
        out["versions"] = [version_out(v) for v in vs]
    return out
