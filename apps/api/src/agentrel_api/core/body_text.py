"""What no field of any request may hold: text PostgreSQL cannot store, numbers JSON has no form for.

Checked once for the whole API and not per field: a field somebody forgets would answer 500. The
endpoints that take telemetry clean it instead (`tracing.normalize`), because a trace that is refused
is evidence lost."""

import json

from fastapi import Request

from agentrel_api.core.errors import ValidationFailed
from agentrel_api.core.text import MAX_DEPTH, storable, unstorable

CLEANED = ("/api/v1/traces/ingest", "/api/v1/traces/otlp", "/api/v1/otlp/v1/traces")
_SIGNS = (b"\\u0000", b"\\ud", b"\\uD", b"NaN", b"Infinity")


async def storable_request(request: Request) -> None:
    if b"%00" in request.scope.get("query_string", b"") or not storable(request.scope.get("path", "")):
        raise ValidationFailed("the address holds a NUL character")
    if request.url.path in CLEANED or not request.headers.get("content-type", "").startswith(
        "application/json"
    ):
        return
    raw = await request.body()  # already read to parse it
    if not any(s in raw for s in _SIGNS) and raw.count(b"[") + raw.count(b"{") <= MAX_DEPTH:
        return
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return  # the endpoint's own parsing says what is wrong
    if why := unstorable(data):
        raise ValidationFailed(why)
