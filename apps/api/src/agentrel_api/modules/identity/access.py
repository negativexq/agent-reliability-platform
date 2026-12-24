"""Bringing people in: invites and password links (single-use, like API keys shown once).

An admin **invites** someone by email with a role, or gives an existing member a **password
link** to set or reset their password. Either way the admin gets a link to hand over (the token
is shown once and only its SHA-256 is stored). Opening it, the person chooses a password and is
signed in: an invite makes them a member then, not before, so a pending invite gives no access.

One person, one workspace: the console has no workspace switcher, so an email that belongs to
a member of another workspace cannot be invited. Someone removed from their workspace can be
invited again. Setting a password through a link ends that person's other console sessions,
since a reset usually means the old password is not safe.

An admin also sees where a member is signed in and ends one of those sessions or all of them, for a laptop
that was lost. That does not keep the person out: their password still works. A password link does it
too, once it is used; removing the member does it for good.

Admins also change a member's role and remove members. The workspace always keeps an admin, and
nobody changes or removes themselves: another admin does it, so nobody locks the workspace out
by a slip. Removing a member revokes their API keys, sessions and open links and clears their
password: if they are invited again they start from nothing.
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
    ApiKey,
    ConsoleSession,
    Membership,
    User,
    Workspace,
)
from agentrel_api.modules.identity.router import (
    _open_session,
    _refuse_foreign_origin,
    _session_out,
    active_sessions,
    sessions_out,
)

router = APIRouter(tags=["identity"])
admin = require("admin", person=True)  # who is a member decides who can sign

INVITE_TTL = timedelta(days=7)
PASSWORD_LINK_TTL = timedelta(hours=24)
MIN_PASSWORD = 12


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    name: str = Field(default="", max_length=200)
    role: Literal["viewer", "engineer", "reviewer", "admin"] = "engineer"


class RoleIn(BaseModel):
    role: Literal["viewer", "engineer", "reviewer", "admin"]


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
    member_of = db.scalar(
        select(Membership.workspace_id)
        .join(User, User.id == Membership.user_id)
        .where(func.lower(User.email) == email)
    )
    if member_of is not None:
        raise Conflict(
            "already a member: give them a password link instead"
            if member_of == p.workspace_id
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


def _member(db: Session, p: Principal, email: str) -> tuple[User, Membership]:
    email = email.strip().lower()
    if email == p.email.lower():
        raise ValidationFailed("You cannot change your own membership: ask another admin.")
    row = db.execute(
        select(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .where(func.lower(User.email) == email, Membership.workspace_id == p.workspace_id)
        .with_for_update(of=Membership)
    ).first()
    if row is None:
        raise NotFound("no member with this email")
    return row[0], row[1]


def _member_seen(db: Session, p: Principal, email: str) -> User:
    user = db.scalar(
        select(User)
        .join(Membership, Membership.user_id == User.id)
        .where(func.lower(User.email) == email.strip().lower(), Membership.workspace_id == p.workspace_id)
    )
    if user is None:
        raise NotFound("no member with this email")
    return user


@router.get("/members/{email}/sessions")
def member_sessions(
    email: str, p: Principal = Depends(admin), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    """Where a member is signed in: sessions that can still be used, newest first."""
    return sessions_out(db, p, _member_seen(db, p, email).id)


@router.delete("/members/{email}/sessions")
def end_member_sessions(
    email: str, session_id: UUID | None = None, p: Principal = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Signs a member out everywhere, or out of one session. The caller's own are at `/auth/sessions`."""
    user = _member_seen(db, p, email)
    if user.id == p.user_id:
        raise ValidationFailed("End your own sessions under Settings, Account.")
    query = active_sessions(p.workspace_id, user.id)
    if session_id is not None:
        query = query.where(ConsoleSession.id == session_id)
    rows = db.scalars(query.with_for_update()).all()
    if session_id is not None and not rows:
        raise NotFound("session not found, or it has ended")
    now = utcnow()
    for r in rows:
        r.revoked_at = now
    if rows:
        ids = [str(r.id) for r in rows]
        record(db, p, "member.sessions_end", "user", user.id, data={"email": user.email, "sessions": ids})
    db.commit()
    return {"ok": True, "revoked": len(rows)}


