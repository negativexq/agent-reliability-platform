"""API-key authentication and role-based authorization.

Key format: `ar_<8 char prefix>_<43 char secret>`; only SHA-256 of the full key is stored.
Keys are 256-bit random values, so a fast hash is appropriate (no password stretching needed).

A **telemetry key** (scope `telemetry:<agent id>`) only sends traces, and only for one agent:
every other endpoint refuses it, and the ingest refuses traces of any other agent. Give it to
the exporter that runs next to the agent, so a leaked key cannot read data or speak for
another agent.

A **gateway key** (scope `gateway:<gateway id>`) only sends that tool gateway's signed receipts
(ADR-0021); every other endpoint refuses it.

A **model proxy key** (scope `model_proxy:<agent id>`) only sends what the proxy in front of that
agent's model provider saw (ADR-0030), and is the only key that can.

The console authenticates with a **session cookie** instead (ADR-0026): a random token in an
HttpOnly cookie, stored as its SHA-256 in `console_sessions`. A request that carries the cookie
and changes something must come from the API's own origin or a configured console origin. When
a request carries both a bearer key and the cookie, the key wins.
"""

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Depends, Header, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from agentrel_api.core.config import get_settings
from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import Forbidden, Unauthorized
from agentrel_api.modules.identity.models import ROLES, ApiKey, ConsoleSession, Membership, User

# How stale `api_keys.last_used_at` may get. Writing it on every request would turn each read into
# a write and a commit on one hot row; the console only shows it as "x minutes ago".
LAST_USED_RESOLUTION = timedelta(minutes=1)

ROLE_RANK = {role: i for i, role in enumerate(ROLES)}  # viewer < engineer < reviewer < admin
TELEMETRY_SCOPE = "telemetry:"
GATEWAY_SCOPE = "gateway:"
MODEL_PROXY_SCOPE = "model_proxy:"
SESSION_COOKIE = "agentrel_session"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def telemetry_agent_of(scopes: list[str] | None) -> UUID | None:
    for s in scopes or []:
        if s.startswith(TELEMETRY_SCOPE):
            return UUID(s.removeprefix(TELEMETRY_SCOPE))
    return None


def gateway_of(scopes: list[str] | None) -> UUID | None:
    for s in scopes or []:
        if s.startswith(GATEWAY_SCOPE):
            return UUID(s.removeprefix(GATEWAY_SCOPE))
    return None


def model_proxy_agent_of(scopes: list[str] | None) -> UUID | None:
    for s in scopes or []:
        if s.startswith(MODEL_PROXY_SCOPE):
            return UUID(s.removeprefix(MODEL_PROXY_SCOPE))
    return None


@dataclass(frozen=True)
class Principal:
    workspace_id: UUID
    user_id: UUID
    email: str
    role: str
    # the key of this request; for a session, the key it was opened with (None: a password)
    api_key_id: UUID | None
    telemetry_agent_id: UUID | None = None  # set for telemetry keys: ingest for this agent only
    gateway_id: UUID | None = None  # set for gateway keys: receipts of this gateway only
    model_proxy_agent_id: UUID | None = None  # set for model proxy keys: this agent's calls only
    session_id: UUID | None = None  # set when the request came with the console's session cookie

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
    return Principal(
        key.workspace_id,
        user.id,
        user.email,
        membership.role,
        key.id,
        telemetry_agent_of(key.scopes),
        gateway_of(key.scopes),
        model_proxy_agent_of(key.scopes),
    )


def authenticate_session(db: Session, token: str) -> Principal:
    """The principal of a console session that is neither revoked, past its absolute lifetime, idle
    for longer than the idle timeout, nor opened with an API key that has since been revoked."""
    settings = get_settings()
    now = utcnow()
    row = db.execute(
        select(ConsoleSession, User, Membership, ApiKey.revoked_at)
        .join(User, User.id == ConsoleSession.user_id)
        .join(
            Membership,
            (Membership.user_id == ConsoleSession.user_id)
            & (Membership.workspace_id == ConsoleSession.workspace_id),
        )
        .outerjoin(ApiKey, ApiKey.id == ConsoleSession.api_key_id)
        .where(
            ConsoleSession.token_hash == hash_key(token),
            ConsoleSession.revoked_at.is_(None),
            ConsoleSession.expires_at > now,
            ConsoleSession.last_seen_at > now - timedelta(minutes=settings.session_idle_minutes),
        )
    ).first()
    if row is None or row[3] is not None:
        db.commit()
        raise Unauthorized("the session has ended: sign in again")
    session, user, membership, _ = row
    if now - session.last_seen_at >= LAST_USED_RESOLUTION:
        db.execute(update(ConsoleSession).where(ConsoleSession.id == session.id).values(last_seen_at=now))
    db.commit()  # hand the connection back before the handler runs (see `authenticate`)
    return Principal(
        session.workspace_id, user.id, user.email, membership.role, session.api_key_id, session_id=session.id
    )


def origin_allowed(request: Request) -> bool:
    """The request's `Origin` is the API's own (same host and port) or a configured console
    origin. Browsers send `Origin` with every request that is not a GET or HEAD."""
    origin = request.headers.get("origin")
    if not origin:
        return False
    origin = origin.rstrip("/")
    if origin in get_settings().cors_origin_list:
        return True
    # behind a TLS-terminating proxy the API may see http while the browser says https: compare
    # host and port, which one origin cannot share between two schemes
    return urlsplit(origin).netloc.lower() == request.headers.get("host", "").lower()


def get_principal(
    request: Request, authorization: str | None = Header(default=None), db: Session = Depends(get_db)
) -> Principal:
    if authorization:
        if not authorization.lower().startswith("bearer "):
            raise Unauthorized("missing bearer API key")
        return authenticate(db, authorization.split(" ", 1)[1].strip())
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise Unauthorized("missing bearer API key or console session")
    if request.method not in SAFE_METHODS and not origin_allowed(request):
        raise Forbidden("refused: a request with the console's session must come from the console")
    return authenticate_session(db, token)


def require(
    minimum: str, *, telemetry: bool = False, gateway: bool = False, model_proxy: bool = False
) -> Callable[..., Principal]:
    """`telemetry=True` marks the trace ingest endpoints, the only ones a telemetry key may call;
    `gateway=True` the receipt ingest, the only one a gateway key may call;
    `model_proxy=True` the same for a model proxy key."""

    def dep(principal: Principal = Depends(get_principal)) -> Principal:
        if principal.telemetry_agent_id is not None and not telemetry:
            raise Forbidden("this is a telemetry key: it can only send traces of its agent")
        if principal.gateway_id is not None and not gateway:
            raise Forbidden("this is a gateway key: it can only send its gateway's receipts")
        if principal.model_proxy_agent_id is not None and not model_proxy:
            raise Forbidden("this is a model proxy key: it can only send what the proxy saw")
        if not principal.has_role(minimum):
            raise Forbidden(f"requires role '{minimum}' or higher")
        return principal

    return dep


reader = require("viewer")
writer = require("engineer")
reviewer = require("reviewer")
ingester = require("engineer", telemetry=True)
receipt_sender = require("engineer", gateway=True)
proxy_sender = require("engineer", model_proxy=True)
