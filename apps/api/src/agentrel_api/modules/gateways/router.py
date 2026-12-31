"""Tool gateways and their signed receipts (ADR-0021).

An admin registers a gateway with its public keys and gets a gateway key, which can do one
thing: send that gateway's receipts and checkpoints to `POST /tool-receipts`. Each envelope is
checked on its own (signature, key validity, gateway, agent, clock) and stored as received;
the answer says which were accepted. Receipts may arrive late and out of order: the chain's
verified head moves forward as the missing ones come in, and what is still missing is listed
as gaps. A second receipt for a sequence number, a broken link, or a checkpoint that disagrees
with a stored receipt is recorded as a chain event, because a correct gateway never sends one.
"""

import contextlib
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from agentrel_guardrails import receipts as rc
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import (
    GATEWAY_SCOPE,
    Principal,
    ends_soon,
    generate_key,
    hash_key,
    reader,
    receipt_sender,
    require,
)
from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.gateways import health
from agentrel_api.modules.gateways.models import (
    ChainEvent,
    Gateway,
    GatewayCheckpoint,
    GatewayKey,
    ToolReceipt,
    UpstreamKey,
)
from agentrel_api.modules.gateways.reconcile import no_longer, reconciliations
from agentrel_api.modules.identity.models import ApiKey
from agentrel_api.modules.monitoring import service as monitoring

router = APIRouter(tags=["tool gateways"])
admin = require("admin", person=True)  # whose receipts count as evidence

MAX_SKEW = timedelta(minutes=5)  # how far ahead of the platform a gateway's clock may run
REVOCATION_GRACE = timedelta(hours=1)  # receipts signed before a revocation, still in a spool
MAX_BATCH = 500


class KeyIn(BaseModel):
    key_id: str = Field(pattern=r"^[A-Za-z0-9._:/-]{1,128}$")
    public_key: str = Field(description="base64 of the raw 32-byte Ed25519 public key")
    custody: Literal["file", "kms", "tee"] = Field(
        description="where the private key is kept, as the operator declares it"
    )
    valid_from: datetime | None = None
    valid_until: datetime | None = None


