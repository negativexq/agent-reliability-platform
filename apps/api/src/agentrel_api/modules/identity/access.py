"""Bringing people in: invites and password links (single-use, like API keys shown once).

An admin **invites** someone by email with a role, or gives an existing member a **password
link** to set or reset their password. Either way the admin gets a link to hand over (the token
is shown once and only its SHA-256 is stored). Opening it, the person chooses a password and is
signed in: an invite makes them a member then, not before, so a pending invite gives no access.

One person, one workspace: the console has no workspace switcher, so an email that already
belongs to someone cannot be invited again. Setting a password through a link ends that person's
other console sessions, since a reset usually means the old password is not safe.
"""

import secrets
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, hash_key, require
from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import Conflict, NotFound, ValidationFailed
from agentrel_api.core.passwords import hash_password
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.identity.models import (
    ROLES,
    AccessLink,
    ConsoleSession,
    Membership,
    User,
    Workspace,
)
from agentrel_api.modules.identity.router import _open_session, _refuse_foreign_origin, _session_out

router = APIRouter(tags=["identity"])
admin = require("admin")

INVITE_TTL = timedelta(days=7)
PASSWORD_LINK_TTL = timedelta(hours=24)
MIN_PASSWORD = 12


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    name: str = Field(default="", max_length=200)
    role: Literal["viewer", "engineer", "reviewer", "admin"] = "engineer"


class TokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class AcceptIn(TokenIn):
    password: str = Field(min_length=MIN_PASSWORD, max_length=200)
    name: str = Field(default="", max_length=200)


