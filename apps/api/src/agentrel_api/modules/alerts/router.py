from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, require
from agentrel_api.core.db import get_db
from agentrel_api.core.pagination import page
from agentrel_api.modules.alerts import service
from agentrel_api.modules.alerts.models import AlertChannel, AlertDelivery, AlertRule
from agentrel_api.modules.alerts.service import ChannelIn, ChannelPatch, RuleIn, RulePatch

router = APIRouter(tags=["alerts"])
admin = require("admin")


@router.get("/alert-channels")
def list_channels(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    rows = db.scalars(
        select(AlertChannel)
        .where(AlertChannel.workspace_id == p.workspace_id)
        .order_by(AlertChannel.created_at)
    )
    return {"items": [service.channel_out(c) for c in rows]}


@router.post("/alert-channels", status_code=201)
def create_channel(body: ChannelIn, db: Session = Depends(get_db), p: Principal = Depends(admin)):
    return service.channel_out(service.create_channel(db, p, body))


@router.patch("/alert-channels/{channel_id}")
def update_channel(
    channel_id: UUID, body: ChannelPatch, db: Session = Depends(get_db), p: Principal = Depends(admin)
):
    return service.channel_out(service.update_channel(db, p, service.get_channel(db, p, channel_id), body))


@router.delete("/alert-channels/{channel_id}", status_code=204)
def delete_channel(channel_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(admin)):
    service.delete_channel(db, p, service.get_channel(db, p, channel_id))


@router.post("/alert-channels/{channel_id}/test")
def test_channel(channel_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(admin)):
    """Sends a test message now (not queued) and records it in the delivery history."""
    return service.test_channel(db, p, service.get_channel(db, p, channel_id))


@router.get("/alert-rules")
def list_rules(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    channels = service.channels_by_id(db, p.workspace_id)
    rows = db.scalars(
        select(AlertRule).where(AlertRule.workspace_id == p.workspace_id).order_by(AlertRule.created_at)
    )
    return {
        "items": [service.rule_out(r, channels) for r in rows],
        "events": [{"id": k, "description": v} for k, v in service.EVENTS.items()],
        "severities": list(service.SEVERITIES),
    }


@router.post("/alert-rules", status_code=201)
def create_rule(body: RuleIn, db: Session = Depends(get_db), p: Principal = Depends(admin)):
    r = service.create_rule(db, p, body)
    return service.rule_out(r, service.channels_by_id(db, p.workspace_id))


@router.patch("/alert-rules/{rule_id}")
def update_rule(rule_id: UUID, body: RulePatch, db: Session = Depends(get_db), p: Principal = Depends(admin)):
    r = service.update_rule(db, p, service.get_rule(db, p, rule_id), body)
    return service.rule_out(r, service.channels_by_id(db, p.workspace_id))


@router.delete("/alert-rules/{rule_id}", status_code=204)
def delete_rule(rule_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(admin)):
    service.delete_rule(db, p, service.get_rule(db, p, rule_id))


@router.get("/alert-deliveries")
def list_deliveries(
    channel_id: UUID | None = None,
    status: str | None = None,
    resource_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Newest first, paged with `cursor`."""
    q = select(AlertDelivery).where(AlertDelivery.workspace_id == p.workspace_id)
    if channel_id:
        q = q.where(AlertDelivery.channel_id == channel_id)
    if status:
        q = q.where(AlertDelivery.status == status)
    if resource_id:
        q = q.where(AlertDelivery.resource_id == resource_id)
    rows, next_cursor = page(db, q, AlertDelivery.created_at, AlertDelivery.id, cursor, limit)
    channels = service.channels_by_id(db, p.workspace_id)
    return {"items": [service.delivery_out(d, channels) for d in rows], "next_cursor": next_cursor}


@router.post("/alert-deliveries/{delivery_id}/retry")
def retry_delivery(delivery_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(admin)):
    d = service.retry_delivery(db, p, delivery_id)
    return service.delivery_out(d, service.channels_by_id(db, p.workspace_id))
