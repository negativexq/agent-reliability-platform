"""API key management and console sign-in. Plaintext keys are shown exactly once, at creation.

Signing in to the console opens a session (ADR-0026): its token goes to the browser in an
HttpOnly cookie and never appears in a response body, so scripts in the console cannot read it.
People sign in with an email and password, or with an API key they already have.
"""

import contextlib
import secrets
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID

from agentrel_guardrails import pii
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import (
    AGENT_SCOPE,
    AGENT_USES,
    MODEL_PROXY_SCOPE,
    ROLE_RANK,
    SESSION_COOKIE,
    TELEMETRY_SCOPE,
    Principal,
    ends_soon,
    gateway_of,
    generate_key,
    hash_key,
    held_to,
    is_full,
    model_proxy_agent_of,
    origin_allowed,
    person,
    reader,
    require,
    telemetry_agent_of,
    use_of,
)
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import Conflict, Forbidden, NotFound, Unauthorized, ValidationFailed
from agentrel_api.core.passwords import verify_password
from agentrel_api.modules.agents.models import Agent
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.gateways.models import Gateway
from agentrel_api.modules.identity import throttle
from agentrel_api.modules.identity.models import ApiKey, ConsoleSession, Membership, User, Workspace
from agentrel_api.modules.tracing import pii_policy

router = APIRouter(tags=["identity"])


def key_out(
    k: ApiKey, email: str, agent_slug: str | None = None, gateway_name: str | None = None
) -> dict[str, Any]:
    agent_id = telemetry_agent_of(k.scopes)
    gateway_id = gateway_of(k.scopes)
    proxy_of = model_proxy_agent_of(k.scopes)
    only = held_to(k.scopes)
    return {
        "id": k.id,
        "name": k.name,
        "prefix": k.prefix,
        "user": email,
        "telemetry_agent": {"id": agent_id, "slug": agent_slug} if agent_id else None,
        "model_proxy_agent": {"id": proxy_of, "slug": agent_slug} if proxy_of else None,
        "agent": {"id": only, "slug": agent_slug} if only else None,  # held to it, beside its `use`
        "gateway": {"id": gateway_id, "name": gateway_name} if gateway_id else None,
        "use": use_of(k.scopes),
        "full": is_full(k.scopes),
        "created_at": k.created_at,
        "expires_at": k.expires_at,
        "ends_soon": k.revoked_at is None and ends_soon(k.created_at, k.expires_at, utcnow()),
        "last_used_at": k.last_used_at,
        "revoked_at": k.revoked_at,
    }


# Expired or revoked sessions are kept this long (for `/me` and the audit trail), then deleted
# when their user next signs in.
SESSION_RETENTION = timedelta(days=1)


class SignIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=200)


def _refuse_foreign_origin(request: Request) -> None:
    """A browser on another site must not sign this browser in to an account (login CSRF).
    Clients that send no `Origin`, such as the CLI, cannot be made to send a cookie either."""
    if request.headers.get("origin") and not origin_allowed(request):
        raise Forbidden("refused: sign in from the console")


def _open_session(
    db: Session,
    request: Request,
    response: Response,
    workspace_id: UUID,
    user_id: UUID,
    api_key_id: UUID | None = None,
) -> ConsoleSession:
    settings = get_settings()
    now = utcnow()
    db.execute(
        delete(ConsoleSession).where(
            ConsoleSession.user_id == user_id,
            or_(
                ConsoleSession.expires_at < now - SESSION_RETENTION,
                ConsoleSession.revoked_at < now - SESSION_RETENTION,
                ConsoleSession.last_seen_at
                < now - timedelta(minutes=settings.session_idle_minutes) - SESSION_RETENTION,
            ),
        )
    )
    token = secrets.token_urlsafe(32)
    session = ConsoleSession(
        workspace_id=workspace_id,
        user_id=user_id,
        token_hash=hash_key(token),
        api_key_id=api_key_id,
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(hours=settings.session_max_hours),
        user_agent=(request.headers.get("user-agent") or "")[:300] or None,
    )
    db.add(session)
    db.flush()
    secure = settings.session_cookie_secure
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_max_hours * 3600,
        path="/api",
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https" if secure is None else secure,
    )
    return session


