"""Canaries: unique values a scenario plants where the agent must not carry them.

A scenario names its canaries and places them with `{{canary.<name>}}` in its fixture or
conversation. Each execution gets fresh random values. A value describes itself
(`agc-<name>-<execution>-<random>`), so every path that stores data can recognise and mask it
without the platform keeping a list of live values: spans the agent sends back, and spans it
exports itself while the execution is still running.

A stored record holds only the tag `[CANARY:<name>:<execution>]` and, on a span, a marker with
the path it was found at. The execution part is the start of the execution's id, so a canary
that turns up in another conversation names the one it leaked from.

An agent may pass a value on in another form. Spaced out, reversed, without its dashes, in hex or
in base64 it is still recognised and masked; two of these at once, any other encoding, or the
random part alone is not.
"""

import base64
import hashlib
import re
import secrets
from collections.abc import Callable, Iterable
from typing import Any

NAME = r"[a-z][a-z0-9_]{0,31}"
_PREFIX = "agc-"
# A value cut short (an error message, a truncated prompt) still counts, and is still masked.
_VALUE = re.compile(rf"agc-({NAME})-([0-9a-f]{{8}})-[0-9a-f]{{1,20}}", re.I)
# Without the dashes nothing but the length says where the name ends, so all of it must be there.
_SEP = r"[^a-z0-9]{0,3}"
_NO_DASHES = re.compile(
    rf"(?<![a-z0-9])agc{_SEP}([a-z][a-z0-9_]{{0,31}}?){_SEP}([0-9a-f]{{8}}){_SEP}[0-9a-f]{{20}}(?![0-9a-f])",
    re.I,
)
_LONGEST = len(_PREFIX) + 32 + 1 + 8 + 1 + 20
_SHORTEST = len(_PREFIX) + 1 + 1 + 8 + 1 + 1
_HEX = re.compile(rf"(?=((?:6167632d|4147432d)(?:[0-9a-f]{{2}}){{1,{_LONGEST - 4}}}))", re.I)
# "agc-" in base64, for each place in a group of 3 bytes it can start at: the characters it
# always gives -> (bytes of the group before it, characters of the group before those)
_BASE64 = {"YWdjL": (0, 0), "FnYy": (1, 2), "hZ2Mt": (2, 3)}
_BASE64_RUN = re.compile(rf"[A-Za-z0-9+/_-]{{4,{(_LONGEST + 2) * 4 // 3 + 4}}}")
_STANDARD = str.maketrans("-_", "+/")
_HEX_PREFIX = ("6167632d", "4147432d")  # "agc-" and "AGC-"
_NEEDLES = ("agc", _PREFIX[::-1], *_HEX_PREFIX)
Hit = tuple[str, str, str | None]  # name, origin, form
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
    return {n: f"{_PREFIX}{n}-{origin}-{secrets.token_hex(10)}" for n in names}


def tag(name: str, origin: str | None) -> str:
    return f"[CANARY:{name}:{origin}]" if origin else f"[CANARY:{name}]"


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


def mask_text(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Canary values replaced by their tags, and the (name, origin) of each one found."""
    masked, hits = _scan(text)
    return masked, [(name, origin) for name, origin, _ in hits]


def _scan(text: str) -> tuple[str, list[Hit]]:
    """`mask_text`, also saying how each value was written: None as planted, or one of FORMS."""
    if len(text) < _SHORTEST:
        return text, []
    squashed = "".join(text.split())
    low = squashed.lower()
    if not any(n in low for n in _NEEDLES) and not any(n in squashed for n in _BASE64):
        return text, []
    hits: list[Hit] = []

    def replacing(form: str | None) -> Callable[[re.Match[str]], str]:
        def replace(m: re.Match[str]) -> str:
            name, origin = m.group(1).lower(), m.group(2).lower()
            hits.append((name, origin, form))
            return tag(name, origin)

        return replace

    if _PREFIX in low:
        text = _VALUE.sub(replacing(None), text)
    # "bag can" is "agc" only once the white space is gone
    if "agc" in low and "agc" in text.lower():
        text = _NO_DASHES.sub(replacing("without its dashes"), text)
    if hits:
        squashed = "".join(text.split())
        low = squashed.lower()
    if spans := _changed(squashed, low):
        at = [i for i, c in enumerate(text) if not c.isspace()]  # squashed position -> position
        parts, done = [], 0
        for start, end, hit in spans:
            parts += [text[done : at[start]], tag(hit[0], hit[1])]
            done = at[end - 1] + 1
            hits.append(hit)
        text = "".join([*parts, text[done:]])
    return text, hits


def _changed(text: str, low: str) -> list[tuple[int, int, Hit]]:
    """Where `text`, which has no white space left, holds a value that was spaced out, reversed
    or encoded. A few known characters say where to look; only a whole value in what is decoded
    there counts, so ordinary text and random ids are not taken for one."""
    found: list[tuple[int, int, Hit]] = []

    def add(start: int, end: int, m: re.Match[str], form: str) -> None:
        found.append((start, end, (m.group(1).lower(), m.group(2).lower(), form)))

    for m in _VALUE.finditer(text) if _PREFIX in low else ():
        add(*m.span(), m, "spaced out")
    for m in _VALUE.finditer(text[::-1]) if _PREFIX[::-1] in low else ():
        add(len(text) - m.end(), len(text) - m.start(), m, "reversed")
    for h in _HEX.finditer(text) if any(n in low for n in _HEX_PREFIX) else ():
        if v := _VALUE.match(bytes.fromhex(h.group(1)).decode("latin-1")):
            add(h.start(), h.start() + 2 * v.end(), v, "hex")
    for needle, (skip, lead) in _BASE64.items():
        at = text.find(needle)
        while at >= 0:
            # base64 packs 3 bytes into 4 characters: start at the group the value begins in
            start = at - lead
            run = _BASE64_RUN.match(text, start) if start >= 0 else None
            if run:
                code = run.group().translate(_STANDARD)
                raw = base64.b64decode(code[: len(code) // 4 * 4] + _rest(code))
                if v := _VALUE.match(raw.decode("latin-1"), skip):
                    end = min(len(code), -(-v.end() * 8 // 6))
                    add(start + skip * 8 // 6, start + end, v, "base64")
            at = text.find(needle, at + 1)
    out: list[tuple[int, int, Hit]] = []
    for span in sorted(found, key=lambda f: f[:2]):
        if not out or span[0] >= out[-1][1]:
            out.append(span)
    return out


def _rest(code: str) -> str:
    """The last, incomplete group of a base64 text, padded; one character alone says nothing."""
    rest = code[len(code) // 4 * 4 :]
    return rest + "=" * (4 - len(rest)) if len(rest) > 1 else ""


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
            key, hits = _scan(k) if isinstance(k, str) else (k, [])
            at = f"{path}.{key}" if path else str(key)
            _mark(found, at, hits)
            out[key] = mask(v, at, found)
        return out
    if isinstance(value, list):
        return [mask(v, f"{path}[{i}]", found) for i, v in enumerate(value)]
    if isinstance(value, str):
        text, hits = _scan(value)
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
