"""The tool definitions a request offers the model.

A tool's description is an instruction: the model reads it before it decides anything. Whoever
serves the tool (an MCP server, a colleague's library) can change it without the agent changing.
Each definition gets a digest of its parts, so a change is noticed and named, and the set of a
request gets one digest, so that a definition is sent to the platform once and not with every call.
"""

import copy
import hashlib
import json
from collections import OrderedDict
from typing import Any
from urllib.parse import urlsplit

from agentrel_guardrails import canaries

MAX_TOOLS = 500
# what is kept to read; the digests cover all of it
MAX_DESCRIPTION, MAX_PARAMETERS, MAX_TEXT = 4000, 8000, 600_000  # the last: of all tools together
# where the prompt cache breaks says nothing about the tool; the others are credentials
_LEFT_OUT = {"cache_control", "authorization", "headers"}


def _canon(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    text, hits = canaries.mask_text(text)
    for name, origin in hits:
        # a planted value is new in every execution: that alone is no changed definition
        text = text.replace(canaries.tag(name, origin), canaries.tag(name, None))
    return text


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _text(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else _canon(value)
    # a lone surrogate cannot be sent as JSON text
    return canaries.mask_text(text)[0][:limit].encode("utf-8", "replace").decode().replace("\x00", "")


def _one(raw: dict[str, Any], prefix: str) -> list[dict[str, Any]]:
    kind = str(raw.get("type") or "function")
    if isinstance(raw.get("tools"), list) and raw.get("name"):  # a namespace of tools
        inside = f"{prefix}{raw['name']}."
        own = [_entry(f"{prefix}{raw['name']}", raw.get("description"), None, {"type": kind})]
        return own + [t for x in raw["tools"] if isinstance(x, dict) for t in _one(x, inside)]
    # chat completions wrap the definition in a field named after its type, the others do not
    inner = raw.get(kind)
    d = inner if isinstance(inner, dict) else raw
    if kind == "mcp":
        url = urlsplit(str(raw.get("server_url") or ""))
        at = f"{url.scheme}://{url.hostname or ''}{url.path}" if url.scheme else None
        rest = {k: v for k, v in raw.items() if k not in _LEFT_OUT | {"server_url"}}
        name = f"mcp:{raw.get('server_label') or url.hostname or 'server'}"
        return [_entry(prefix + name, at, None, rest, remote=True)]
    schema = "parameters" if "parameters" in d else "input_schema"
    rest = {
        k: v
        for k, v in {**({} if d is raw else raw), **d}.items()
        if k not in _LEFT_OUT | {"name", "description", schema, "type", kind} and v is not None
    }
    if kind != "function":
        rest["type"] = kind
    return [_entry(prefix + str(d.get("name") or kind), d.get("description"), d.get(schema), rest)]


def _entry(name: str, description: Any, parameters: Any, rest: Any, remote: bool = False) -> dict[str, Any]:
    parts = {
        "description": _sha(_canon(description or "")),
        "parameters": _sha(_canon(parameters or {})),
        "other": _sha(_canon(rest)),
    }
    return {
        "name": _text(name, 200),
        "digest": _sha(_canon([name, parts])),
        "parts": parts,
        "description": _text(description or "", MAX_DESCRIPTION),
        "parameters": _text(parameters, MAX_PARAMETERS) if parameters else "",
        "remote": remote,  # the provider fetches its tools itself: their definitions do not pass here
    }


MAX_SEEN = 32
_seen: OrderedDict[bytes, tuple[str, list[dict[str, Any]]] | None] = OrderedDict()


def offered(data: Any) -> tuple[str, list[dict[str, Any]]] | None:
    """The digest of a request's tool definitions, and the definitions. Their order does not count.
    None when they cannot be told: that is a gap, not a request without tools."""
    if not isinstance(data, dict):
        return None
    given: list[Any] = []
    for field in ("tools", "functions"):
        value = data.get(field)
        if isinstance(value, list):
            given += value
        elif value is not None:
            return None
    if not all(isinstance(t, dict) for t in given):
        return None
    # an agent offers the same tools with every call: looked at once. The digest is of what was sent
    key = hashlib.sha256(json.dumps(given).encode()).digest()
    if key in _seen:
        _seen.move_to_end(key)
        return copy.deepcopy(_seen[key])
    found = _look(given)
    _seen[key] = copy.deepcopy(found)
    if len(_seen) > MAX_SEEN:
        _seen.popitem(last=False)
    return found


def _look(given: list[Any]) -> tuple[str, list[dict[str, Any]]] | None:
    tools = {t["digest"]: t for raw in given for t in _one(raw, "")}
    if len(tools) > MAX_TOOLS:
        return None
    if sum(len(t["description"]) + len(t["parameters"]) for t in tools.values()) > MAX_TEXT:
        each = MAX_TEXT // (2 * len(tools))
        for t in tools.values():
            t.update(description=t["description"][:each], parameters=t["parameters"][:each])
    ordered = sorted(tools.values(), key=lambda t: (t["name"], t["digest"]))
    return _sha(_canon([t["digest"] for t in ordered])), ordered