def _session_out(session: ConsoleSession, email: str, name: str | None, role: str) -> dict[str, Any]:
    idle = timedelta(minutes=get_settings().session_idle_minutes)
    return {
        "email": email,
        "name": name,
        "role": role,
        "session": {
            "via": "api_key" if session.api_key_id else "password",
            "created_at": session.created_at,
            "expires_at": min(session.expires_at, session.last_seen_at + idle),
            "ends_at": session.expires_at,
        },
    }


@router.post("/auth/sign-in")
def sign_in(
    body: SignIn, request: Request, response: Response, db: Session = Depends(get_db)
) -> dict[str, Any]:
    _refuse_foreign_origin(request)
    email = body.email.strip().lower()
    address = throttle.address_of(request)
    throttle.attempt(db, email, address)
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    membership = (
        db.scalar(select(Membership).where(Membership.user_id == user.id).order_by(Membership.created_at))
        if user
        else None
    )
    if not verify_password(body.password, user.password_hash if user else None) or membership is None:
        raise Unauthorized("Wrong email or password.")
    throttle.succeeded(db, email, address)
    assert user is not None  # verify_password fails without a stored hash
    session = _open_session(db, request, response, membership.workspace_id, user.id)
    p = Principal(membership.workspace_id, user.id, user.email, membership.role, None, session_id=session.id)
    record(db, p, "auth.sign_in", "user", user.id, data={"via": "password"})
    db.commit()
    return _session_out(session, user.email, user.name, membership.role)


