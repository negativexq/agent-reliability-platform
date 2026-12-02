from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader
from agentrel_api.core.db import get_db
from agentrel_api.core.pagination import page
from agentrel_api.modules.audit.models import AuditEvent

router = APIRouter(tags=["audit"])


@router.get("/audit-events")
def list_events(
    resource_type: str | None = None,
    resource_id: str | None = None,
    action: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
    offset: int = Query(default=0, ge=0),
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
    return {
        "items": [
            {
                "id": e.id,
                "actor": e.actor,
                "action": e.action,
                "resource_type": e.resource_type,
                "resource_id": e.resource_id,
                "resource_version": e.resource_version,
                "correlation_id": e.correlation_id,
                "data": e.data,
                "created_at": e.created_at,
            }
            for e in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_cursor": next_cursor,
    }