class GatewayIn(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$", description="the gateway_id in its receipts")
    agent: str = Field(description="slug or id of the agent whose tool calls go through it")
    description: str = Field(default="", max_length=500)
    copy_of: str | None = Field(
        default=None, max_length=64, description="name of the gateway this one is another process of"
    )
    keys: list[KeyIn] = Field(min_length=1, max_length=10)


class UpstreamKeyIn(BaseModel):
    key_id: str = Field(pattern=r"^[A-Za-z0-9._:/-]{1,128}$")
    public_key: str = Field(description="base64 of the raw 32-byte Ed25519 public key")
    tools: list[str] = Field(
        default_factory=list, max_length=200, description="the routes it serves; empty means any"
    )


class RevokeIn(BaseModel):
    at: datetime | None = Field(default=None, description="default: now")


class ReceiptsIn(BaseModel):
    envelopes: list[Any] = Field(max_length=MAX_BATCH)


# ------------------------------------------------------------------ helpers


def _gateway(db: Session, p: Principal, gateway_id: UUID, *, lock: bool = False) -> Gateway:
    g = db.get(Gateway, gateway_id, with_for_update=lock)
    if g is None or g.workspace_id != p.workspace_id:
        raise NotFound("gateway not found")
    return g


def _agent(db: Session, p: Principal, ref: str) -> Agent:
    cond = Agent.slug == ref
    with contextlib.suppress(ValueError):
        cond = cond | (Agent.id == UUID(ref))
    agent = db.scalar(select(Agent).where(Agent.workspace_id == p.workspace_id, cond))
    if agent is None:
        raise NotFound(f"agent '{ref}' not found")
    return agent


def _add_key(db: Session, p: Principal, g: Gateway, k: KeyIn) -> GatewayKey:
    try:
        rc.load_public_key(k.public_key)
    except rc.ReceiptError as exc:
        raise ValidationFailed(f"key '{k.key_id}': {exc}") from exc
    if k.valid_until and k.valid_from and k.valid_until <= k.valid_from:
        raise ValidationFailed(f"key '{k.key_id}': valid_until must be after valid_from")
    taken = db.scalar(
        select(GatewayKey.id).where(GatewayKey.workspace_id == p.workspace_id, GatewayKey.key_id == k.key_id)
    )
    if taken:
        raise Conflict(f"key id '{k.key_id}' is already registered in this workspace")
    row = GatewayKey(
        workspace_id=p.workspace_id,
        gateway_ref=g.id,
        key_id=k.key_id,
        public_key=k.public_key,
        custody=k.custody,
        valid_from=k.valid_from or utcnow(),
        valid_until=k.valid_until,
    )
    db.add(row)
    return row


def _key_out(k: GatewayKey) -> dict[str, Any]:
    return {
        "id": k.id,
        "key_id": k.key_id,
        "algorithm": k.algorithm,
        "public_key": k.public_key,
        "custody": k.custody,
        "valid_from": k.valid_from,
        "valid_until": k.valid_until,
        "ends_soon": k.revoked_at is None and ends_soon(k.valid_from, k.valid_until, utcnow()),
        "revoked_at": k.revoked_at,
        "revoked_by": k.revoked_by,
        "created_at": k.created_at,
    }


def _chain(db: Session, g: Gateway) -> dict[str, Any]:
    events = db.scalars(
        select(ChainEvent)
        .where(ChainEvent.gateway_ref == g.id)
        .order_by(ChainEvent.created_at, ChainEvent.id)
    ).all()
    return {
        "verified_seq": g.verified_seq,
        "verified_digest": g.verified_digest,
        "max_seq": g.max_seq,
        "checkpoint_seq": g.checkpoint_seq,
        "checkpoint_at": g.checkpoint_at,
        "checkpoint_received_at": g.checkpoint_received_at,
        "last_received_at": g.last_received_at,
        "tools_changed": g.tools_changed,
        "stopped": g.stopped,
        "totals": g.totals,
        "work_not_shown": g.work_not_shown,
        "no_rule": g.no_rule,
        "nobody_asks": g.nobody_asks,
        "sessions_in": g.sessions_in,
        "boundary": g.boundary,
        "gaps": health.gaps(db, g),
        "events": [
            {"kind": e.kind, "seq": e.seq, "detail": e.detail, "created_at": e.created_at} for e in events
        ],
    }


def _gateway_out(db: Session, g: Gateway, agent_slug: str | None = None) -> dict[str, Any]:
    keys = db.scalars(
        select(GatewayKey).where(GatewayKey.gateway_ref == g.id).order_by(GatewayKey.created_at)
    )
    return {
        "id": g.id,
        "name": g.name,
        "agent": {
            "id": g.agent_id,
            "slug": agent_slug or db.scalar(select(Agent.slug).where(Agent.id == g.agent_id)),
        },
        "description": g.description,
        "copy_of": db.scalar(select(Gateway.name).where(Gateway.id == g.copy_of)) if g.copy_of else None,
        "created_by": g.created_by,
        "created_at": g.created_at,
        "keys": [_key_out(k) for k in keys],
        "upstream_keys": [
            _upstream_key_out(k)
            for k in db.scalars(
                select(UpstreamKey).where(UpstreamKey.gateway_ref == g.id).order_by(UpstreamKey.created_at)
            )
        ],
        "chain": _chain(db, g),
        "health": health.health(db, g),
    }


def _upstream_key_out(k: UpstreamKey) -> dict[str, Any]:
    return {
        "id": k.id,
        "key_id": k.key_id,
        "public_key": k.public_key,
        "tools": k.tools,
        "created_by": k.created_by,
        "created_at": k.created_at,
        "revoked_at": k.revoked_at,
    }


def _new_api_key(db: Session, p: Principal, g: Gateway) -> str:
    raw = generate_key()
    db.add(
        ApiKey(
            workspace_id=p.workspace_id,
            user_id=p.user_id,
            name=f"gateway {g.name}",
            prefix=raw[:11],
            key_hash=hash_key(raw),
            scopes=[f"{GATEWAY_SCOPE}{g.id}"],
        )
    )
    return raw


# ------------------------------------------------------------------ registration


@router.post("/gateways", status_code=201)
def register(body: GatewayIn, p: Principal = Depends(admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    agent = _agent(db, p, body.agent)
    if db.scalar(select(Gateway.id).where(Gateway.workspace_id == p.workspace_id, Gateway.name == body.name)):
        raise Conflict(f"a gateway named '{body.name}' already exists")
    if len({k.key_id for k in body.keys}) != len(body.keys):
        raise ValidationFailed("key ids must be different")
    main = None
    if body.copy_of is not None:
        main = db.scalar(
            select(Gateway).where(Gateway.workspace_id == p.workspace_id, Gateway.name == body.copy_of)
        )
        if main is None or main.agent_id != agent.id:
            raise ValidationFailed(f"copy_of: agent '{agent.slug}' has no gateway named '{body.copy_of}'")
        if main.copy_of is not None:
            raise ValidationFailed(f"copy_of: '{body.copy_of}' is itself a copy; name the gateway it copies")
    g = Gateway(
        workspace_id=p.workspace_id,
        name=body.name,
        agent_id=agent.id,
        description=body.description,
        copy_of=main.id if main else None,
        created_by=p.email,
        verified_seq=0,
        max_seq=0,
    )
    db.add(g)
    db.flush()
    for k in body.keys:
        _add_key(db, p, g, k)
    raw = _new_api_key(db, p, g)
    db.flush()
    record(
        db,
        p,
        "gateway.register",
        "gateway",
        g.id,
        data={
            "name": g.name,
            "agent": agent.slug,
            "keys": [k.key_id for k in body.keys],
            **({"copy_of": main.name} if main else {}),
        },
    )
    db.commit()
    return {
        **_gateway_out(db, g, agent.slug),
        "api_key": raw,
        "warning": "Store this key now; it cannot be shown again. It can only send this gateway's receipts.",
    }


@router.get("/gateways")
def list_gateways(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Gateway, Agent.slug)
        .join(Agent, Agent.id == Gateway.agent_id)
        .where(Gateway.workspace_id == p.workspace_id)
        .order_by(Gateway.name)
    ).all()
    return [_gateway_out(db, g, slug) for g, slug in rows]


@router.get("/gateways/{gateway_id}")
def get_gateway(
    gateway_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return _gateway_out(db, _gateway(db, p, gateway_id))


@router.post("/gateways/{gateway_id}/keys", status_code=201)
def add_key(
    gateway_id: UUID, body: KeyIn, p: Principal = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    g = _gateway(db, p, gateway_id)
    k = _add_key(db, p, g, body)
    db.flush()
    record(db, p, "gateway.key_add", "gateway", g.id, data={"key_id": k.key_id, "custody": k.custody})
    db.commit()
    return _key_out(k)


@router.post("/gateways/{gateway_id}/upstream-keys", status_code=201)
def add_upstream_key(
    gateway_id: UUID, body: UpstreamKeyIn, p: Principal = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """An upstream that signs its own responses (receiver attestation, ADR-0021 §2)."""
    g = _gateway(db, p, gateway_id)
    try:
        rc.load_public_key(body.public_key)
    except rc.ReceiptError as exc:
        raise ValidationFailed(f"key '{body.key_id}': {exc}") from exc
    taken = db.scalar(
        select(UpstreamKey.id).where(UpstreamKey.gateway_ref == g.id, UpstreamKey.key_id == body.key_id)
    )
    if taken:
        raise Conflict(f"upstream key id '{body.key_id}' is already registered for this gateway")
    k = UpstreamKey(
        workspace_id=g.workspace_id,
        gateway_ref=g.id,
        key_id=body.key_id,
        public_key=body.public_key,
        tools=sorted(set(body.tools)),
        created_by=p.email,
    )
    db.add(k)
    db.flush()
    record(db, p, "gateway.upstream_key_add", "gateway", g.id, data={"key_id": k.key_id, "tools": k.tools})
    db.commit()
    return _upstream_key_out(k)


@router.post("/gateways/{gateway_id}/upstream-keys/{key_ref}/revoke")
def revoke_upstream_key(
    gateway_id: UUID, key_ref: UUID, p: Principal = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Attestations by a revoked upstream key no longer verify on receipts that arrive later."""
    g = _gateway(db, p, gateway_id)
    k = db.get(UpstreamKey, key_ref)
    if k is None or k.gateway_ref != g.id:
        raise NotFound("upstream key not found")
    if k.revoked_at is None:
        k.revoked_at = utcnow()
        record(db, p, "gateway.upstream_key_revoke", "gateway", g.id, data={"key_id": k.key_id})
    db.commit()
    return _upstream_key_out(k)


@router.post("/gateways/{gateway_id}/keys/{key_ref}/revoke")
def revoke_key(
    gateway_id: UUID,
    key_ref: UUID,
    body: RevokeIn,
    p: Principal = Depends(admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    g = _gateway(db, p, gateway_id)
    k = db.get(GatewayKey, key_ref, with_for_update=True)
    if k is None or k.gateway_ref != g.id:
        raise NotFound("key not found")
    if k.revoked_at is not None:
        raise Conflict("key already revoked")
    k.revoked_at = body.at or utcnow()
    k.revoked_by = p.email
    record(
        db,
        p,
        "gateway.key_revoke",
        "gateway",
        g.id,
        data={"key_id": k.key_id, "at": k.revoked_at.isoformat()},
    )
    db.commit()
    return _key_out(k)


@router.post("/gateways/{gateway_id}/api-keys", status_code=201)
def new_api_key(
    gateway_id: UUID, p: Principal = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Another key for the gateway, to replace one (revoke the old one under /api-keys)."""
    g = _gateway(db, p, gateway_id)
    raw = _new_api_key(db, p, g)
    record(db, p, "gateway.api_key_create", "gateway", g.id, data={"name": g.name})
    db.commit()
    return {"api_key": raw, "warning": "Store this key now; it cannot be shown again."}


@router.get("/gateways/{gateway_id}/receipts")
def list_receipts(
    gateway_id: UUID,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    p: Principal = Depends(reader),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    g = _gateway(db, p, gateway_id)
    rows = db.scalars(
        select(ToolReceipt)
        .where(ToolReceipt.gateway_ref == g.id, ToolReceipt.seq > after_seq)
        .order_by(ToolReceipt.seq)
        .limit(limit + 1)
    ).all()
    more = len(rows) > limit
    rows = rows[:limit]
    unknown = [str(x.receipt_id) for x in rows if x.kind == "call" and _outcome_unknown(x.payload)]
    decided = reconciliations(db, [g.id], unknown)
    undone = no_longer(db, g.id, [str(x.receipt_id) for x in rows if x.kind == "call"])
    return {
        "items": [
            {
                "receipt_id": x.receipt_id,
                "seq": x.seq,
                "kind": x.kind,
                "digest": x.digest,
                "prev": x.prev,
                "key_id": x.key_id,
                "at": x.at,
                "received_at": x.received_at,
                "mode": x.mode,
                "tool": x.tool,
                "decision": x.decision,
                "execution_id": x.execution_id,
                "trace_id": x.trace_id,
                "tool_call_id": x.tool_call_id,
                "attestation": x.attestation,
                "payload": x.payload,
                "envelope": x.envelope,
                # a call of unknown outcome: what the system of record said became of it
                "reconciled": _reconciled_out(decided.get(str(x.receipt_id))),
                # a call that was done: the receipt of the second look that no longer found it so
                "no_longer": undone.get(str(x.receipt_id)),
            }
            for x in rows
        ],
        "next_cursor": str(rows[-1].seq) if more else None,
    }


def _outcome_unknown(payload: dict[str, Any]) -> bool:
    return bool((payload.get("upstream") or {}).get("unknown"))


def _reconciled_out(r: dict[str, Any] | None) -> dict[str, Any] | None:
    return None if r is None else {k: r[k] for k in ("outcome", "half_done", "seq", "attestation", "differs")}


# ------------------------------------------------------------------ ingest


class _Reject(Exception):
    def __init__(self, code: str, message: str, event: tuple[str, int, dict[str, Any]] | None = None):
        super().__init__(message)
        self.code, self.event = code, event


def _check_key(k: GatewayKey, at: datetime, now: datetime) -> None:
    """A signature that verifies is still refused if its key could not have signed it then.

    After a revocation, receipts the key signed before it are accepted for a grace period, so a
    spool can drain; but only receipts signed within that period of their arrival, so a stolen
    key cannot backdate new ones. Anything else it signed shows as a gap in the chain."""
    if k.revoked_at is not None and (
        at >= k.revoked_at or now >= k.revoked_at + REVOCATION_GRACE or now - at > REVOCATION_GRACE
    ):
        raise _Reject("key_revoked", f"key '{k.key_id}' was revoked at {k.revoked_at.isoformat()}")
    if at < k.valid_from - MAX_SKEW or (k.valid_until is not None and at >= k.valid_until):
        raise _Reject("key_not_valid", f"key '{k.key_id}' was not valid at {at.isoformat()}")


def _event(db: Session, g: Gateway, kind: str, seq: int, **detail: Any) -> None:
    db.add(ChainEvent(workspace_id=g.workspace_id, gateway_ref=g.id, kind=kind, seq=seq, detail=detail))


def _check_receipt(
    db: Session,
    g: Gateway,
    agent: Agent,
    model: rc.CallReceipt | rc.CloseReceipt | rc.ReconcileReceipt | rc.StartReceipt,
) -> None:
    if isinstance(model, rc.CallReceipt):
        if model.act.agent_id not in (agent.slug, str(agent.id)):
            raise _Reject("wrong_agent", f"gateway '{g.name}' serves agent '{agent.slug}'")
        vid = model.act.version_id
        if vid is not None:
            known = None
            with contextlib.suppress(ValueError):
                known = db.scalar(
                    select(AgentVersion.id).where(
                        AgentVersion.id == UUID(vid), AgentVersion.agent_id == agent.id
                    )
                )
            if known is None:
                raise _Reject("unknown_version", f"version '{vid}' is not a version of '{agent.slug}'")


def _upstream_keys(db: Session, g: Gateway, tool: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in db.scalars(
        # a copy calls the same upstreams, so the keys registered with the gateway it copies count too
        select(UpstreamKey).where(
            UpstreamKey.gateway_ref.in_([g.id, *([g.copy_of] if g.copy_of else [])]),
            UpstreamKey.revoked_at.is_(None),
        )
    ):
        if not k.tools or tool in k.tools:
            out[k.key_id] = rc.load_public_key(k.public_key)
    return out


def _store_receipt(db: Session, g: Gateway, opened: rc.Opened, envelope: dict, now: datetime) -> str:
    m = opened.model
    assert isinstance(m, rc.CallReceipt | rc.CloseReceipt | rc.ReconcileReceipt | rc.StartReceipt)
    same_id = db.scalar(
        select(ToolReceipt.digest).where(
            ToolReceipt.gateway_ref == g.id, ToolReceipt.receipt_id == m.receipt_id
        )
    )
    if same_id is not None:
        if same_id == opened.digest:
            return "duplicate"
        raise _Reject(
            "conflict",
            f"receipt {m.receipt_id} was already received with other content",
            ("conflict", m.seq, {"receipt_id": str(m.receipt_id), "reason": "receipt id reused"}),
        )
    stored = db.scalar(
        select(ToolReceipt.digest).where(ToolReceipt.gateway_ref == g.id, ToolReceipt.seq == m.seq)
    )
    if stored is not None:
        raise _Reject(
            "conflict",
            f"seq {m.seq} was already received with other content",
            ("conflict", m.seq, {"stored": stored, "received": opened.digest}),
        )
    ctx = m.context
    attestation = None
    if isinstance(m, rc.CallReceipt) and m.upstream.attestation:
        attestation = rc.verify_attestation(
            m.upstream.attestation, m.upstream.result_digest, _upstream_keys(db, g, m.tool), m.receipt_id
        )
    elif isinstance(m, rc.ReconcileReceipt) and m.lookup.attestation:
        # the lookup's upstream signs over its answer and this receipt's id
        attestation = rc.verify_attestation(
            m.lookup.attestation, m.lookup.result_digest, _upstream_keys(db, g, m.lookup.tool), m.receipt_id
        )
    db.add(
        ToolReceipt(
            workspace_id=g.workspace_id,
            gateway_ref=g.id,
            receipt_id=m.receipt_id,
            seq=m.seq,
            prev=m.prev,
            digest=opened.digest,
            key_id=opened.key_id,
            kind=m.kind,
            at=m.at,
            received_at=now,
            mode=getattr(m, "mode", None),
            tool=getattr(m, "tool", None),
            decision=getattr(m, "decision", None),
            execution_id=ctx.execution_id,
            trace_id=ctx.trace_id,
            tool_call_id=ctx.tool_call_id,
            attestation=attestation,
            envelope=envelope,
            payload=opened.payload,
        )
    )
    db.flush()
    # a checkpoint received earlier may already name this seq
    named = db.scalars(
        select(GatewayCheckpoint.digest).where(
            GatewayCheckpoint.gateway_ref == g.id, GatewayCheckpoint.seq == m.seq
        )
    ).all()
    if any(d != opened.digest for d in named):
        _event(db, g, "checkpoint_mismatch", m.seq, receipt=opened.digest)
    g.max_seq = max(g.max_seq, m.seq)
    return "accepted"


def _store_checkpoint(db: Session, g: Gateway, opened: rc.Opened, envelope: dict, now: datetime) -> str:
    m = opened.model
    assert isinstance(m, rc.Checkpoint)
    db.add(
        GatewayCheckpoint(
            workspace_id=g.workspace_id,
            gateway_ref=g.id,
            seq=m.seq,
            digest=m.digest,
            key_id=opened.key_id,
            at=m.at,
            received_at=now,
            envelope=envelope,
        )
    )
    if m.seq:
        stored = db.scalar(
            select(ToolReceipt.digest).where(ToolReceipt.gateway_ref == g.id, ToolReceipt.seq == m.seq)
        )
        if stored is not None and stored != m.digest:
            _event(db, g, "checkpoint_mismatch", m.seq, stored=stored, checkpoint=m.digest)
    if g.checkpoint_at is not None and m.at > g.checkpoint_at and m.seq < (g.checkpoint_seq or 0):
        # newer but further back: a correct gateway's chain never goes back (its spool keeps it
        # across restarts), so a second one signs with the same key, or the spool was lost
        _event(
            db,
            g,
            "checkpoint_mismatch",
            m.seq,
            went_back_from=g.checkpoint_seq,
            **({"checkpoint": m.digest} if m.digest else {}),
        )
        return "accepted"  # stored as evidence; it does not move the last checkpoint back
    if g.checkpoint_at is None or m.at >= g.checkpoint_at:
        first = g.checkpoint_at is None
        g.checkpoint_seq, g.checkpoint_at, g.checkpoint_received_at = m.seq, m.at, now
        if g.tools_changed != (changed := m.tools_changed or {}):
            g.tools_changed = changed
            health.queue_checkpoint_news(db, g)
        if m.boundary is not None:  # the others say nothing about it: the last try stands
            before, g.boundary = g.boundary or {}, m.boundary.model_dump(mode="json")
            if any(before.get(k) != g.boundary[k] for k in ("tools", "addresses")):
                health.queue_checkpoint_news(db, g)
        g.stopped = m.stopped.model_dump(mode="json") if m.stopped else None
        shown = m.work_not_shown
        g.work_not_shown = shown.model_dump(mode="json", exclude_none=True) if shown else None
        g.no_rule = m.no_rule.model_dump(mode="json") if m.no_rule else None
        asked = m.nobody_asks
        g.nobody_asks = asked.model_dump(mode="json", exclude_none=True) if asked else None
        held, g.totals = g.totals, [t.model_dump(mode="json") for t in m.totals or ()]
        # that one is reached or no longer is; how much of it is used changes with every checkpoint
        if [t["name"] for t in held if t["stopped"]] != [t["name"] for t in g.totals if t["stopped"]]:
            health.queue_checkpoint_news(db, g)
        others = {t["name"] for t in held} != {t["name"] for t in g.totals}
        if first or others or g.sessions_in != m.sessions_in:
            g.sessions_in = m.sessions_in
            db.flush()
            # what it shares and counts now decides about the agent's other gateways too
            for one in db.scalars(select(Gateway).where(Gateway.agent_id == g.agent_id)):
                health.queue_checkpoint_news(db, one)
    return "accepted"


def _advance(db: Session, g: Gateway) -> None:
    """Moves the verified head over receipts that are present and linked."""
    while True:
        rows = db.execute(
            select(ToolReceipt.seq, ToolReceipt.prev, ToolReceipt.digest)
            .where(ToolReceipt.gateway_ref == g.id, ToolReceipt.seq > g.verified_seq)
            .order_by(ToolReceipt.seq)
            .limit(500)
        ).all()
        moved = False
        for seq, prev, digest in rows:
            if seq != g.verified_seq + 1:
                return
            if prev != g.verified_digest:
                already = db.scalar(
                    select(func.count())
                    .select_from(ChainEvent)
                    .where(
                        ChainEvent.gateway_ref == g.id,
                        ChainEvent.kind == "link_mismatch",
                        ChainEvent.seq == seq,
                    )
                )
                if not already:
                    _event(db, g, "link_mismatch", seq, prev=prev, expected=g.verified_digest)
                return
            g.verified_seq, g.verified_digest, moved = seq, digest, True
        if not moved or len(rows) < 500:
            return


@router.post("/tool-receipts")
def ingest(
    body: ReceiptsIn, p: Principal = Depends(receipt_sender), db: Session = Depends(get_db)
) -> dict[str, Any]:
    if p.gateway_id is None:
        raise Forbidden("only a gateway key sends receipts: register the gateway to get one")
    g = _gateway(db, p, p.gateway_id, lock=True)  # one batch at a time per gateway: the head moves in order
    agent = db.get(Agent, g.agent_id)
    assert agent is not None
    keys = {k.key_id: k for k in db.scalars(select(GatewayKey).where(GatewayKey.gateway_ref == g.id))}
    public = {kid: rc.load_public_key(k.public_key) for kid, k in keys.items()}
    now = utcnow()
    events_before = _event_count(db, g)
    verified_before = g.verified_seq
    results: list[dict[str, Any]] = []
    traces: dict[str, int] = {}  # trace id: newest seq accepted for it in this batch
    unknown = 0  # calls of unknown outcome accepted in this batch
    undone = False  # a second look found that work is not there any more
    for i, envelope in enumerate(body.envelopes):
        out: dict[str, Any] = {"index": i}
        try:
            opened = rc.open_envelope(envelope, public)
            m = opened.model
            if m.gateway_id != g.name:
                raise _Reject(
                    "wrong_gateway", f"receipt is from gateway '{m.gateway_id}', this key is '{g.name}'"
                )
            _check_key(keys[opened.key_id], m.at, now)
            if m.at > now + MAX_SKEW:
                raise _Reject("clock_skew", f"dated {m.at.isoformat()}, ahead of the platform's clock")
            with db.begin_nested():
                if isinstance(m, rc.Checkpoint):
                    out["status"] = _store_checkpoint(db, g, opened, envelope, now)
                else:
                    _check_receipt(db, g, agent, m)
                    out["status"] = _store_receipt(db, g, opened, envelope, now)
                    out.update(receipt_id=str(m.receipt_id), seq=m.seq)
                    if (
                        isinstance(m, rc.CallReceipt)
                        and m.upstream.unknown
                        and m.upstream.status is None  # an accepted call has a day: the regular sweep sees it
                        and out["status"] == "accepted"
                    ):
                        unknown += 1
                    if isinstance(m, rc.ReconcileReceipt) and (m.outcome == "no_longer" or m.half_done):
                        undone = True
                    if m.context.trace_id:
                        traces[m.context.trace_id] = max(m.seq, traces.get(m.context.trace_id, 0))
        except rc.ReceiptError as exc:
            out.update(status="rejected", code=exc.code, message=str(exc))
        except _Reject as exc:
            out.update(status="rejected", code=exc.code, message=str(exc))
            if exc.event:  # recorded outside the savepoint that was rolled back
                kind, seq, detail = exc.event
                _event(db, g, kind, seq, **detail)
        results.append(out)
    g.last_received_at = now
    _advance(db, g)
    if g.verified_seq > verified_before:
        # receipts that were waiting behind a gap are verified now: their traces are covered
        for tid, top in db.execute(
            select(ToolReceipt.trace_id, func.max(ToolReceipt.seq))
            .where(
                ToolReceipt.gateway_ref == g.id,
                ToolReceipt.seq > verified_before,
                ToolReceipt.seq <= g.verified_seq,
                ToolReceipt.trace_id.is_not(None),
            )
            .group_by(ToolReceipt.trace_id)
        ).all():
            if tid:
                traces[tid] = max(top, traces.get(tid, 0))
    chain = _chain(db, g)
    events = _event_count(db, g)
    health.queue_after_ingest(db, g, events if events > events_before else 0, chain["gaps"], unknown, undone)
    # traces already checked before their receipts arrived are checked again
    monitoring.recheck_after_receipts(db, g.workspace_id, traces, chain=g.verified_seq, source=g.name)
    db.commit()
    return {"results": results, "chain": chain}


def _event_count(db: Session, g: Gateway) -> int:
    db.flush()
    return db.scalar(select(func.count()).select_from(ChainEvent).where(ChainEvent.gateway_ref == g.id)) or 0
