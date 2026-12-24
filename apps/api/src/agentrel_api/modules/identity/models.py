from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin

ROLES = ("viewer", "engineer", "reviewer", "admin")


class Workspace(IdMixin, CreatedMixin, Base):
    __tablename__ = "workspaces"
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    # what is masked on top of the built-in identifiers (tracing/pii_policy.py): {types, rules}
    pii_policy: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    # days production traces are kept (tracing/retention.py); NULL: until deleted
    trace_retention_days: Mapped[int | None] = mapped_column(Integer)
    # days results of online checks are kept (monitoring/retention.py); NULL: for good
    check_retention_days: Mapped[int | None] = mapped_column(Integer)


class User(IdMixin, CreatedMixin, Base):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    # scrypt hash for console sign-in (core/passwords.py); NULL: the user signs in with API keys only.
    password_hash: Mapped[str | None] = mapped_column(String(255))


class Membership(IdMixin, CreatedMixin, Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id"),
        CheckConstraint(f"role IN {ROLES}", name="role_valid"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(20))


class ApiKey(IdMixin, CreatedMixin, Base):
    __tablename__ = "api_keys"
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[list[str]] = mapped_column(JSONB, default=list)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # NULL: until revoked
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConsoleSession(IdMixin, CreatedMixin, Base):
    """A signed-in console (ADR-0026). The browser holds the token in an HttpOnly cookie; only its
    SHA-256 is stored. Ends at `expires_at`, after the idle timeout, or when revoked."""

    __tablename__ = "console_sessions"
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # set when the session was opened with an API key: revoking the key ends the session
    api_key_id: Mapped[UUID | None] = mapped_column(ForeignKey("api_keys.id", ondelete="CASCADE"))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # the browser's User-Agent at sign-in, so a person can tell their sessions apart; no IP address
    user_agent: Mapped[str | None] = mapped_column(String(300))


class SignInFailures(Base):
    """Failed sign-ins of one email or one address in the current window (identity/throttle.py)."""

    __tablename__ = "sign_in_failures"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)  # a hash: neither is kept in clear
    failures: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AccessLink(IdMixin, CreatedMixin, Base):
    """A single-use link an admin hands to a person: an **invite** to join the workspace with a
    role, or a **password** link for an existing member to set or reset their password. Only the
    token's SHA-256 is stored; the plaintext is shown to the admin once."""

    __tablename__ = "access_links"
    __table_args__ = (CheckConstraint("purpose IN ('invite', 'password')", name="purpose_valid"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(20))
    email: Mapped[str] = mapped_column(String(320))
    name: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(20))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