def _issue(
    db: Session, p: Principal, purpose: str, email: str, name: str, role: str
) -> tuple[AccessLink, str]:
    # one open link per person and purpose: a new one replaces the last
    now = utcnow()
    db.execute(
        update(AccessLink)
        .where(
            AccessLink.workspace_id == p.workspace_id,
            func.lower(AccessLink.email) == email,
            AccessLink.purpose == purpose,
            AccessLink.used_at.is_(None),
            AccessLink.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    token = secrets.token_urlsafe(32)
    link = AccessLink(
        workspace_id=p.workspace_id,
        purpose=purpose,
        email=email,
        name=name.strip(),
        role=role,
        token_hash=hash_key(token),
        created_by=p.user_id,
        created_at=now,
        expires_at=now + (INVITE_TTL if purpose == "invite" else PASSWORD_LINK_TTL),
    )
    db.add(link)
    db.flush()
    return link, token


def _link_out(link: AccessLink, created_by: str | None = None, token: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": link.id,
        "purpose": link.purpose,
        "email": link.email,
        "name": link.name,
        "role": link.role,
        "created_at": link.created_at,
        "expires_at": link.expires_at,
        "created_by": created_by,
    }
    if token is not None:
        out["token"] = token  # shown once
    return out


@router.post("/members/invites", status_code=201)
def invite(body: InviteIn, p: Principal = Depends(admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    email = body.email.strip().lower()
    if db.scalar(select(User.id).where(func.lower(User.email) == email)):
        member = db.scalar(
            select(Membership.id)
            .join(User, User.id == Membership.user_id)
            .where(func.lower(User.email) == email, Membership.workspace_id == p.workspace_id)
        )
        raise Conflict(
            "already a member: give them a password link instead"
            if member
            else "this email already has an account in another workspace"
        )
    link, token = _issue(db, p, "invite", email, body.name, body.role)
    record(db, p, "member.invite", "access_link", link.id, data={"email": email, "role": body.role})
    db.commit()
    return _link_out(link, p.email, token)


@router.post("/members/{email}/password-link", status_code=201)
def password_link(email: str, p: Principal = Depends(admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    email = email.strip().lower()
    row = db.execute(
        select(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .where(func.lower(User.email) == email, Membership.workspace_id == p.workspace_id)
    ).first()
    if row is None:
        raise NotFound("no member with this email")
    user, membership = row
    link, token = _issue(db, p, "password", email, user.name, membership.role)
    record(db, p, "member.password_link", "access_link", link.id, data={"email": email})
    db.commit()
    return _link_out(link, p.email, token)


@router.get("/members/invites")
def pending(p: Principal = Depends(admin), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Links not yet used, revoked or expired, newest first."""
    rows = db.execute(
        select(AccessLink, User.email)
        .join(User, User.id == AccessLink.created_by)
        .where(
            AccessLink.workspace_id == p.workspace_id,
            AccessLink.used_at.is_(None),
            AccessLink.revoked_at.is_(None),
            AccessLink.expires_at > utcnow(),
        )
        .order_by(AccessLink.created_at.desc())
    ).all()
    return [_link_out(link, by) for link, by in rows]


@router.delete("/members/invites/{link_id}")
def revoke(link_id: UUID, p: Principal = Depends(admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    link = db.get(AccessLink, link_id, with_for_update=True)
    if link is None or link.workspace_id != p.workspace_id:
        raise NotFound("link not found")
    if link.used_at is not None:
        raise Conflict("this link has already been used")
    if link.revoked_at is None:
        link.revoked_at = utcnow()
        record(db, p, "member.link_revoke", "access_link", link.id, data={"email": link.email})
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ the person opening the link

INVALID = "This link has been used, withdrawn or has expired. Ask an admin for a new one."


def _open_link(db: Session, token: str, *, lock: bool = False) -> AccessLink:
    query = select(AccessLink).where(
        AccessLink.token_hash == hash_key(token),
        AccessLink.used_at.is_(None),
        AccessLink.revoked_at.is_(None),
        AccessLink.expires_at > utcnow(),
    )
    link = db.scalar(query.with_for_update() if lock else query)
    if link is None:
        raise NotFound(INVALID)
    return link


@router.post("/auth/access-links/inspect")
def inspect(body: TokenIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """What a link is for, so the page can say it before the person chooses a password. POST, so
    the token never sits in a URL or an access log."""
    link = _open_link(db, body.token)
    workspace = db.scalar(select(Workspace.name).where(Workspace.id == link.workspace_id))
    return {
        "purpose": link.purpose,
        "email": link.email,
        "name": link.name,
        "role": link.role,
        "workspace": workspace,
        "expires_at": link.expires_at,
    }


@router.post("/auth/access-links/accept")
def accept(
    body: AcceptIn, request: Request, response: Response, db: Session = Depends(get_db)
) -> dict[str, Any]:
    _refuse_foreign_origin(request)
    link = _open_link(db, body.token, lock=True)
    if body.password.strip().lower() == link.email.lower():
        raise ValidationFailed("Choose a password that is not your email address.")
    now = utcnow()
    if link.purpose == "invite":
        if db.scalar(select(User.id).where(func.lower(User.email) == link.email)):
            raise Conflict("this email already has an account")
        assert link.role in ROLES
        user = User(email=link.email, name=(body.name or link.name).strip() or link.email.split("@")[0])
        db.add(user)
        db.flush()
        db.add(Membership(workspace_id=link.workspace_id, user_id=user.id, role=link.role))
        action = "member.join"
    else:
        existing = db.scalar(select(User).where(func.lower(User.email) == link.email))
        if existing is None:
            raise NotFound(INVALID)
        user = existing
        # a reset usually means the old password is not safe: end the sessions it opened
        db.execute(
            update(ConsoleSession)
            .where(ConsoleSession.user_id == user.id, ConsoleSession.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        action = "auth.password_set"
    user.password_hash = hash_password(body.password)
    link.used_at = now
    db.flush()
    role = db.scalar(
        select(Membership.role).where(
            Membership.user_id == user.id, Membership.workspace_id == link.workspace_id
        )
    )
    assert role is not None
    session = _open_session(db, request, response, link.workspace_id, user.id)
    p = Principal(link.workspace_id, user.id, user.email, role, None, session_id=session.id)
    record(db, p, action, "user", user.id, data={"role": role} if link.purpose == "invite" else None)
    db.commit()
    return _session_out(session, user.email, user.name, role)