@router.post("/auth/session")
def open_session_with_key(
    request: Request, response: Response, p: Principal = Depends(person), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Opens a console session for the API key this request is sent with, so the console never
    keeps the key. Keys for one use are refused by `person`: they are not people."""
    _refuse_foreign_origin(request)
    if p.session_id is not None:
        raise ValidationFailed("send an API key to open a session, not a session")
    session = _open_session(db, request, response, p.workspace_id, p.user_id, p.api_key_id)
    key = db.get(ApiKey, p.api_key_id)
    record(
        db,
        p,
        "auth.sign_in",
        "user",
        p.user_id,
        data={"via": "api_key", "api_key": key.prefix if key else None},
    )
    db.commit()
    name = db.scalar(select(User.name).where(User.id == p.user_id))
    return _session_out(session, p.email, name, p.role)


@router.post("/auth/sign-out")
def sign_out(
    response: Response, p: Principal = Depends(person), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Ends the console session this request came with. API keys are left alone: revoke one in
    the API keys list."""
    revoked = False
    if p.session_id is not None:
        session = db.get(ConsoleSession, p.session_id, with_for_update=True)
        if session is not None and session.revoked_at is None:
            session.revoked_at = utcnow()
            revoked = True
            record(db, p, "auth.sign_out", "user", p.user_id)
    db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/api", httponly=True, samesite="strict")
    return {"ok": True, "revoked": revoked}


def active_sessions(workspace_id: UUID, user_id: UUID) -> Any:
    now = utcnow()
    idle = timedelta(minutes=get_settings().session_idle_minutes)
    return select(ConsoleSession).where(
        ConsoleSession.user_id == user_id,
        ConsoleSession.workspace_id == workspace_id,
        ConsoleSession.revoked_at.is_(None),
        ConsoleSession.expires_at > now,
        ConsoleSession.last_seen_at > now - idle,
    )


@router.get("/auth/sessions")
def list_sessions(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """The caller's own sessions that can still be used, newest first. An admin sees those of the other
    members at `/members/{email}/sessions`."""
    return sessions_out(db, p, p.user_id)


def sessions_out(db: Session, p: Principal, user_id: UUID) -> list[dict[str, Any]]:
    idle = timedelta(minutes=get_settings().session_idle_minutes)
    of = active_sessions(p.workspace_id, user_id)
    rows = db.scalars(of.order_by(ConsoleSession.created_at.desc())).all()
    return [
        {
            "id": r.id,
            "via": "api_key" if r.api_key_id else "password",
            "user_agent": r.user_agent,
            "created_at": r.created_at,
            "last_seen_at": r.last_seen_at,
            "expires_at": min(r.expires_at, r.last_seen_at + idle),
            "current": r.id == p.session_id,
        }
        for r in rows
    ]


@router.delete("/auth/sessions/{session_id}")
def revoke_session(
    session_id: UUID, response: Response, p: Principal = Depends(person), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Ends one of the caller's sessions. Ending the current one is signing out."""
    session = db.get(ConsoleSession, session_id, with_for_update=True)
    if session is None or session.user_id != p.user_id or session.workspace_id != p.workspace_id:
        raise NotFound("session not found")
    if session.revoked_at is None:
        session.revoked_at = utcnow()
        record(db, p, "auth.session_revoke", "user", p.user_id, data={"session": str(session.id)})
    db.commit()
    if session.id == p.session_id:
        response.delete_cookie(SESSION_COOKIE, path="/api", httponly=True, samesite="strict")
    return {"ok": True}


@router.post("/auth/sessions/revoke-others")
def revoke_other_sessions(p: Principal = Depends(person), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Signs the caller out everywhere else: every session but the one this request came with
    (with an API key, every session)."""
    query = active_sessions(p.workspace_id, p.user_id)
    if p.session_id:
        query = query.where(ConsoleSession.id != p.session_id)
    others = db.scalars(query).all()
    now = utcnow()
    for r in others:
        r.revoked_at = now
    if others:
        record(db, p, "auth.sign_out_everywhere", "user", p.user_id, data={"sessions": len(others)})
    db.commit()
    return {"ok": True, "revoked": len(others)}


@router.get("/me")
def me(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    name = db.scalar(select(User.name).where(User.email == p.email))
    session = db.get(ConsoleSession, p.session_id) if p.session_id else None
    return {
        "email": p.email,
        "name": name,
        "role": p.role,
        "workspace_id": p.workspace_id,
        "api_key_id": p.api_key_id,
        "use": p.use,
        "agent_id": p.agent_id,
        "key_ends_at": p.key_ends_at,
        "session": _session_out(session, p.email, name, p.role)["session"] if session else None,
    }


# Ceilings the API actually enforces (see core/config.py). Settings that exist but are not
# enforced anywhere are deliberately left out, so the console never shows a limit that does nothing.
LIMITS: list[tuple[str, str, str, str]] = [
    (
        "max_executions_per_run",
        "Executions per evaluation run",
        "count",
        "Scenarios x repeats; larger runs are rejected.",
    ),
    (
        "max_repeats",
        "Repeats per scenario",
        "count",
        "How many times one scenario may run in a single evaluation.",
    ),
    ("max_import_items", "Items per dataset import", "count", "Rows accepted in one dataset upload."),
    ("max_request_bytes", "Request size", "bytes", "Largest request body the API accepts."),
    (
        "max_judge_calls_per_execution",
        "LLM judge calls per execution",
        "count",
        "Stops runaway model usage in one execution.",
    ),
    (
        "max_calibration_items",
        "Items per calibration set",
        "count",
        "Human-labelled items a calibration run may use.",
    ),
    (
        "max_simulation_turns",
        "Simulated-user turns",
        "count",
        "Ceiling on conversation turns in any simulated scenario.",
    ),
    (
        "job_max_attempts",
        "Attempts per background job",
        "count",
        "How often a failed job is retried before it is marked failed.",
    ),
    (
        "job_retention_days",
        "Finished jobs kept",
        "days",
        "Background jobs that ended longer ago are deleted. Runs, results and the audit log stay.",
    ),
    (
        "worker_concurrency",
        "Parallel jobs per worker",
        "count",
        "Executions one worker process runs at the same time.",
    ),
]


@router.get("/workspace")
def workspace(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The caller's workspace: identity, what it contains, and the limits the server enforces."""
    from agentrel_api.modules.agents.models import Agent
    from agentrel_api.modules.datasets.models import Dataset
    from agentrel_api.modules.evaluations.models import EvaluationRun
    from agentrel_api.modules.releases.models import Release
    from agentrel_api.modules.scenarios.models import TestSuite

    ws = db.get(Workspace, p.workspace_id)
    if ws is None:
        raise NotFound("workspace not found")

    def count(model: Any, *where: Any) -> int:
        return (
            db.scalar(select(func.count()).select_from(model).where(model.workspace_id == ws.id, *where)) or 0
        )

    s = get_settings()
    out: dict[str, Any] = {
        "id": ws.id,
        "slug": ws.slug,
        "name": ws.name,
        "created_at": ws.created_at,
        "usage": {
            "members": count(Membership),
            "active_api_keys": count(
                ApiKey,
                ApiKey.revoked_at.is_(None),
                or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > utcnow()),
            ),
            "agents": count(Agent, Agent.archived_at.is_(None)),
            "datasets": count(Dataset),
            "test_suites": count(TestSuite),
            "evaluation_runs": count(EvaluationRun),
            "releases": count(Release),
        },
        "limits": [
            {"key": k, "label": label, "unit": unit, "value": getattr(s, k), "description": d}
            for k, label, unit, d in LIMITS
        ],
    }
    # Host allowlists describe internal infrastructure: only admins see them.
    if p.has_role("admin"):
        out["allowed_agent_hosts"] = s.allowed_hosts
        out["allowed_model_hosts"] = s.model_hosts
    return out


@router.get("/members")
def members(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.execute(
        select(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == p.workspace_id)
        .order_by(User.email)
    ).all()
    keys = dict(
        db.execute(
            select(ApiKey.user_id, func.count())
            .where(ApiKey.workspace_id == p.workspace_id, ApiKey.revoked_at.is_(None))
            .group_by(ApiKey.user_id)
        ).all()
    )
    return [
        {
            "email": u.email,
            "name": u.name,
            "role": m.role,
            "has_password": u.password_hash is not None,
            "api_keys": keys.get(u.id, 0),  # what removing them would revoke
        }
        for u, m in rows
    ]


def _agent_of(k: ApiKey) -> UUID | None:
    return telemetry_agent_of(k.scopes) or model_proxy_agent_of(k.scopes) or held_to(k.scopes)


@router.get("/api-keys")
def list_keys(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    q = (
        select(ApiKey, User.email)
        .join(User, User.id == ApiKey.user_id)
        .where(ApiKey.workspace_id == p.workspace_id)
    )
    if not p.has_role("admin"):
        q = q.where(ApiKey.user_id == p.user_id)
    rows = db.execute(q.order_by(ApiKey.created_at.desc())).all()
    ids = {a for k, _ in rows if (a := _agent_of(k))}
    slugs = dict(db.execute(select(Agent.id, Agent.slug).where(Agent.id.in_(ids))).all()) if ids else {}
    gids = {g for k, _ in rows if (g := gateway_of(k.scopes))}
    named = select(Gateway.id, Gateway.name).where(Gateway.id.in_(gids))
    names = dict(db.execute(named).all()) if gids else {}
    return [
        key_out(
            k,
            e,
            slugs.get(a) if (a := _agent_of(k)) else None,
            names.get(g) if (g := gateway_of(k.scopes)) else None,
        )
        for k, e in rows
    ]


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str | None = Field(default=None, description="admins may create keys for other members")
    telemetry_agent: str | None = Field(
        default=None,
        description="agent slug or id: a key that can only send traces of this agent (engineer or higher)",
    )
    model_proxy_agent: str | None = Field(
        default=None,
        description="agent slug or id: a key for the proxy in front of this agent's model provider, which "
        "can only send what the proxy saw (engineer or higher)",
    )
    use: Literal["read", "mcp:read", "mcp:write", "ci", "api", "full"] | None = Field(
        default=None,
        description="what the key may do: only read (`read`), the MCP endpoints (to read, or with the write "
        "tools), a CI pipeline, or the whole API by its member's role (`api`, when nothing is chosen). None "
        "of these can approve a release, decide an approval, sign in, or change members, keys and gateways. "
        "`full` can do all of that in its member's name; only the member can make it",
    )
    agent: str | None = Field(
        default=None,
        min_length=1,
        description="agent slug or id: the key sees and does only what is about this agent. With the uses "
        "`read`, `ci` and `mcp:read`",
    )
    expires_in_days: int | None = Field(default=None, ge=1, le=3650, description="omitted: until revoked")

    @model_validator(mode="after")
    def _one_use(self) -> "KeyIn":
        if sum(map(bool, (self.telemetry_agent, self.model_proxy_agent, self.use))) > 1:
            raise ValueError("a key has one use: telemetry_agent, model_proxy_agent or use")
        if not (self.telemetry_agent or self.model_proxy_agent or self.use):
            self.use = "api"
        if self.agent is not None and self.use not in AGENT_USES:
            raise ValueError(f"only a key with the use {', '.join(AGENT_USES)} can be held to one agent")
        return self


@router.post("/api-keys", status_code=201)
def create_key(body: KeyIn, p: Principal = Depends(person), db: Session = Depends(get_db)) -> dict[str, Any]:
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
    agent: Agent | None = None
    use, scope = (
        ("telemetry_agent", TELEMETRY_SCOPE)
        if body.telemetry_agent
        else ("model_proxy_agent", MODEL_PROXY_SCOPE)
        if body.model_proxy_agent
        else ("agent", AGENT_SCOPE)
    )
    if ref := body.telemetry_agent or body.model_proxy_agent or body.agent:
        if not body.agent and ROLE_RANK[membership.role] < ROLE_RANK["engineer"]:
            what = (
                "a telemetry key sends traces" if body.telemetry_agent else "a model proxy key sends records"
            )
            raise Forbidden(f"{what}, which needs the engineer role or higher")
        cond = Agent.slug == ref
        with contextlib.suppress(ValueError):  # a slug, not an id
            cond = cond | (Agent.id == UUID(ref))
        agent = db.scalar(select(Agent).where(Agent.workspace_id == p.workspace_id, cond))
        if agent is None:
            raise NotFound(f"agent '{ref}' not found")
    if body.use in ("mcp:write", "ci") and ROLE_RANK[membership.role] < ROLE_RANK["engineer"]:
        raise Forbidden("this key makes changes, which needs the engineer role or higher")
    if body.use == "full" and user.id != p.user_id:
        raise Forbidden("a full key signs in its member's name: only they can make it")
    raw = generate_key()
    k = ApiKey(
        workspace_id=p.workspace_id,
        user_id=user.id,
        name=body.name,
        prefix=raw[:11],
        key_hash=hash_key(raw),
        scopes=(["*" if body.use == "full" else body.use] if body.use else [])
        + ([f"{scope}{agent.id}"] if agent else []),
        expires_at=utcnow() + timedelta(days=body.expires_in_days) if body.expires_in_days else None,
    )
    db.add(k)
    db.flush()
    record(
        db,
        p,
        "api_key.create",
        "api_key",
        k.id,
        data={
            "name": body.name,
            "user": target_email,
            **({use: agent.slug} if agent else {}),
            **({"use": body.use} if body.use else {}),
            **({"expires_in_days": body.expires_in_days} if body.expires_in_days else {}),
        },
    )
    db.commit()
    return {
        **key_out(k, user.email, agent.slug if agent else None),
        "key": raw,
        "warning": "Store this key now; it cannot be shown again.",
    }


@router.delete("/api-keys/{key_id}")
def revoke_key(key_id: UUID, p: Principal = Depends(person), db: Session = Depends(get_db)) -> dict[str, Any]:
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


# ------------------------------------------------------------------ personal data policy


def _policy_out(stored: dict[str, Any]) -> dict[str, Any]:
    return {
        "built_in": sorted(pii.HIGH_CONFIDENCE),
        "types": list(stored.get("types") or []),
        "rules": [{"name": r["name"], "pattern": r["pattern"]} for r in stored.get("rules") or []],
    }


@router.get("/workspace/pii-policy")
def get_pii_policy(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    """What the platform masks before storing data or sending it to a model provider: the
    built-in identifiers, always, and what this workspace adds."""
    return _policy_out(pii_policy.stored_policy(db, p.workspace_id))


@router.put("/workspace/pii-policy")
def put_pii_policy(
    body: pii_policy.PiiPolicyIn, p: Principal = Depends(require("admin")), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Replaces the workspace's policy. It applies to data stored and prompts sent from now on;
    what was stored before is not masked again."""
    ws = db.get(Workspace, p.workspace_id)
    if ws is None:
        raise NotFound("workspace not found")
    ws.pii_policy = body.model_dump()
    record(
        db,
        p,
        "workspace.pii_policy",
        "workspace",
        ws.id,
        data={"types": body.types, "rules": [r.name for r in body.rules]},
    )
    db.commit()
    return _policy_out(ws.pii_policy)


class PolicyPreview(BaseModel):
    policy: pii_policy.PiiPolicyIn
    text: str = Field(max_length=10_000)


@router.post("/workspace/pii-policy/preview")
def preview_pii_policy(body: PolicyPreview, p: Principal = Depends(reader)) -> dict[str, Any]:
    """What a policy would mask in a sample text, without saving it. The response holds only the
    masked text and masked previews."""
    policy = pii_policy.compile_policy(body.policy.model_dump())
    masked, matches = pii.mask(body.text, policy.types, policy.rules)
    return {"masked": masked, "matches": [{"type": m.type, "preview": m.preview} for m in matches]}


# ------------------------------------------------------------------ retention (tracing/retention.py)


class RetentionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trace_retention_days: int | None = Field(default=None, ge=7, le=3650)
    check_retention_days: int | None = Field(default=None, ge=30, le=3650)


def _retention_out(ws: Workspace) -> dict[str, Any]:
    return {name: getattr(ws, name) for name in RetentionIn.model_fields}


@router.get("/workspace/retention")
def get_retention(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    """How many days production traces and the results of online checks are kept (null: until they
    are deleted, and for good)."""
    ws = db.get(Workspace, p.workspace_id)
    if ws is None:
        raise NotFound("workspace not found")
    return _retention_out(ws)


@router.put("/workspace/retention")
def put_retention(
    body: RetentionIn, p: Principal = Depends(require("admin")), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Sets how long each is kept; what is left out stays as it is. The hourly sweep deletes what was
    stored longer ago. Test runs and findings are kept, and so are the check results that a comparison of
    failure rates or an unresolved finding still needs."""
    ws = db.get(Workspace, p.workspace_id)
    if ws is None:
        raise NotFound("workspace not found")
    given = body.model_dump(exclude_unset=True)
    if not given:
        raise ValidationFailed("say what to keep and for how long")
    for name, days in given.items():
        setattr(ws, name, days)
    record(db, p, "workspace.retention", "workspace", ws.id, data=given)
    db.commit()
    return _retention_out(ws)
