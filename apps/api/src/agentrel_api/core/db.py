from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, create_engine
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from agentrel_api.core.config import get_settings


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class IdMixin:
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)


class CreatedMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


@lru_cache
def get_engine(url: str | None = None) -> Engine:
    return create_engine(url or get_settings().database_url, pool_pre_ping=True, pool_size=10)


@lru_cache
def _sessionmaker(url: str | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(url), expire_on_commit=False)


def new_session() -> Session:
    return _sessionmaker()()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Short transaction: commit on success, rollback on error."""
    s = new_session()
    try:
        yield s
        s.commit()
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


# PostgreSQL takes at most 65,535 parameters in one statement.
_MAX_PARAMETERS = 60_000


def insert_new(db: Session, table: type[Base], rows: list[dict[str, Any]], unique: list[str]) -> None:
    """Inserts the rows, however many, leaving out those whose `unique` columns are already there."""
    size = _MAX_PARAMETERS // max((len(r) + len(table.__table__.columns) for r in rows), default=1)
    for i in range(0, len(rows), size):
        db.execute(insert(table).values(rows[i : i + size]).on_conflict_do_nothing(index_elements=unique))


async def get_db() -> AsyncIterator[Session]:
    """FastAPI dependency. Routers commit explicitly through services.

    Async on purpose, although the session is synchronous: FastAPI runs a sync generator's
    teardown in the same thread pool as the handlers. Under load every pool thread can be busy
    waiting for a database connection while the requests that hold the connections wait for a
    thread to close their session, and nothing moves until the pool's checkout timeout fires. As
    an async generator the session is closed on the event loop, so its connection always goes
    back to the pool as soon as the request is done.
    """
    s = new_session()
    try:
        yield s
    finally:
        s.close()