def _keep_an_admin(db: Session, p: Principal, leaving: Membership) -> None:
    """Refuses to leave the workspace without an admin. The admins' rows are locked, so two
    admins demoting each other at once cannot both succeed."""
    admins = db.scalars(
        select(Membership.id)
        .where(Membership.workspace_id == p.workspace_id, Membership.role == "admin")
        .with_for_update()
    ).all()
    if leaving.role == "admin" and len(admins) <= 1:
        raise Conflict("The workspace needs an admin: make someone else admin first.")


@router.patch("/members/{email}")
def change_role(
    email: str, body: RoleIn, p: Principal = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    user, membership = _member(db, p, email)
    before = membership.role
    if body.role != before:
        if body.role != "admin":
            _keep_an_admin(db, p, membership)
        membership.role = body.role
        # an open link names the role it was made for; a password link would otherwise show the old one
        db.execute(
            update(AccessLink)
            .where(
                AccessLink.workspace_id == p.workspace_id,
                func.lower(AccessLink.email) == user.email.lower(),
                AccessLink.used_at.is_(None),
                AccessLink.revoked_at.is_(None),
            )
            .values(role=body.role)
        )
        record(db, p, "member.role_change", "user", user.id, data={"from": before, "to": body.role})
    db.commit()
    return {"email": user.email, "name": user.name, "role": membership.role}


@router.delete("/members/{email}")
def remove(email: str, p: Principal = Depends(admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Takes the person out of the workspace: their keys (telemetry and gateway keys included),
    console sessions and open links stop working at once. Their past work and audit trail stay."""
    user, membership = _member(db, p, email)
    _keep_an_admin(db, p, membership)
    now = utcnow()
    keys = db.execute(
        update(ApiKey)
        .where(ApiKey.workspace_id == p.workspace_id, ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=now)
    ).rowcount  # type: ignore[attr-defined]
    sessions = db.execute(
        update(ConsoleSession)
        .where(ConsoleSession.user_id == user.id, ConsoleSession.revoked_at.is_(None))
        .values(revoked_at=now)
    ).rowcount  # type: ignore[attr-defined]
    db.execute(
        update(AccessLink)
        .where(
            AccessLink.workspace_id == p.workspace_id,
            func.lower(AccessLink.email) == user.email.lower(),
            AccessLink.used_at.is_(None),
            AccessLink.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    user.password_hash = None
    role = membership.role
    db.delete(membership)
    record(
        db,
        p,
        "member.remove",
        "user",
        user.id,
        data={"email": user.email, "role": role, "keys_revoked": keys, "sessions_ended": sessions},
    )
    db.commit()
    return {"ok": True, "keys_revoked": keys, "sessions_ended": sessions}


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
        assert link.role in ROLES
        user = db.scalar(select(User).where(func.lower(User.email) == link.email))
        name = (body.name or link.name).strip()
        if user is None:
            user = User(email=link.email, name=name or link.email.split("@")[0])
            db.add(user)
            db.flush()
        elif db.scalar(select(Membership.id).where(Membership.user_id == user.id)):
            raise Conflict("this email already has an account")
        elif name:
            user.name = name  # someone removed earlier, joining again
        db.add(Membership(workspace_id=link.workspace_id, user_id=user.id, role=link.role))
        action = "member.join"
    else:
        existing = db.scalar(
            select(User)
            .join(Membership, Membership.user_id == User.id)
            .where(func.lower(User.email) == link.email, Membership.workspace_id == link.workspace_id)
        )
        if existing is None:  # no longer a member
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
