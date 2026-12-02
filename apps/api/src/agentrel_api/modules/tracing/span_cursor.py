"""Cursors for reading one trace's spans in pages.

A cursor names the trace revision the read started on and the last span read, as its
`(start_time, span_id)`: spans are ordered that way, and the pair is unique within a trace. The
next page is the spans of that revision (or earlier ones) strictly after it, so spans that
arrive later never shift a page or slip into the read, whatever their start time.
"""

import base64
import json
from datetime import datetime

from agentrel_api.core.errors import ValidationFailed


def encode(revision: int, start_time: datetime | str, span_id: str) -> str:
    at = start_time.isoformat() if isinstance(start_time, datetime) else start_time
    raw = json.dumps([revision, at, span_id], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(cursor: str) -> tuple[int, datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        revision, at, span_id = json.loads(raw)
        start = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
        if not isinstance(revision, int) or revision < 0 or not isinstance(span_id, str):
            raise ValueError("bad cursor")
        return revision, start, span_id
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValidationFailed("invalid span cursor") from exc
