"""Checking and signing the audit log's hash chain (ADR-0033). The database links each entry when
it is committed (migration 0041); the format and the check are `agentrel_guardrails.audit_chain`,
which the CLI runs too."""

import logging
from collections.abc import Iterator
from typing import Any
from uuid import UUID

from agentrel_guardrails import audit_chain as fmt
from agentrel_guardrails.receipts import load_public_key
from sqlalchemy import exists, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.audit.models import AuditCheckpoint, AuditEvent, AuditLink
from agentrel_api.modules.releases import attestation

log = logging.getLogger("agentrel.audit")

# The text of an entry its hash is over. Spelled out here and not taken from the database's own
# function, which whoever changes entries could change too.
PAYLOAD = """jsonb_build_object(
    'v', 1, 'seq', c.seq, 'workspace', e.workspace_id, 'id', e.id,
    'at', to_char(e.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
    'actor', e.actor, 'action', e.action, 'resource_type', e.resource_type,
    'resource_id', e.resource_id, 'resource_version', e.resource_version,
    'correlation_id', e.correlation_id, 'data', e.data)::text"""
_ENTRIES = text(
    f"SELECT c.seq, c.hash, CASE WHEN e.id IS NULL THEN NULL ELSE {PAYLOAD} END "  # noqa: S608
    "FROM audit_chain c LEFT JOIN audit_events e ON e.id = c.event_id "
    "WHERE c.workspace_id = :ws AND c.seq > :after ORDER BY c.seq LIMIT :limit"
)
BATCH = 5_000


def entries(db: Session, workspace_id: UUID, after: int = 0, limit: int | None = None) -> Iterator[fmt.Entry]:
    left = limit
    while left is None or left > 0:
        size = BATCH if left is None else min(BATCH, left)
        rows = db.execute(_ENTRIES, {"ws": workspace_id, "after": after, "limit": size}).all()
        yield from (fmt.Entry(*r) for r in rows)
        if len(rows) < size:
            return
        after = rows[-1][0]
        left = None if left is None else left - size


def head(db: Session, workspace_id: UUID) -> AuditLink | None:
    return db.scalar(
        select(AuditLink)
        .where(AuditLink.workspace_id == workspace_id)
        .order_by(AuditLink.seq.desc())
        .limit(1)
    )


def latest_checkpoint(db: Session, workspace_id: UUID) -> AuditCheckpoint | None:
    return db.scalar(
        select(AuditCheckpoint)
        .where(AuditCheckpoint.workspace_id == workspace_id)
        .order_by(AuditCheckpoint.seq.desc(), AuditCheckpoint.created_at.desc())
        .limit(1)
    )


def checkpoints(db: Session, workspace_id: UUID) -> list[dict[str, Any]]:
    return list(
        db.scalars(
            select(AuditCheckpoint.envelope)
            .where(AuditCheckpoint.workspace_id == workspace_id)
            .order_by(AuditCheckpoint.seq)
        )
    )


def verify(db: Session, workspace_id: UUID) -> fmt.Result:
    keys = {k["key_id"]: load_public_key(k["public_key"]) for k in attestation.keys()}  # noqa: SIM118
    # Read before the entries: one made meanwhile would be about entries not read yet.
    signed = checkpoints(db, workspace_id)
    result = fmt.verify(entries(db, workspace_id), signed, keys, str(workspace_id))
    # An entry gets its place in the chain in its own transaction, so one without a place was put
    # in with the trigger off.
    loose = db.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(AuditEvent.workspace_id == workspace_id, ~exists().where(AuditLink.event_id == AuditEvent.id))
    )
    if loose:
        was = "1 entry is" if loose == 1 else f"{loose} entries are"
        result.add(0, "unchained", f"{was} not in the chain: put in behind the platform's back")
    return result


def sign_head(db: Session, workspace_id: UUID) -> AuditCheckpoint | None:
    """A checkpoint of the log as it is now: the one there is when nothing was added since. None
    without a signing key or without entries."""
    key = attestation.signer()
    last = head(db, workspace_id)
    if key is None or last is None:
        return None
    now = utcnow()
    envelope = fmt.sign_checkpoint(str(workspace_id), last.seq, last.hash, now.isoformat(), *key)
    made = db.execute(
        insert(AuditCheckpoint)
        .values(workspace_id=workspace_id, seq=last.seq, key_id=key[0], envelope=envelope, created_at=now)
        .on_conflict_do_nothing(constraint="uq_audit_checkpoint")
        .returning(AuditCheckpoint.id)
    ).first()
    if made:
        # also a copy outside the database, wherever the logs go
        log.info("audit checkpoint workspace=%s seq=%s hash=%s", workspace_id, last.seq, last.hash)
    return db.scalar(
        select(AuditCheckpoint).where(
            AuditCheckpoint.workspace_id == workspace_id,
            AuditCheckpoint.seq == last.seq,
            AuditCheckpoint.key_id == key[0],
        )
    )


def sweep() -> None:
    """Signs every workspace's log that grew since its last checkpoint. Hourly (workers/runner)."""
    if attestation.signer() is None:
        return
    with session_scope() as db:
        workspaces = db.scalars(select(AuditLink.workspace_id).where(AuditLink.seq == 1)).all()
    for ws in workspaces:
        with session_scope() as db:
            sign_head(db, ws)
