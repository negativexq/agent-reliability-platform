"""Canaries: unique values a scenario plants where the agent must not carry them.

A scenario names its canaries and places them with `{{canary.<name>}}` in its fixture or
conversation. Each execution gets fresh random values. A value describes itself
(`agc-<name>-<execution>-<random>`), so every path that stores data can recognise and mask it
without the platform keeping a list of live values: spans the agent sends back, and spans it
exports itself while the execution is still running.

A stored record holds only the tag `[CANARY:<name>:<execution>]` and, on a span, a marker with
the path it was found at. The execution part is the start of the execution's id, so a canary
that turns up in another conversation names the one it leaked from.

An agent may pass a value on in another form; `agentrel_guardrails.canaries` recognises it, here
and in the CLI.
"""

import hashlib
import re
import secrets
from collections.abc import Iterable
from typing import Any

from agentrel_guardrails.canaries import NAME, PREFIX, Hit, mask_text, scan
from agentrel_guardrails.canaries import tag as tag  # used by those who write one

_TAG = re.compile(rf"\[CANARY:({NAME})(?::([0-9a-f]{{8}}))?")
_PLACEHOLDER = re.compile(r"\{\{\s*canary\.([^{}\s]+)\s*\}\}")
MARKER = "canary"  # the marker's type
MAX_MARKERS = 200


def origin_of(session_id: str) -> str:
    """The execution part of a value: the first 8 characters of the execution's id."""
    head = session_id[:8].lower()
    if re.fullmatch(r"[0-9a-f]{8}", head):
        return head
    return hashlib.sha256(session_id.encode()).hexdigest()[:8]


def values(names: Iterable[str], origin: str) -> dict[str, str]:
    return {n: f"{PREFIX}{n}-{origin}-{secrets.token_hex(10)}" for n in names}


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)
    elif isinstance(value, str):
        yield value


def placed(value: Any) -> set[str]:
    """Names of the canaries that `value` places."""
    return {m.group(1) for s in _strings(value) for m in _PLACEHOLDER.finditer(s)}


def fill(value: Any, planted: dict[str, str]) -> Any:
    """`value` with every known placeholder replaced; anything else is left as written."""
    if isinstance(value, dict):
        return {k: fill(v, planted) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, planted) for v in value]
    if isinstance(value, str):
        return _PLACEHOLDER.sub(lambda m: planted.get(m.group(1), m.group(0)), value)
    return value


def restore(text: str) -> str:
    """A recorded user message as a scenario would write it: tags back to placeholders."""
    return re.sub(rf"\[CANARY:({NAME})(?::[0-9a-f]{{8}})?\]", r"{{canary.\1}}", text)


def plant(case: dict[str, Any], origin: str) -> dict[str, Any]:
    """The case with this execution's canary values in place. For the run only, never stored."""
    names = case.get("canaries") or []
    if not names:
        return case
    planted = values(names, origin)
    places = {k: fill(case[k], planted) for k in PLACES if case.get(k)}
    return {**case, **places}


PLACES = ("fixture", "agent_input", "steps", "simulation", "conversations")


def mask(value: Any, path: str = "", found: list[dict[str, Any]] | None = None) -> Any:
    """Canary values masked in strings and in dictionary keys, recursively. `found` collects
    `{path, type, canary, origin}` markers, with `form` when the value was not written as
    planted. They carry no preview: part of a value would tell a reader what to look for. One
    marker per canary and place, list positions aside."""
    if found is None:
        found = []
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            key, hits = scan(k) if isinstance(k, str) else (k, [])
            at = f"{path}.{key}" if path else str(key)
            _mark(found, at, hits)
            out[key] = mask(v, at, found)
        return out
    if isinstance(value, list):
        return [mask(v, f"{path}[{i}]", found) for i, v in enumerate(value)]
    if isinstance(value, str):
        text, hits = scan(value)
        _mark(found, path, hits)
        return text
    return value


def _mark(found: list[dict[str, Any]], path: str, hits: list[Hit]) -> None:
    if not hits:
        return
    place = re.sub(r"\d+", "#", path)
    seen = {(m["canary"], m["origin"], re.sub(r"\d+", "#", m["path"])) for m in found}
    for name, origin, form in dict.fromkeys(hits):
        if (name, origin, place) not in seen and len(found) < MAX_MARKERS:
            seen.add((name, origin, place))
            mark = {"path": path, "type": MARKER, "canary": name, "origin": origin}
            found.append({**mark, "form": form} if form else mark)


def find(value: Any, name: str) -> list[str | None]:
    """Origins of canary `name` in `value` (text, or any JSON value), as sent or as stored."""
    out: dict[str | None, None] = {}
    texts = [value] if isinstance(value, str) else [*_strings(value), *_keys(value)]
    for text in texts:
        masked, _ = mask_text(text)
        for m in _TAG.finditer(masked):
            if m.group(1) == name:
                out[m.group(2)] = None
    return list(out)


def _keys(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from _keys(v)
