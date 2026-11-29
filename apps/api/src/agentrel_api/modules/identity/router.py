"""API key management. Plaintext keys are shown exactly once, at creation."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import ROLE_RANK, Principal, generate_key, hash_key, reader
from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.identity.models import ApiKey, Membership, User

router = APIRouter(tags=["identity"])


def key_out(k: ApiKey, email: str) -> dict[str, Any]:
    return {
        "id": k.id,
        "name": k.name,
        "prefix": k.prefix,
        "user": email,
        "created_at": k.created_at,
        "last_used_at": k.last_used_at,
        "revoked_at": k.revoked_at,
    }


@router.get("/me")
def me(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    name = db.scalar(select(User.name).where(User.email == p.email))
    return {"email": p.email, "name": name, "role": p.role, "workspace_id": p.workspace_id, "api_key_id": p.api_key_id}


@router.get("/members")
def members(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.execute(
        select(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == p.workspace_id)
        .order_by(User.email)
    ).all()
    return [{"email": u.email, "name": u.name, "role": m.role} for u, m in rows]


@router.get("/api-keys")
def list_keys(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    q = (
        select(ApiKey, User.email)
        .join(User, User.id == ApiKey.user_id)
        .where(ApiKey.workspace_id == p.workspace_id)
    )
    if not p.has_role("admin"):
        q = q.where(ApiKey.user_id == p.user_id)
    return [key_out(k, e) for k, e in db.execute(q.order_by(ApiKey.created_at.desc())).all()]


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str | None = Field(default=None, description="admins may create keys for other members")


@router.post("/api-keys", status_code=201)
def create_key(body: KeyIn, p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    target_email = (body.email or p.email).lower()
    if target_email != p.email.lower() and not p.has_role("admin"):
        raise Forbidden("only admins can create keys for other members")
    row = db.execute(
        select(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == p.workspace_id, User.email == target_email)
    ).first()
    if row is None:
        raise NotFound(f"no member '{target_email}' in this workspace")
    user, membership = row
    if ROLE_RANK[membership.role] > ROLE_RANK[p.role]:
        raise Forbidden("cannot create a key with more privileges than your own")
    raw = generate_key()
    k = ApiKey(
        workspace_id=p.workspace_id,
        user_id=user.id,
        name=body.name,
        prefix=raw[:11],
        key_hash=hash_key(raw),
        scopes=[],
    )
    db.add(k)
    db.flush()
    record(db, p, "api_key.create", "api_key", k.id, data={"name": body.name, "user": target_email})
    db.commit()
    return {**key_out(k, user.email), "key": raw, "warning": "Store this key now; it cannot be shown again."}


@router.delete("/api-keys/{key_id}")
def revoke_key(key_id: UUID, p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    k = db.get(ApiKey, key_id, with_for_update=True)
    if k is None or k.workspace_id != p.workspace_id:
        raise NotFound("API key not found")
    if k.user_id != p.user_id and not p.has_role("admin"):
        raise Forbidden("only admins can revoke other members' keys")
    if k.revoked_at is not None:
        raise Conflict("key already revoked")
    if k.id == p.api_key_id:
        raise ValidationFailed("you cannot revoke the key you are using for this request")
    k.revoked_at = utcnow()
    record(db, p, "api_key.revoke", "api_key", k.id, data={"name": k.name})
    db.commit()
    return {"ok": True}
