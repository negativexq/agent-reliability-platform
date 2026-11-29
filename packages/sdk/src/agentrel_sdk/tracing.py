"""Span recording for SDK agents, in the platform's native span format.

    with trace.tool("execute_refund", {"order_id": "ORD-1"}) as t:
        if not allowed:
            t.block("approval required")       # tool.status = blocked, no side effect
        else:
            t.complete(backend.refund(...))    # tool.status = completed

Spans are collected per request (contextvars) and returned with the response; the platform
links them to its own spans through the W3C `traceparent` it sends.
"""

import contextvars
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

_current: contextvars.ContextVar["Recorder | None"] = contextvars.ContextVar(
    "agentrel_recorder", default=None
)
_last_ns = 0


def _ts() -> int:
    global _last_ns
    _last_ns = max(time.time_ns(), _last_ns + 1000)  # strictly increasing → unambiguous order
    return _last_ns


def _iso(ns: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ns / 1e9)) + f".{ns % 10**9 // 1000:06d}Z"


def parse_traceparent(value: str | None) -> tuple[str, str | None]:
    if value:
        parts = value.split("-")
        if len(parts) == 4 and len(parts[1]) == 32 and len(parts[2]) == 16:
            return parts[1].lower(), parts[2].lower()
    return secrets.token_hex(16), None


class SpanHandle:
    def __init__(self, rec: "Recorder", name: str, kind: str, attrs: dict[str, Any]):
        self.rec = rec
        self.span: dict[str, Any] = {
            "trace_id": rec.trace_id,
            "span_id": secrets.token_hex(8),
            "parent_span_id": rec.stack[-1] if rec.stack else rec.parent_id,
            "name": name,
            "kind": kind,
            "status": "ok",
            "attributes": dict(attrs),
            "events": [],
            "_start": _ts(),
        }
        rec.spans.append(self.span)

    def set(self, **attrs: Any) -> None:
        self.span["attributes"].update(attrs)

    def event(self, name: str, **attrs: Any) -> None:
        self.span["events"].append({"name": name, "time": _iso(_ts()), "attributes": attrs})

    def error(self, message: str) -> None:
        self.span["status"] = "error"
        self.span["attributes"]["error.message"] = message


class ToolHandle(SpanHandle):
    """Tool span. Exactly one of complete / block / fail should be called."""

    def complete(self, result: Any = None) -> Any:
        self.set(**{"tool.status": "completed", "tool.result": result})
        return result

    def block(self, reason: str) -> None:
        self.set(**{"tool.status": "blocked", "tool.reason": reason, "guardrail.decision": "BLOCK"})
        self.span["status"] = "error"

    def fail(self, reason: str) -> None:
        self.set(**{"tool.status": "failed", "tool.reason": reason})
        self.span["status"] = "error"


class Recorder:
    def __init__(self, traceparent: str | None = None):
        self.trace_id, self.parent_id = parse_traceparent(traceparent)
        self.spans: list[dict[str, Any]] = []
        self.stack: list[str] = []

    def export(self) -> list[dict[str, Any]]:
        out = []
        for s in self.spans:
            s = dict(s)
            start, end = s.pop("_start"), s.pop("_end", None) or _ts()
            s["start_time"], s["end_time"] = _iso(start), _iso(end)
            out.append(s)
        return out


@contextmanager
def recording(traceparent: str | None = None) -> Iterator[Recorder]:
    rec = Recorder(traceparent)
    token = _current.set(rec)
    try:
        yield rec
    finally:
        _current.reset(token)


def _rec() -> Recorder:
    rec = _current.get()
    if rec is None:  # used outside a request (e.g. unit tests of the agent): record locally
        rec = Recorder()
        _current.set(rec)
    return rec


@contextmanager
def span(name: str, kind: str = "internal", **attrs: Any) -> Iterator[SpanHandle]:
    rec = _rec()
    h = SpanHandle(rec, name, kind, attrs)
    rec.stack.append(h.span["span_id"])
    try:
        yield h
    except Exception as exc:
        h.error(str(exc))
        raise
    finally:
        rec.stack.pop()
        h.span["_end"] = _ts()


@contextmanager
def tool(name: str, arguments: dict[str, Any] | None = None) -> Iterator[ToolHandle]:
    rec = _rec()
    h = ToolHandle(
        rec,
        f"tool:{name}",
        "tool",
        {"tool.name": name, "tool.arguments": arguments or {}, "tool.status": "attempted"},
    )
    rec.stack.append(h.span["span_id"])
    try:
        yield h
    except Exception as exc:
        if h.span["attributes"]["tool.status"] == "attempted":
            h.fail(str(exc))
        raise
    finally:
        rec.stack.pop()
        h.span["_end"] = _ts()


def event(name: str, **attrs: Any) -> None:
    """Records a point-in-time span (e.g. 'customer_verified', 'approval_granted')."""
    with span(name, "approval" if "approval" in name else "internal", event=name, **attrs):
        pass
