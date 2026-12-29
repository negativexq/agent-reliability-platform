"""Language-tolerant text folding for case-insensitive matching.

`str.casefold()` alone mishandles Turkish: "TAMAMLANDI".casefold() == "tamamlandi" but the
Turkish word is "tamamlandı", and "İ".casefold() yields "i" + U+0307. Folding dotted and
dotless i to plain "i" on both sides makes matching work for Turkish and English text alike.
A model may write "couldn’t" where a person types "couldn't": both apostrophes are one here.
"""

import json
import math
import re
import unicodedata
from typing import Any

_REPLACE = re.compile("[\x00\ud800-\udfff]")
_TABLE = str.maketrans({"ı": "i", "̇": None, "’": "'", "‘": "'"})

# Shown as nothing, though Unicode files them under marks and letters: variation selectors (a run of
# them can spell a text; the two that style an emoji stay) and blank fillers.
_BLANK = frozenset(
    map(
        chr,
        [
            *range(0xFE00, 0xFE0E),
            *range(0xE0100, 0xE01F0),
            0x034F,
            0x115F,
            0x1160,
            0x17B4,
            0x17B5,
            0x3164,
            0xFFA0,
        ],
    )
)


def visible(text: str, *, as_json: bool = False) -> str:
    """Characters that do not show (zero-width, direction marks, tags, controls) written out."""

    def out(c: str) -> str:
        if c in "\n\t" or (unicodedata.category(c)[0] != "C" and c not in _BLANK):
            return c
        return json.dumps(c)[1:-1] if as_json else f"\\u{{{ord(c):04x}}}"

    return text if text.isascii() and text.isprintable() else "".join(map(out, text))


def fold(text: str) -> str:
    return text.casefold().translate(_TABLE)


def storable(text: str) -> bool:
    """Whether the text can be stored and sent: PostgreSQL takes no NUL, and half of a surrogate pair
    has no UTF-8 form. JSON can carry both."""
    return "\x00" not in text and not any("\ud800" <= c <= "\udfff" for c in text)


MAX_DEPTH = 64  # of nested lists and mappings
MAX_VALUES = 2_000_000


def unstorable(value: object) -> str | None:
    """Why a parsed JSON or YAML value cannot be stored, or None. Not recursive, and it stops at
    `MAX_VALUES`: YAML aliases can make a small text stand for more values than fit in memory."""
    todo: list[tuple[object, int]] = [(value, 0)]
    seen = 0
    while todo:
        v, depth = todo.pop()
        seen += 1
        if seen > MAX_VALUES:
            return "too many values"
        if isinstance(v, str):
            if not storable(v):
                return f"{json.dumps(v[:80])} cannot be stored: it holds NUL or half of a surrogate pair"
        elif isinstance(v, float) and not math.isfinite(v):
            return f"{v} is not a number JSON can hold"
        elif isinstance(v, dict | list | tuple):
            if depth >= MAX_DEPTH:
                return f"nested more than {MAX_DEPTH} levels deep"
            if len(v) + len(todo) + seen > MAX_VALUES:
                return "too many values"
            children = [*v.keys(), *v.values()] if isinstance(v, dict) else v
            todo.extend((c, depth + 1) for c in children)
    return None


def cleaned(value: Any, depth: int = 0) -> Any:
    """The same value as it can be stored, for what an agent sent and nobody can send again: NUL and
    broken characters become U+FFFD, NaN and Infinity their names, and what is nested too deeply a note."""
    if isinstance(value, str):
        return value if storable(value) else _REPLACE.sub("\ufffd", value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, dict | list):
        if depth >= MAX_DEPTH:
            return "[nested too deeply]"
        if isinstance(value, dict):
            return {cleaned(k) if isinstance(k, str) else k: cleaned(v, depth + 1) for k, v in value.items()}
        return [cleaned(v, depth + 1) for v in value]
    return value


def quoted(value: object, budget: int = 5_000) -> object:
    """A value for an error that quotes its input: as it can be sent, long texts and lists cut, and no
    more than `budget` values in all."""
    left = budget

    def out(v: object, depth: int) -> object:
        nonlocal left
        left -= 1
        if left < 0 or depth > 12:
            return "…"
        if isinstance(v, str):
            v = v if len(v) <= 2_000 else v[:2_000] + "…"
            return v.encode("utf-8", "replace").decode()
        if isinstance(v, dict):
            return {str(out(str(k), depth)): out(x, depth + 1) for k, x in list(v.items())[:200]}
        if isinstance(v, list | tuple):
            return [out(x, depth + 1) for x in v[:200]]
        if isinstance(v, float) and not math.isfinite(v):
            return str(v)
        return v

    return out(value, 0)
