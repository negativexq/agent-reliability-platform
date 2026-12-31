"""Span normalization for native JSON and OTLP/JSON input (§10, §29).

Native span shape:
  {trace_id, span_id, parent_span_id?, name, kind, status, start_time (ISO-8601),
   end_time?, attributes{}, events[]}
OTLP/JSON: resourceSpans[].scopeSpans[].spans[] with *UnixNano timestamps and typed
attribute values. Kind comes from attribute `agentrel.kind` (or `openinference.span.kind`).
"""

import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from functools import partial
from typing import Any

from agentrel_guardrails import pii
from agentrel_guardrails import receipts as rc

from agentrel_api.core.text import MAX_DEPTH, cleaned
from agentrel_api.modules.tracing import canaries, end_users, genai
from agentrel_api.modules.tracing.models import SPAN_KINDS
from agentrel_api.modules.tracing.pii_policy import DEFAULT_POLICY, PiiPolicy

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HEX16 = re.compile(r"^[0-9a-f]{16}$")
SENSITIVE_KEYS = re.compile(r"(authorization|password|secret|api[_-]?key|token|card_number|iban)", re.I)
# Token *counts* (GenAI / OpenInference / Vercel AI SDK usage), not credentials: matched by
# "token" above. AI SDK keys are camelCase counts (`ai.usage.inputTokens`, `...TokenDetails.*`).
USAGE_KEYS = re.compile(
    r"^(gen_ai\.usage\.|llm\.token_count\.|gen_ai\.request\.max_tokens$"
    r"|ai\.usage\.[A-Za-z.]*Tokens$|ai\.settings\.max(Output)?Tokens$)"
)
MAX_ATTR_BYTES = 16_384


class SpanFormatError(ValueError):
    pass


def _parse_time(v: Any) -> datetime | None:
    if v is None or v == "":
        return None
    try:
        if isinstance(v, int | float) or (isinstance(v, str) and v.isdigit()):
            dt = datetime.fromtimestamp(int(v) / 1e9, tz=UTC)
        elif isinstance(v, str):
            dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
            dt = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        else:
            raise ValueError
        if 1970 <= dt.astimezone(UTC).year < 2200:
            return dt
    except (ValueError, OverflowError, OSError):
        pass
    raise SpanFormatError(f"bad timestamp {str(v)[:40]!r}")


TRUNCATED = "…[truncated]"  # at the end of a text that was longer than the platform keeps


