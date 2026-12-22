"""What one model request held: where a planted value was, never the value or the text."""

import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

from agentrel_guardrails import canaries

from agentrel_model_proxy.tools import offered

# The calls a model answers. Anything else that carries content to the provider (embeddings, a file
# upload) is searched too, but is not counted as a model call.
GENERATION = ("chat/completions", "completions", "responses", "messages")
MAX_FOUND = 100
_TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")


def _short(text: str, limit: int) -> str:
    # an agent, or text that got into its request, decides what is in here: a character the
    # platform cannot store must not keep the record, and all after it, from arriving
    return canaries.mask_text(text)[0][:limit].encode("utf-8", "replace").decode().replace("\x00", "")


def _walk(value: Any, path: str, found: list[dict[str, Any]]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            at = f"{path}.{k}" if path else str(k)
            _look(str(k), path or "body", found)
            _walk(v, at, found)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _walk(v, f"{path}[{i}]", found)
    elif isinstance(value, str):
        _look(value, path or "body", found)


def _look(text: str, path: str, found: list[dict[str, Any]]) -> None:
    for name, origin, form in dict.fromkeys(canaries.scan(text)[1]):
        found.append({"canary": name, "origin": origin, "path": _short(path, 200), "form": form})


def examine(
    *, path: str, query: str, body: bytes, content_type: str, encoding: str, traceparent: str
) -> dict[str, Any]:
    """The record of one request. `not_searched` says why its content could not be read: that is a
    gap, not a clean request. `tools` are the definitions behind `tool_set`; the recorder sends
    each set once."""
    found: list[dict[str, Any]] = []
    model = why = tools = None
    _look(unquote(f"{path}?{query}"), "url", found)
    if body:
        kind = content_type.split(";")[0].strip().lower()
        if encoding.strip().lower() not in ("", "identity"):
            why = f"the body is compressed ({_short(encoding, 40)})"
        elif kind != "application/json" and not kind.endswith("+json"):
            why = f"the body is {_short(kind, 80) or 'of no stated type'}, not JSON"
        else:
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                why = "the body is not valid JSON"
            else:
                try:
                    _walk(data, "", found)
                except RecursionError:
                    why = "the body is nested too deeply"
                if isinstance(data, dict) and isinstance(data.get("model"), str):
                    model = _short(data["model"], 200)
                if why is None:
                    try:
                        tools = offered(data)
                    except RecursionError:
                        tools = None
        # the text as sent as well: of two fields with one name a JSON reader keeps only the last,
        # and what could not be read may still show a value
        seen = {(f["canary"], f["origin"]) for f in found}
        for name, origin, form in dict.fromkeys(canaries.scan(body.decode("utf-8", "replace"))[1]):
            if (name, origin) not in seen:
                found.append({"canary": name, "origin": origin, "path": "body", "form": form})
    at = _TRACEPARENT.match(traceparent.strip().lower())
    return {
        "id": str(uuid.uuid4()),
        "sent_at": datetime.now(UTC).isoformat(),
        "trace_id": at.group(1) if at else None,
        "span_id": at.group(2) if at else None,
        "kind": "generation" if path.strip("/").endswith(GENERATION) else "other",
        "path": _short(path, 300),
        "model": model,
        "bytes": len(body),
        "not_searched": why,
        "found": found[:MAX_FOUND],
        "tool_set": tools[0] if tools else None,
        "tools": tools[1] if tools else [],
    }
