"""API-key authentication and role-based authorization.

Key format: `ar_<8 char prefix>_<43 char secret>`; only SHA-256 of the full key is stored.
Keys are 256-bit random values, so a fast hash is appropriate (no password stretching needed).
"""

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from fastapi import Depends, Header
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import Forbidden, Unauthorized
from agentrel_api.modules.identity.models import ROLES, ApiKey, Membership, User

# How stale `api_keys.last_used_at` may get. Writing it on every request would turn each read into
# a write and a commit on one hot row; the console only shows it as "x minutes ago".
LAST_USED_RESOLUTION = timedelta(minutes=1)

ROLE_RANK = {role: i for i, role in enumerate(ROLES)}  # viewer < engineer < reviewer < admin


@dataclass(frozen=True)
class Principal:
    workspace_id: UUID
    user_id: UUID
    email: str
    role: str
    api_key_id: UUID

    def has_role(self, minimum: str) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[minimum]


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_key() -> str:
    return f"ar_{secrets.token_hex(4)}_{secrets.token_urlsafe(32)}"


def authenticate(db: Session, raw_key: str) -> Principal:
    row = db.execute(
        select(ApiKey, User, Membership)
        .join(User, User.id == ApiKey.user_id)
        .join(
            Membership,
            (Membership.user_id == ApiKey.user_id) & (Membership.workspace_id == ApiKey.workspace_id),
        )
        .where(ApiKey.key_hash == hash_key(raw_key), ApiKey.revoked_at.is_(None))
    ).first()
    if row is None:
        raise Unauthorized("invalid or revoked API key")
    key, user, membership = row
    now = utcnow()
    if key.last_used_at is None or now - key.last_used_at >= LAST_USED_RESOLUTION:
        db.execute(update(ApiKey).where(ApiKey.id == key.id).values(last_used_at=now))
    # Always end the transaction, which hands the connection back to the pool. This dependency
    # runs in a pool thread and the handler in another: holding a connection between the two
    # lets the requests waiting for a connection take every thread while the requests holding
    # the connections wait for a thread to run their handler, until the checkout timeout fires.
    db.commit()
    return Principal(key.workspace_id, user.id, user.email, membership.role, key.id)


def get_principal(
    authorization: str | None = Header(default=None), db: Session = Depends(get_db)
) -> Principal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise Unauthorized("missing bearer API key")
    return authenticate(db, authorization.split(" ", 1)[1].strip())


def require(minimum: str) -> Callable[..., Principal]:
    def dep(principal: Principal = Depends(get_principal)) -> Principal:
        if not principal.has_role(minimum):
            raise Forbidden(f"requires role '{minimum}' or higher")
        return principal

    return dep


reader = require("viewer")
writer = require("engineer")
reviewer = require("reviewer")
