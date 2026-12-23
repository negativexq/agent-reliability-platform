"""Keys that end soon (ADR-0043). A key that ends takes a pipeline or a gateway with it, on a day nobody
remembers, so whoever can replace it hears of it before: in the console, in the answers to the key itself,
and in the channels a rule sends `key.ending` to."""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import gateway_of, model_proxy_agent_of, notice_from, telemetry_agent_of
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.agents.models import Agent
from agentrel_api.modules.alerts import service as alerts
from agentrel_api.modules.gateways.models import Gateway, GatewayKey
from agentrel_api.modules.identity.models import ApiKey, User
from agentrel_api.workers.queue import ClaimedJob

JOB_KIND = "keys.sweep"
LAST_DAY = timedelta(days=1)


def _emit(
    db: Session, k: ApiKey | GatewayKey, since: datetime, until: datetime, now: datetime, **said: Any
) -> None:
    if not notice_from(since, until) <= now < until:
        return
    agent_id, page = said.pop("agent_id"), said.pop("page")
    alerts.emit(
        db,
        k.workspace_id,
        "key.ending",
        resource_type=k.__tablename__.removesuffix("s"),
        resource_id=k.id,
        severity="high",
        agent_id=agent_id,
        occurrence="last-day" if until - now <= LAST_DAY else "",  # twice: early, and on the last day
        payload={
            "key": {"id": str(k.id), "ends_at": until.isoformat(), **said},
            "url": f"{get_settings().console_url.rstrip('/')}{page}",
        },
    )


def sweep(now: datetime | None = None) -> None:
    now = now or utcnow()
    with session_scope() as db:
        rows = db.execute(
            select(ApiKey, User.email)
            .join(User, User.id == ApiKey.user_id)
            .where(ApiKey.revoked_at.is_(None), ApiKey.expires_at > now)
        ).all()
        for k, email in rows:
            assert k.expires_at is not None
            agent_id = telemetry_agent_of(k.scopes) or model_proxy_agent_of(k.scopes)
            if (gid := gateway_of(k.scopes)) and (g := db.get(Gateway, gid)):
                agent_id = g.agent_id
            if agent_id and db.get(Agent, agent_id) is None:
                agent_id = None
            _emit(
                db,
                k,
                k.created_at,
                k.expires_at,
                now,
                agent_id=agent_id,
                page="/settings?tab=keys",
                what="API key",
                name=k.name,
                prefix=k.prefix,
                of=email,
            )
        signing = db.execute(
            select(GatewayKey, Gateway)
            .join(Gateway, Gateway.id == GatewayKey.gateway_ref)
            .where(GatewayKey.revoked_at.is_(None), GatewayKey.valid_until > now)
        ).all()
        for s, g in signing:
            assert s.valid_until is not None
            _emit(
                db,
                s,
                s.valid_from,
                s.valid_until,
                now,
                agent_id=g.agent_id,
                page=f"/gateways/{g.id}",
                what="gateway signing key",
                name=s.key_id,
                of=f"gateway {g.name}",
            )


def handle_sweep(job: ClaimedJob) -> None:
    sweep()
