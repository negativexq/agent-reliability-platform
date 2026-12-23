"""How long production traces are kept, and deleting them on request.

Only production traces (`source = 'ingest'`) are deleted: they are what carries real end-user
data. A trace goes with its spans, and the summaries of the conversations it belonged to are
rebuilt (or removed when nothing is left). Evaluation traces belong to test runs, whose
evidence is immutable and built on synthetic data; online check results and findings are
evidence too and stay, holding masked previews only, so a finding can point at a trace that
is no longer there.

- Retention: a workspace's `trace_retention_days` (NULL: kept until deleted). The worker
  queues a sweep once an hour (`workers.runner.schedule_periodic`); it deletes traces stored
  longer ago than that, in batches.
  What a model proxy recorded goes after the same time, except for evaluation runs.
- Deletion: one trace, or every trace of an end user (`user.id`) or a conversation
  (`session.id`). An end user's conversations go entirely, including turns that did not
  repeat the user id.

Every deletion is audited with counts only: the audit log must not become a new copy of the
user id an erasure request named.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, delete, func, or_, select, true
from sqlalchemy.orm import Session

from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.model_proxy.models import ModelRequest
from agentrel_api.modules.tracing import end_users, sessions
from agentrel_api.modules.tracing.models import Span, Trace
from agentrel_api.workers.queue import ClaimedJob

PRODUCTION = "ingest"
BATCH = 500


def delete_traces(db: Session, workspace_id: UUID, trace_ids: list[str]) -> dict[str, int]:
    """Deletes production traces with their spans and rebuilds their sessions' summaries."""
    if not trace_ids:
        return {"traces": 0, "spans": 0, "sessions_updated": 0}
    rows = db.execute(
        select(Trace.trace_id, Trace.session_id)
        .where(Trace.workspace_id == workspace_id, Trace.source == PRODUCTION, Trace.trace_id.in_(trace_ids))
        .with_for_update()
    ).all()
    ids = [r.trace_id for r in rows]
    if not ids:
        return {"traces": 0, "spans": 0, "sessions_updated": 0}
    res = db.execute(delete(Span).where(Span.workspace_id == workspace_id, Span.trace_id.in_(ids)))
    spans = res.rowcount  # type: ignore[attr-defined]
    db.execute(delete(Trace).where(Trace.workspace_id == workspace_id, Trace.trace_id.in_(ids)))
    touched = sorted({r.session_id for r in rows if r.session_id})
    for session_id in touched:
        sessions.refresh(db, workspace_id, session_id)
    return {"traces": len(ids), "spans": spans or 0, "sessions_updated": len(touched)}


def traces_of(db: Session, workspace_id: UUID, *, user_id: str | None, session_id: str | None) -> list[str]:
    """Production traces of an end user (with their whole conversations) or of one conversation."""
    q = select(Trace.trace_id).where(Trace.workspace_id == workspace_id, Trace.source == PRODUCTION)
    if user_id is not None:
        theirs: ColumnElement[bool] = Trace.user_id == user_id
        if (key := end_users.key_of(user_id)) is not None:
            theirs = or_(theirs, Trace.user_key == key)
        conversations = (
            select(Trace.session_id)
            .where(
                Trace.workspace_id == workspace_id,
                theirs,
                Trace.session_id.is_not(None),
                # a masked conversation id is shared with other people's conversations
                Trace.session_id.regexp_match(end_users.MASKED).is_(False),
            )
            .scalar_subquery()
        )
        q = q.where(or_(theirs, Trace.session_id.in_(conversations)))
    else:
        q = q.where(Trace.session_id == session_id)
    return list(db.scalars(q))


def not_told_apart(db: Session, workspace_id: UUID, masked: str) -> int:
    """Production traces that hold this masked id and no key that says whose it was (without a key
    of its own the platform can read none of them)."""
    unknown = Trace.user_key.is_(None) if get_settings().identity_key else true()
    return (
        db.scalar(
            select(func.count()).where(
                Trace.workspace_id == workspace_id,
                Trace.source == PRODUCTION,
                Trace.user_id == masked[: end_users.MAX_ID],
                unknown,
            )
        )
        or 0
    )


def expire(db: Session, workspace_id: UUID, days: int, now: datetime | None = None) -> dict[str, int]:
    """Deletes one batch of production traces stored more than `days` ago."""
    cutoff = (now or utcnow()) - timedelta(days=days)
    ids = list(
        db.scalars(
            select(Trace.trace_id)
            .where(Trace.workspace_id == workspace_id, Trace.source == PRODUCTION, Trace.created_at < cutoff)
            .order_by(Trace.created_at)
            .limit(BATCH)
        )
    )
    return delete_traces(db, workspace_id, ids)


def expire_model_requests(db: Session, workspace_id: UUID, days: int, now: datetime | None = None) -> int:
    """Deletes one batch of what the model proxy recorded more than `days` ago. What an evaluation run
    was judged by stays."""
    evaluated = select(Trace.id).where(
        Trace.workspace_id == workspace_id,
        Trace.trace_id == ModelRequest.trace_id,
        Trace.source != PRODUCTION,
    )
    old = (
        select(ModelRequest.id)
        .where(
            ModelRequest.workspace_id == workspace_id,
            ModelRequest.received_at < (now or utcnow()) - timedelta(days=days),
            ~evaluated.exists(),
        )
        .limit(5000)
    )
    res = db.execute(
        delete(ModelRequest).where(ModelRequest.id.in_(old)).execution_options(synchronize_session=False)
    )
    return res.rowcount or 0  # type: ignore[attr-defined]


def handle_sweep(job: ClaimedJob) -> None:
    """Expires production traces in every workspace that sets a retention period."""
    from agentrel_api.modules.identity.models import Workspace

    with session_scope() as db:
        due = db.execute(
            select(Workspace.id, Workspace.trace_retention_days).where(
                Workspace.trace_retention_days.is_not(None)
            )
        ).all()
    for ws_id, days in [(w, d) for w, d in due if d is not None]:
        total: dict[str, Any] = {"traces": 0, "spans": 0}
        while True:
            with session_scope() as db:  # one transaction per batch: locks stay short
                n = expire(db, ws_id, days)
                if n["traces"]:
                    total["traces"] += n["traces"]
                    total["spans"] += n["spans"]
            if n["traces"] < BATCH:
                break
        while True:
            with session_scope() as db:
                n_requests = expire_model_requests(db, ws_id, days)
            if not n_requests:
                break
            total["model_requests"] = total.get("model_requests", 0) + n_requests
        if total["traces"] or total.get("model_requests"):
            with session_scope() as db:
                record(
                    db,
                    None,
                    "traces.expire",
                    "workspace",
                    ws_id,
                    workspace_id=ws_id,
                    data={"trace_retention_days": days, **total},
                )
