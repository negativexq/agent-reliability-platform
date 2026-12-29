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

Keys for one use by a person's tools hold less than the person's role:

- An **MCP key** (`mcp:read`, `mcp:write`) works on the MCP endpoints and nowhere else, so the key
  in a coding agent's configuration opens nothing when the agent calls the REST API itself. With
  `mcp:write` it reaches the routes marked `mcp=True` (those of the write tools).
- A **CI key** (`ci`) has at most the engineer role: it runs evaluations and asks the gate.
- A **read-only key** (`read`) reads what a viewer can, on the REST API and the read MCP endpoint. It is
  held to GET itself and not only to the viewer's role: a new route that changes something is closed to it.
- An **API key** (`api`) has its member's role. A key is this one unless it was made otherwise.

A read-only, a CI or an `mcp:read` key can also be **held to one agent** (scope `agent:<agent id>` beside
its use): `core.one_agent`.

None of them can do what a person signs for, whoever they belong to: approve a release, a policy or
a test, decide an approval, give a verdict, open a console session, or decide who and what is trusted
(members, keys, gateways, what an environment asks for). Such routes are marked `person=True`.

A **full key** (no scope, or `*`) can do all of that in its member's name (ADR-0043). A member makes one
for themselves. Any key may have an end (`expires_at`).

