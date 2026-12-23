from typing import Any

from agentrel_guardrails import audit_chain as fmt
from fastapi import APIRouter, Depends, Query
from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.core.pagination import page
from agentrel_api.modules.audit import chain
from agentrel_api.modules.audit.models import AuditEvent, AuditLink
from agentrel_api.modules.identity.models import ApiKey
from agentrel_api.modules.releases import attestation

router = APIRouter(tags=["audit"])


@router.get("/audit-events")
def list_events(
    resource_type: str | None = None,
    resource_id: str | None = None,
    action: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
    offset: int = Query(default=0, ge=0, le=10**9),
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    q = select(AuditEvent).where(AuditEvent.workspace_id == p.workspace_id)
    if resource_type:
        q = q.where(AuditEvent.resource_type == resource_type)
    if resource_id:
        q = q.where(AuditEvent.resource_id == resource_id)
    if action:
        q = q.where(AuditEvent.action.startswith(action))
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    limit = max(1, min(limit, 500))
    if offset and not cursor:  # older clients
        rows = db.scalars(
            q.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit).offset(offset)
        ).all()
        next_cursor = None
    else:
        rows, next_cursor = page(db, q, AuditEvent.created_at, AuditEvent.id, cursor, limit)
    links = {
        c.event_id: c
        for c in db.scalars(select(AuditLink).where(AuditLink.event_id.in_([e.id for e in rows])))
    }
    used = {k for e in rows if (k := (e.data or {}).get("api_key_id"))}
    names = (
        {
            str(i): n
            for i, n in db.execute(
                select(ApiKey.id, ApiKey.name).where(
                    ApiKey.workspace_id == p.workspace_id, cast(ApiKey.id, String).in_(used)
                )
            )
        }
        if used
        else {}
    )
    return {
        "items": [
            {
                "id": e.id,
                "actor": e.actor,
                "api_key": names.get(str((e.data or {}).get("api_key_id"))),
                "action": e.action,
                "resource_type": e.resource_type,
                "resource_id": e.resource_id,
                "resource_version": e.resource_version,
                "correlation_id": e.correlation_id,
                "data": e.data,
                "created_at": e.created_at,
                "seq": links[e.id].seq if e.id in links else None,
                "hash": links[e.id].hash if e.id in links else None,
            }
            for e in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_cursor": next_cursor,
    }


@router.get("/audit-chain")
def chain_state(db: Session = Depends(get_db), p: Principal = Depends(reader)) -> dict[str, Any]:
    """How far the log's hash chain goes and up to where it is signed. This checks nothing: see
    `/audit-chain/verify`."""
    last = chain.head(db, p.workspace_id)
    signed = chain.latest_checkpoint(db, p.workspace_id)
    return {
        "workspace_id": p.workspace_id,
        "entries": last.seq if last else 0,
        "head": last.hash if last else fmt.GENESIS,
        "signing": attestation.signer() is not None,
        "checkpoint": {"seq": signed.seq, "key_id": signed.key_id, "created_at": signed.created_at}
        if signed
        else None,
    }


@router.get("/audit-chain/verify")
def verify_chain(db: Session = Depends(get_db), p: Principal = Depends(reader)) -> dict[str, Any]:
    """Computes the whole chain again and compares it with every signed checkpoint."""
    r = chain.verify(db, p.workspace_id)
    return {
        "status": r.status,
        "entries": r.entries,
        "head": r.head,
        "signed_seq": r.signed_seq,
        "signed_at": r.signed_at,
        "problems": r.problems,
        "problem_count": r.problem_count,
        "unknown_keys": r.unknown_keys,
    }


@router.get("/audit-chain/entries")
def chain_entries(
    after: int = Query(default=0, ge=0),
    limit: int = Query(default=1000, ge=1, le=5000),
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
) -> list[dict[str, Any]]:
    """The exact text each hash is over, so the chain can be checked without trusting the platform."""
    return [
        {"seq": e.seq, "hash": e.hash, "payload": e.payload}
        for e in chain.entries(db, p.workspace_id, after, limit)
    ]


@router.get("/audit-chain/checkpoints")
def chain_checkpoints(db: Session = Depends(get_db), p: Principal = Depends(reader)) -> list[dict[str, Any]]:
    return chain.checkpoints(db, p.workspace_id)


@router.post("/audit-chain/checkpoints")
def sign_chain(db: Session = Depends(get_db), p: Principal = Depends(writer)) -> dict[str, Any]:
    """Signs the log as it is now. Keep the reply outside the platform: with it, also a log that was
    computed anew or cut off is noticed. It is not an audit event itself, or the log would grow with
    every signature about it."""
    made = chain.sign_head(db, p.workspace_id)
    if made is None:
        raise ValidationFailed(
            "nothing to sign with: set AGENTREL_ATTESTATION_KEY"
            if attestation.signer() is None
            else "the audit log is empty"
        )
    db.commit()
    return made.envelope