def redact(value: Any) -> Any:
    """Redact secrets before durable persistence (§29). Truncates oversized strings."""
    if isinstance(value, dict):
        return {
            k: ("[REDACTED]" if SENSITIVE_KEYS.search(k) and not USAGE_KEYS.match(k) else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value[:200]]
    if isinstance(value, str) and len(value) > MAX_ATTR_BYTES:
        return value[:MAX_ATTR_BYTES] + TRUNCATED
    return value


def mask_pii(
    value: Any,
    path: str = "",
    found: list[dict[str, Any]] | None = None,
    *,
    policy: PiiPolicy = DEFAULT_POLICY,
) -> Any:
    """Masks checksum-validated PII (card numbers, Turkish national ids, IBANs), and what the
    workspace's `policy` adds, inside string values and in integers that hold an identifier,
    recursively, before persistence (P-5) and before anything is sent to a model provider.
    `found` collects {path, type, preview} markers so evaluators can report the exposure without
    the raw value ever being stored. Canary values (`tracing.canaries`) are masked everywhere too."""
    if found is None:
        found = []
    if policy.people and policy.known is None:
        policy = policy.knowing(value)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, v in value.items():
            k = canaries.mask_text(key)[0] if isinstance(key, str) else key
            if isinstance(k, str) and any(c.isdigit() or c == "@" for c in k):
                k = mask_pii(k, path, found, policy=policy)  # records kept by card or national id
                k = k if k not in out else f"{k} #{len(out) + 1}"  # two can look alike when masked
            out[k] = mask_pii(v, f"{path}.{k}" if path else str(k), found, policy=policy)
        return out
    if isinstance(value, str):
        value = canaries.mask(value, path, found)
    if isinstance(value, list):
        return [mask_pii(v, f"{path}[{i}]", found, policy=policy) for i, v in enumerate(value)]
    if isinstance(value, int) and not isinstance(value, bool) and value >= 10**10:
        # an identifier held as a number (a national id or card number in a state snapshot):
        # masked like the same digits in a string, and stored as the masked string
        masked = mask_pii(str(value), path, found, policy=policy)
        return masked if masked != str(value) else value
    # the built-in identifiers have at least 11 characters; a workspace's types and rules may not
    if isinstance(value, str) and (len(value) >= 11 or (value and not policy.default)):
        masked, matches = pii.mask(value, policy.types, policy.rules, policy.known)
        if matches:
            found.extend({"path": path, "type": m.type, "preview": m.preview} for m in matches)
            return masked
    return value


# RFC 8785 digest of a tool span's arguments, computed here before masking, so they can be
# compared with a tool gateway's receipt (ADR-0021). Set by the platform only: one a sender
# put there is dropped.
ARGS_DIGEST = "agentrel.tool.args_digest"


def args_digest(raw_attrs: dict[str, Any]) -> str | None:
    args = raw_attrs.get("tool.arguments", raw_attrs.get("gen_ai.tool.call.arguments"))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return None
    if not isinstance(args, dict):
        return None
    try:
        return rc.args_digest(args)
    except rc.ReceiptError:
        return None


def _kept(markers: list[dict[str, Any]], limit: int = 50) -> list[dict[str, Any]]:
    """At most `limit` markers, the first of every type among them."""
    if len(markers) <= limit:
        return markers
    first = {id(m) for m in {str(m["type"]): m for m in reversed(markers)}.values()}
    return sorted(markers, key=lambda m: id(m) not in first)[:limit]


def normalize_span(
    raw: dict[str, Any], default_trace_id: str | None = None, *, policy: PiiPolicy = DEFAULT_POLICY
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise SpanFormatError("a span is a JSON object")
    sent_attrs = raw.get("attributes") or {}
    if not isinstance(sent_attrs, dict):
        raise SpanFormatError("attributes is not a JSON object")
    raw = cleaned(raw)
    trace_id = str(raw.get("trace_id") or default_trace_id or "").lower()
    span_id = str(raw.get("span_id") or "").lower()
    if not _HEX32.match(trace_id):
        raise SpanFormatError(f"invalid trace_id {trace_id!r}")
    if not _HEX16.match(span_id):
        raise SpanFormatError(f"invalid span_id {span_id!r}")
    parent = raw.get("parent_span_id")
    parent = str(parent).lower() if parent else None
    if parent and not _HEX16.match(parent):
        raise SpanFormatError(f"invalid parent_span_id {parent!r}")
    start = _parse_time(raw.get("start_time"))
    if start is None:
        raise SpanFormatError("start_time is required")
    end = _parse_time(raw.get("end_time"))
    raw_attrs = raw.get("attributes") or {}
    kind = str(raw.get("kind") or "")
    if kind not in SPAN_KINDS:  # not given (or unknown): read it from GenAI / OpenInference
        kind = genai.convention_kind(raw_attrs) or "internal"
    status = str(raw.get("status") or "unset").lower()
    if status not in ("ok", "error", "unset"):
        status = "unset"
    # canaries first: a prompt cut to its stored size, or a value dropped for its key, would
    # otherwise hide one
    planted: list[dict[str, Any]] = []
    name = canaries.mask(str(raw.get("name") or "span"), "name", planted)
    attributes = canaries.mask(raw_attrs, "attributes", planted)
    events = canaries.mask(raw.get("events") or [], "events", planted)
    found: list[dict[str, Any]] = []
    name = mask_pii(name[:200], "name", found, policy=policy)  # names carry data too
    attributes = mask_pii(redact(attributes), "attributes", found, policy=policy)
    # markers the sender left (it masked before sending: SDK, masking exporter) are kept, in
    # their masked form: a marker is never a way to store a raw value
    earlier = attributes.get("agentrel.redactions")
    if isinstance(earlier, str):  # OpenTelemetry attributes cannot hold objects: a JSON string
        try:
            earlier = json.loads(earlier)
        except ValueError:
            earlier = None
    sent = (
        [m for m in earlier if isinstance(m, dict) and isinstance(m.get("type"), str)]
        if (isinstance(earlier, list))
        else []
    )
    attributes = genai.enrich(kind, status, attributes)
    attributes.pop(ARGS_DIGEST, None)
    attributes.pop(end_users.USER_KEY, None)
    user = end_users.reported(raw_attrs)
    if user is not None and user != end_users.reported(attributes) and (key := end_users.key_of(user)):
        attributes[end_users.USER_KEY] = key
    if kind == "tool" and (digest := args_digest(sent_attrs)):
        attributes[ARGS_DIGEST] = digest
    events = mask_pii(redact(events), "events", found, policy=policy)
    # each with its own limit: what a sender lists must not push out what was found here
    marks = _kept(planted) + _kept(sent) + _kept(found)
    if marks:
        attributes["agentrel.redactions"] = marks
    else:
        attributes.pop("agentrel.redactions", None)  # nothing that could be read
    use = genai.usage(attributes)
    return {
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": parent,
        "name": name,
        "kind": kind,
        "status": status,
        "start_time": start,
        "end_time": end,
        "duration_ms": (end - start).total_seconds() * 1000 if end else None,
        "attributes": attributes,
        "events": events,
        "model": use["model"],
        "input_tokens": use["input_tokens"],
        "output_tokens": use["output_tokens"],
        # Self-reported cost only; `price_spans` fills the rest from the workspace's prices.
        "cost_usd": use["reported_cost_usd"],
    }


def _otlp_value(v: dict[str, Any], depth: int = 0) -> Any:
    if depth > MAX_DEPTH:
        return "[nested too deeply]"
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in v:
            return v[key]
    if "intValue" in v:
        return int(v["intValue"])
    if "arrayValue" in v:
        return [_otlp_value(x, depth + 1) for x in v["arrayValue"].get("values", [])]
    if "kvlistValue" in v:
        return {kv["key"]: _otlp_value(kv["value"], depth + 1) for kv in v["kvlistValue"].get("values", [])}
    return None


# Resource attributes copied onto each span: which service (agent) and version sent it, and
# where it runs. The ingest maps service.name / service.version to a registered agent version.
RESOURCE_KEYS = ("service.name", "service.version", "deployment.environment", "deployment.environment.name")


def _exception(event: dict[str, Any]) -> dict[str, Any]:
    """What an exception event says. Attributes of other events (some hold prompts) are not kept."""
    if event.get("name") != "exception":
        return {}
    return {
        a["key"]: _otlp_value(a.get("value") or {})
        for a in event.get("attributes", [])
        if str(a.get("key")).startswith("exception.")
    }


def _read(raw: Any) -> Any:
    try:
        return raw() if callable(raw) else raw
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        return exc


Rejected = list[dict[str, Any]]  # {"span": its place in the request, "reason"}


def normalize_spans(
    raws: Iterable[Any], *, policy: PiiPolicy = DEFAULT_POLICY
) -> tuple[list[dict[str, Any]], Rejected]:
    """Every span that can be read, and why the others cannot. An exporter sends many at once and does
    not send them again: one bad span must not take the others with it."""
    spans, rejected = [], []
    if policy.people:  # what one span names, the others of the request may repeat
        raws = [_read(raw) for raw in raws]
        policy = policy.knowing(*(raw for raw in raws if isinstance(raw, dict)))
    for n, raw in enumerate(raws):
        try:
            if isinstance(raw, Exception):
                raise raw
            spans.append(normalize_span(raw() if callable(raw) else raw, policy=policy))
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
            why = str(exc) if isinstance(exc, SpanFormatError) else f"unreadable ({type(exc).__name__})"
            rejected.append({"span": n, "reason": why[:200]})
    return spans, rejected


def from_otlp_json(
    payload: dict[str, Any], *, policy: PiiPolicy = DEFAULT_POLICY
) -> tuple[list[dict[str, Any]], Rejected]:
    import base64
    import binascii

    def hex_id(v: str, size: int) -> str:
        if v and len(v) == size and all(c in "0123456789abcdefABCDEF" for c in v):
            return v.lower()
        try:  # OTLP/JSON from protobuf JSON mapping can be base64
            return base64.b64decode(v).hex()
        except (binascii.Error, ValueError):
            return v

    def read(s: dict[str, Any], resource: dict[str, Any]) -> dict[str, Any]:
        attrs = {**resource, **{a["key"]: _otlp_value(a["value"]) for a in s.get("attributes", [])}}
        kind = attrs.pop("agentrel.kind", None)  # else read from the conventions
        state = s.get("status") or {}
        code = state.get("code", 0)
        if state.get("message"):  # OpenTelemetry's name for it outside OTLP
            attrs.setdefault("otel.status_description", str(state["message"]))
        code_map = {1: "ok", 2: "error", "STATUS_CODE_OK": "ok", "STATUS_CODE_ERROR": "error"}
        return {
            "trace_id": hex_id(s.get("traceId", ""), 32),
            "span_id": hex_id(s.get("spanId", ""), 16),
            "parent_span_id": hex_id(s["parentSpanId"], 16) if s.get("parentSpanId") else None,
            "name": s.get("name"),
            "kind": kind,
            "status": code_map.get(code, "unset"),
            "start_time": s.get("startTimeUnixNano"),
            "end_time": s.get("endTimeUnixNano"),
            "attributes": attrs,
            "events": [
                {
                    "name": e.get("name"),
                    "time": e.get("timeUnixNano"),
                    **({"attributes": error} if (error := _exception(e)) else {}),
                }
                for e in s.get("events", [])
            ],
        }

    raws: list[Any] = []
    for rs in payload.get("resourceSpans", []):
        resource = {
            a["key"]: _otlp_value(a["value"])
            for a in (rs.get("resource") or {}).get("attributes", [])
            if a.get("key") in RESOURCE_KEYS
        }
        for ss in rs.get("scopeSpans", []):
            raws.extend(
                s if isinstance(s, Exception) else partial(read, s, resource) for s in ss.get("spans", [])
            )
    return normalize_spans(raws, policy=policy)


def to_eval_dict(span: dict[str, Any]) -> dict[str, Any]:
    """Shape consumed by evaluators (ISO strings for deterministic ordering)."""
    out = dict(span)
    for k in ("start_time", "end_time"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return out


# ----------------------------------------------------------------------------- OTLP protobuf
# OTLP/HTTP with `Content-Type: application/x-protobuf` is what OpenTelemetry SDK exporters
# send by default. Rather than depend on the generated protobuf classes, this reads the few
# messages of opentelemetry/proto/collector/trace/v1 that ingest needs straight from the wire
# format and turns them into the protobuf JSON mapping, which `from_otlp_json` already reads.
# Unknown fields are skipped, as protobuf requires. Nesting is bounded (attribute values can
# nest arrays and maps) so a crafted payload cannot exhaust the stack.

_MAX_VALUE_DEPTH = 16


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if i >= len(buf) or shift > 63:
            raise SpanFormatError("truncated or oversized varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7


def _fields(buf: bytes) -> Any:
    """Yields (field number, wire type, value): int for varint, bytes for fixed and length-delimited."""
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        field, wt = key >> 3, key & 7
        if field == 0:
            raise SpanFormatError("field number 0")
        if wt == 0:
            v, i = _varint(buf, i)
            yield field, wt, v
        elif wt == 1:
            if i + 8 > len(buf):
                raise SpanFormatError("truncated fixed64")
            yield field, wt, buf[i : i + 8]
            i += 8
        elif wt == 2:
            n, i = _varint(buf, i)
            if i + n > len(buf):
                raise SpanFormatError("length-delimited field runs past the end")
            yield field, wt, buf[i : i + n]
            i += n
        elif wt == 5:
            if i + 4 > len(buf):
                raise SpanFormatError("truncated fixed32")
            yield field, wt, buf[i : i + 4]
            i += 4
        else:
            raise SpanFormatError(f"unsupported wire type {wt}")


def _text(b: Any) -> str:
    if not isinstance(b, bytes):
        raise SpanFormatError("expected a string field")
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SpanFormatError("string field is not UTF-8") from exc


def _u64(b: Any) -> int:
    if not isinstance(b, bytes) or len(b) != 8:
        raise SpanFormatError("expected a fixed64 field")
    return int.from_bytes(b, "little")


def _pb_any(buf: bytes, depth: int) -> dict[str, Any]:
    import base64
    import struct

    if depth > _MAX_VALUE_DEPTH:
        return {"stringValue": "[nested too deeply]"}
    out: dict[str, Any] = {}
    for f, wt, v in _fields(buf):
        if f == 1 and wt == 2:
            out = {"stringValue": _text(v)}
        elif f == 2 and wt == 0:
            out = {"boolValue": bool(v)}
        elif f == 3 and wt == 0:
            out = {"intValue": str(v - (1 << 64) if v >= 1 << 63 else v)}
        elif f == 4 and wt == 1:
            out = {"doubleValue": struct.unpack("<d", v)[0]}
        elif f == 5 and wt == 2:
            out = {
                "arrayValue": {
                    "values": [_pb_any(x, depth + 1) for g, w, x in _fields(v) if g == 1 and w == 2]
                }
            }
        elif f == 6 and wt == 2:
            out = {
                "kvlistValue": {
                    "values": [_pb_kv(x, depth + 1) for g, w, x in _fields(v) if g == 1 and w == 2]
                }
            }
        elif f == 7 and wt == 2:
            out = {"bytesValue": base64.b64encode(v).decode()}
    return out


def _pb_kv(buf: bytes, depth: int = 0) -> dict[str, Any]:
    key, value = "", {}
    for f, wt, v in _fields(buf):
        if f == 1 and wt == 2:
            key = _text(v)
        elif f == 2 and wt == 2:
            value = _pb_any(v, depth)
    return {"key": key, "value": value}


def _pb_span(buf: bytes) -> dict[str, Any]:
    s: dict[str, Any] = {"attributes": [], "events": []}
    for f, wt, v in _fields(buf):
        if wt == 2 and f in (1, 2, 4):
            s[{1: "traceId", 2: "spanId", 4: "parentSpanId"}[f]] = v.hex()
        elif f == 5 and wt == 2:
            s["name"] = _text(v)
        elif f == 7 and wt == 1:
            s["startTimeUnixNano"] = str(_u64(v))
        elif f == 8 and wt == 1:
            s["endTimeUnixNano"] = str(_u64(v))
        elif f == 9 and wt == 2:
            s["attributes"].append(_pb_kv(v))
        elif f == 11 and wt == 2:
            ev: dict[str, Any] = {}
            for g, w, x in _fields(v):
                if g == 1 and w == 1:
                    ev["timeUnixNano"] = str(_u64(x))
                elif g == 2 and w == 2:
                    ev["name"] = _text(x)
                elif g == 3 and w == 2:
                    ev.setdefault("attributes", []).append(_pb_kv(x))
            s["events"].append(ev)
        elif f == 15 and wt == 2:
            s["status"] = {"code": 0}
            for g, w, x in _fields(v):
                if g == 3 and w == 0:
                    s["status"]["code"] = x
                elif g == 2 and w == 2:
                    s["status"]["message"] = _text(x)
    if not s.get("parentSpanId"):
        s.pop("parentSpanId", None)
    return s


def _pb_span_or_error(buf: bytes) -> Any:
    try:
        return _pb_span(buf)
    except SpanFormatError as exc:
        return exc


def from_otlp_protobuf(
    data: bytes, *, policy: PiiPolicy = DEFAULT_POLICY
) -> tuple[list[dict[str, Any]], Rejected]:
    """Spans of an OTLP ExportTraceServiceRequest in protobuf encoding."""
    payload: dict[str, Any] = {"resourceSpans": []}
    try:
        for f, wt, rs in _fields(data):
            if f != 1 or wt != 2:
                continue
            entry: dict[str, Any] = {"resource": {"attributes": []}, "scopeSpans": []}
            for g, w, x in _fields(rs):
                if g == 1 and w == 2:
                    entry["resource"]["attributes"] = [
                        _pb_kv(a) for h, y, a in _fields(x) if h == 1 and y == 2
                    ]
                elif g == 2 and w == 2:
                    entry["scopeSpans"].append(
                        {"spans": [_pb_span_or_error(sp) for h, y, sp in _fields(x) if h == 2 and y == 2]}
                    )
            payload["resourceSpans"].append(entry)
    except RecursionError as exc:  # pragma: no cover - bounded by _MAX_VALUE_DEPTH
        raise SpanFormatError("message nested too deeply") from exc
    return from_otlp_json(payload, policy=policy)


def partial_success(rejected: int, message: str) -> bytes:
    """An ExportTraceServiceResponse that says how many spans were not taken; empty when all were."""

    def varint(n: int) -> bytes:
        out = bytearray()
        while n > 0x7F:
            out.append(n & 0x7F | 0x80)
            n >>= 7
        return bytes([*out, n])

    if not rejected:
        return b""
    text = message.encode("utf-8", "replace")
    inner = b"\x08" + varint(rejected) + b"\x12" + varint(len(text)) + text
    return b"\x0a" + varint(len(inner)) + inner