The console authenticates with a **session cookie** instead (ADR-0026): a random token in an
HttpOnly cookie, stored as its SHA-256 in `console_sessions`. A request that carries the cookie
and changes something must come from the API's own origin or a configured console origin. When
a request carries both a bearer key and the cookie, the key wins.
"""

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Depends, Header, Request, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from agentrel_api.core import one_agent
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import Forbidden, Unauthorized
from agentrel_api.modules.identity.models import ROLES, ApiKey, ConsoleSession, Membership, User

# How stale `api_keys.last_used_at` may get. Writing it on every request would turn each read into
# a write and a commit on one hot row; the console only shows it as "x minutes ago".
LAST_USED_RESOLUTION = timedelta(minutes=1)

ROLE_RANK = {role: i for i, role in enumerate(ROLES)}  # viewer < engineer < reviewer < admin
# How long before its end a key is said to end: two weeks, or the last quarter of a shorter life. For a
# while after it, what still uses the key fails, and that is worth saying too.
KEY_NOTICE, KEY_ENDED_NOTICE = timedelta(days=14), timedelta(days=7)
KEY_ENDS_HEADER = "X-AgentRel-Key-Ends"
TELEMETRY_SCOPE = "telemetry:"
GATEWAY_SCOPE = "gateway:"
MODEL_PROXY_SCOPE = "model_proxy:"
AGENT_SCOPE = "agent:"
AGENT_USES = ("read", "ci", "mcp:read")  # the uses a key can have that is held to one agent
# scope -> the highest role the key can use, whatever its member's
USE_SCOPES = {
    "read": "viewer",
    "mcp:read": "viewer",
    "mcp:write": "reviewer",
    "ci": "engineer",
    "api": "admin",
}
# In the ASGI scope of a request the MCP endpoints make in process (`mcp.platform`). A client
# cannot set it: only headers, path and body come from the network.
VIA_MCP = "agentrel.via_mcp"
SESSION_COOKIE = "agentrel_session"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def notice_from(since: datetime, until: datetime) -> datetime:
    return until - min(KEY_NOTICE, (until - since) / 4)


def ends_soon(since: datetime, until: datetime | None, now: datetime) -> bool:
    return until is not None and notice_from(since, until) <= now < until + KEY_ENDED_NOTICE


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


def held_to(scopes: list[str] | None) -> UUID | None:
    """The one agent the key is for."""
    for s in scopes or []:
        if s.startswith(AGENT_SCOPE):
            return UUID(s.removeprefix(AGENT_SCOPE))
    return None


def use_of(scopes: list[str] | None) -> str | None:
    return next((s for s in scopes or [] if s in USE_SCOPES), None)


def is_full(scopes: list[str] | None) -> bool:
    """The key can sign for its member."""
    return not any(f(scopes) for f in (use_of, telemetry_agent_of, gateway_of, model_proxy_agent_of))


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
    use: str | None = None  # one of USE_SCOPES; `role` is then already the lower one
    via_mcp: bool = False  # the request is an MCP tool's
    agent_id: UUID | None = None  # the key is held to this agent (core.one_agent)
    key_ends_at: datetime | None = None  # the key of this request ends, and soon

    def has_role(self, minimum: str) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[minimum]


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_key() -> str:
    return f"ar_{secrets.token_hex(4)}_{secrets.token_urlsafe(32)}"


def authenticate(db: Session, raw_key: str, *, via_mcp: bool = False) -> Principal:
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
    if key.expires_at is not None and key.expires_at <= now:
        db.commit()
        raise Unauthorized("this API key has expired: create a new one")
    ends = key.expires_at if ends_soon(key.created_at, key.expires_at, now) else None
    use = use_of(key.scopes)
    role = min(membership.role, USE_SCOPES[use], key=ROLE_RANK.__getitem__) if use else membership.role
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
        role,
        key.id,
        telemetry_agent_of(key.scopes),
        gateway_of(key.scopes),
        model_proxy_agent_of(key.scopes),
        use=use,
        via_mcp=via_mcp,
        agent_id=held_to(key.scopes),
        key_ends_at=ends,
    )


def authenticate_session(db: Session, token: str) -> Principal:
    """The principal of a console session that is neither revoked, past its absolute lifetime, idle
    for longer than the idle timeout, nor opened with an API key that has since been revoked or
    has expired."""
    settings = get_settings()
    now = utcnow()
    row = db.execute(
        select(ConsoleSession, User, Membership, ApiKey.revoked_at, ApiKey.expires_at)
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
    if row is None or row[3] is not None or (row[4] is not None and row[4] <= now):
        db.commit()
        raise Unauthorized("the session has ended: sign in again")
    session, user, membership, *_ = row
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
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Principal:
    if authorization:
        if not authorization.lower().startswith("bearer "):
            raise Unauthorized("missing bearer API key")
        p = authenticate(db, authorization.split(" ", 1)[1].strip(), via_mcp=bool(request.scope.get(VIA_MCP)))
        if p.key_ends_at:  # whoever uses a key is often not who made it, and never looks at the console
            response.headers[KEY_ENDS_HEADER] = p.key_ends_at.isoformat()
        if p.agent_id is not None:
            route = getattr(request.scope.get("route"), "path", None)
            if (request.method, route) not in one_agent.ROUTES:
                raise Forbidden("this key is held to one agent, and this is not among what it can do")
            one_agent.hold(db, p.agent_id)
        return p
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise Unauthorized("missing bearer API key or console session")
    if request.method not in SAFE_METHODS and not origin_allowed(request):
        raise Forbidden("refused: a request with the console's session must come from the console")
    return authenticate_session(db, token)


def require(
    minimum: str,
    *,
    telemetry: bool = False,
    gateway: bool = False,
    model_proxy: bool = False,
    mcp: bool = False,
    person: bool = False,
) -> Callable[..., Principal]:
    """`telemetry=True` marks the trace ingest endpoints, the only ones a telemetry key may call;
    `gateway=True` the receipt ingest, the only one a gateway key may call;
    `model_proxy=True` the same for a model proxy key; `mcp=True` a change an MCP key may make;
    `person=True` what a person signs for, or what decides who can: only a session or a full key may."""

    def dep(request: Request, principal: Principal = Depends(get_principal)) -> Principal:
        if principal.telemetry_agent_id is not None and not telemetry:
            raise Forbidden("this is a telemetry key: it can only send traces of its agent")
        if principal.gateway_id is not None and not gateway:
            raise Forbidden("this is a gateway key: it can only send its gateway's receipts")
        if principal.model_proxy_agent_id is not None and not model_proxy:
            raise Forbidden("this is a model proxy key: it can only send what the proxy saw")
        if principal.use and person:
            raise Forbidden(
                f"this key ({principal.use}) cannot do what a person signs for: do it in the console"
            )
        if principal.use and principal.use.startswith("mcp:") and not principal.via_mcp:
            raise Forbidden("this is an MCP key: it works on the MCP endpoints only")
        changes = request.method not in SAFE_METHODS
        if principal.use == "read" and changes and not (principal.via_mcp and mcp and minimum == "viewer"):
            raise Forbidden("this is a read-only key: it changes nothing")
        if principal.use and principal.use.startswith("mcp:") and changes and not mcp:
            raise Forbidden("an MCP key cannot do this")
        if not principal.has_role(minimum):
            raise Forbidden(f"requires role '{minimum}' or higher")
        return principal

    return dep


reader = require("viewer")
writer = require("engineer")
reviewer = require("reviewer")
person = require("viewer", person=True)
labeler = require("engineer", person=True)  # a human verdict is a human's
# what the MCP tools send, beside reading
mcp_reader = require("viewer", mcp=True)
mcp_writer = require("engineer", mcp=True)
mcp_reviewer = require("reviewer", mcp=True)
ingester = require("engineer", telemetry=True)
receipt_sender = require("engineer", gateway=True)
proxy_sender = require("engineer", model_proxy=True)
