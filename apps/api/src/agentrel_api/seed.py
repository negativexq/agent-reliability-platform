"""Idempotent identity bootstrap: `python -m agentrel_api.seed [create-key EMAIL ROLE]`.

Creates the `demo` workspace with an admin and a reviewer. API keys are taken from
AGENTREL_BOOTSTRAP_ADMIN_KEY / AGENTREL_BOOTSTRAP_REVIEWER_KEY when set (development only),
otherwise generated and printed once. Keys are stored only as hashes.
AGENTREL_BOOTSTRAP_ADMIN_PASSWORD, when set, becomes the admin's console sign-in password.
"""

import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import generate_key, hash_key
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope
from agentrel_api.core.passwords import hash_password, verify_password
from agentrel_api.modules.identity.models import ApiKey, Membership, User, Workspace


def ensure_workspace(db: Session, slug: str = "demo") -> Workspace:
    ws = db.scalar(select(Workspace).where(Workspace.slug == slug))
    if ws is None:
        ws = Workspace(slug=slug, name=slug.title())
        db.add(ws)
        db.flush()
    return ws


def ensure_member(db: Session, ws: Workspace, email: str, role: str) -> User:
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, name=email.split("@")[0])
        db.add(user)
        db.flush()
    m = db.scalar(select(Membership).where(Membership.workspace_id == ws.id, Membership.user_id == user.id))
    if m is None:
        db.add(Membership(workspace_id=ws.id, user_id=user.id, role=role))
    else:
        m.role = role
    return user


def ensure_key(db: Session, ws: Workspace, user: User, name: str, raw: str | None) -> str | None:
    if raw:
        if db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(raw))) is None:
            db.add(
                ApiKey(
                    workspace_id=ws.id,
                    user_id=user.id,
                    name=name,
                    prefix=raw[:11],
                    key_hash=hash_key(raw),
                    scopes=["*"],
                )
            )
        return None
    existing = db.scalar(
        select(ApiKey).where(ApiKey.user_id == user.id, ApiKey.name == name, ApiKey.revoked_at.is_(None))
    )
    if existing:
        return None
    raw = generate_key()
    db.add(
        ApiKey(
            workspace_id=ws.id,
            user_id=user.id,
            name=name,
            prefix=raw[:11],
            key_hash=hash_key(raw),
            scopes=["*"],
        )
    )
    return raw


def seed() -> None:
    s = get_settings()
    with session_scope() as db:
        ws = ensure_workspace(db)
        admin = ensure_member(db, ws, "admin@agentrel.local", "admin")
        rev = ensure_member(db, ws, "reviewer@agentrel.local", "reviewer")
        pw = s.bootstrap_admin_password
        if pw and not verify_password(pw, admin.password_hash):
            admin.password_hash = hash_password(pw)
        for user, name, raw in (
            (admin, "bootstrap-admin", s.bootstrap_admin_key),
            (rev, "bootstrap-reviewer", s.bootstrap_reviewer_key),
        ):
            new = ensure_key(db, ws, user, name, raw)
            if new:
                print(f"created API key for {user.email}: {new}  (shown once)")
    print("seed complete: workspace 'demo'")


def create_key(email: str, role: str, workspace: str = "demo") -> None:
    with session_scope() as db:
        ws = ensure_workspace(db, workspace)
        user = ensure_member(db, ws, email, role)
        raw = generate_key()
        db.add(
            ApiKey(
                workspace_id=ws.id,
                user_id=user.id,
                name=f"cli-{role}",
                prefix=raw[:11],
                key_hash=hash_key(raw),
                scopes=["*"],
            )
        )
    print(raw)


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "create-key":
        create_key(sys.argv[2], sys.argv[3], *(sys.argv[4:5]))
    else:
        seed()
