"""Keyset (cursor) pagination for list endpoints.

Lists are ordered newest first by a timestamp with the row id as tie-breaker. The cursor is an
opaque token holding the last row's (timestamp, id); the next page is everything strictly
older. Unlike OFFSET, a page costs the same however deep it is, and rows added meanwhile do
not shift later pages.

Every paginated list answers `{"items": [...], "next_cursor": str | null}`; `next_cursor` is
null on the last page.
"""

import base64
import json
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, tuple_
from sqlalchemy.orm import Session

from agentrel_api.core.errors import ValidationFailed

MAX_LIMIT = 500


def encode_cursor(ts: datetime, row_id: Any) -> str:
    raw = json.dumps([ts.isoformat(), str(row_id)], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        ts, row_id = json.loads(raw)
        return datetime.fromisoformat(ts), UUID(row_id)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValidationFailed("invalid cursor") from exc


def keyset(q: Select[Any], ts_col: Any, id_col: Any, cursor: str | None) -> Select[Any]:
    """Newest first; with a cursor, only rows strictly older than it."""
    if cursor:
        ts, row_id = decode_cursor(cursor)
        q = q.where(tuple_(ts_col, id_col) < tuple_(ts, row_id))
    return q.order_by(ts_col.desc(), id_col.desc())


def page(
    db: Session,
    q: Any,
    ts_col: Any,
    id_col: Any,
    cursor: str | None,
    limit: int,
    *,
    scalars: bool = True,
    key: Callable[[Any], tuple[datetime, Any]] | None = None,
) -> tuple[Sequence[Any], str | None]:
    """One page of `q` and the cursor of the next one (None on the last page)."""
    limit = max(1, min(limit, MAX_LIMIT))
    stmt = keyset(q, ts_col, id_col, cursor).limit(limit + 1)
    rows: Sequence[Any] = db.scalars(stmt).all() if scalars else db.execute(stmt).all()
    if len(rows) <= limit:
        return rows, None
    rows = rows[:limit]
    ts, row_id = key(rows[-1]) if key else (rows[-1].created_at, rows[-1].id)
    return rows, encode_cursor(ts, row_id)
