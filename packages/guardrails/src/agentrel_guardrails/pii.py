"""Deterministic PII detection (§20, §21).

Detectors are regular expressions plus checksum validation where the format has one (card
numbers: Luhn; Turkish national id: TCKN check digits; IBAN: ISO 13616 mod-97). Checksum
validated detectors are *high confidence*; email and phone are pattern-only.

Digits inside an identifier (a UUID, or a hex token such as a digest or a trace id) are never
taken for a card, national id or phone number: ids must survive masking and still parse.

This is not a replacement for a full PII/NER service (e.g. Microsoft Presidio): names,
addresses and free-form identifiers are not detected.
"""

import bisect
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

PII_TYPES = ("credit_card", "tr_national_id", "iban", "email", "phone")
HIGH_CONFIDENCE = frozenset({"credit_card", "tr_national_id", "iban"})

_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
_TCKN = re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}\b")
_PHONE = re.compile(r"(?<!\d)(?:\+90[ -]?|0)?5\d{2}[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?!\d)")
MAX_SCAN_CHARS = 200_000
# identifiers whose digits are not personal data: UUIDs, and hex tokens of 16 or more characters
# with at least one letter (digests, trace and span ids); an all-digit token is left to the
# detectors, since a card number is one
_IDENTIFIER = re.compile(
    r"(?<![0-9A-Za-z])(?:[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
    r"|(?=[0-9A-Fa-f]*[A-Fa-f])[0-9A-Fa-f]{16,})(?![0-9A-Za-z])"
)


class _Match(Protocol):
    def start(self, group: int = 0, /) -> int: ...
    def end(self, group: int = 0, /) -> int: ...
    def group(self, group: Literal[0] = 0, /) -> str: ...


class Finder(Protocol):
    """A compiled pattern (`re` or RE2): what a custom rule needs."""

    def finditer(self, text: str) -> Iterable[_Match]: ...


@dataclass(frozen=True)
class PiiMatch:
    type: str
    start: int
    end: int
    preview: str  # masked, safe to store as evidence

    def as_dict(self) -> dict[str, object]:
        return {"type": self.type, "start": self.start, "end": self.end, "preview": self.preview}


def luhn_valid(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def tckn_valid(s: str) -> bool:
    if len(s) != 11 or not s.isdigit() or s[0] == "0":
        return False
    d = [int(c) for c in s]
    if ((sum(d[0:9:2]) * 7) - sum(d[1:8:2])) % 10 != d[9]:
        return False
    return sum(d[:10]) % 10 == d[10]


def iban_valid(s: str) -> bool:
    s = s.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    moved = s[4:] + s[:4]
    num = "".join(str(int(c, 36)) for c in moved)
    return int(num) % 97 == 1


def _preview(kind: str, raw: str) -> str:
    digits = re.sub(r"[^0-9A-Za-z]", "", raw)
    if kind in ("credit_card", "iban"):
        return "*" * max(0, len(digits) - 4) + digits[-4:]
    if kind == "email":
        local, _, domain = raw.partition("@")
        return (local[:1] + "***@" + domain) if local else "***"
    if kind == "phone":
        return "*" * max(0, len(digits) - 2) + digits[-2:]
    return "*" * len(digits)


def detect(
    text: str, types: Sequence[str] | None = None, extra: Sequence[tuple[str, Finder]] = ()
) -> list[PiiMatch]:
    """All PII matches in `text` (non-overlapping, ordered by position). `extra` adds custom
    rules, `(name, compiled pattern)`, checked after the built-in types; a custom match's
    preview is its tag, `[NAME]`, since its format says nothing about what may be shown."""
    if not text:
        return []
    text = text[:MAX_SCAN_CHARS]
    wanted = set(types or PII_TYPES)
    found: list[PiiMatch] = []
    ids = [(m.start(), m.end()) for m in _IDENTIFIER.finditer(text)]  # in order, not overlapping
    id_starts = [start for start, _ in ids]

    def in_identifier(start: int, end: int) -> bool:
        i = bisect.bisect_left(id_starts, end) - 1  # the last identifier starting before `end`
        return i >= 0 and ids[i][1] > start

    def add(kind: str, m: _Match, preview: str | None = None) -> None:
        if m.end() <= m.start() or any(not (m.end() <= f.start or m.start() >= f.end) for f in found):
            return
        if preview is None and in_identifier(m.start(), m.end()):
            return  # digits inside an identifier (a workspace's own rules match as written)
        found.append(PiiMatch(kind, m.start(), m.end(), preview or _preview(kind, m.group(0))))

    if "iban" in wanted:
        for m in _IBAN.finditer(text):
            if iban_valid(m.group(0)):
                add("iban", m)
    if "credit_card" in wanted:
        for m in _CARD.finditer(text):
            digits = re.sub(r"\D", "", m.group(0))
            if 13 <= len(digits) <= 19 and luhn_valid(digits):
                add("credit_card", m)
    if "tr_national_id" in wanted:
        for m in _TCKN.finditer(text):
            if tckn_valid(m.group(0)):
                add("tr_national_id", m)
    if "email" in wanted:
        for m in _EMAIL.finditer(text):
            add("email", m)
    if "phone" in wanted:
        for m in _PHONE.finditer(text):
            add("phone", m)
    for name, finder in extra:
        for found_match in finder.finditer(text):
            add(name, found_match, f"[{name.upper()}]")
    return sorted(found, key=lambda f: f.start)


def mask(
    text: str, types: Sequence[str] | None = None, extra: Sequence[tuple[str, Finder]] = ()
) -> tuple[str, list[PiiMatch]]:
    """Replaces every detected value with its masked preview. Returns (masked text, matches)."""
    matches = detect(text, types, extra)
    if not matches:
        return text, []
    out, pos = [], 0
    for m in matches:
        out.append(text[pos : m.start])
        out.append(m.preview if m.type in ("credit_card", "iban") else f"[{m.type.upper()}]")
        pos = m.end
    out.append(text[pos:])
    return "".join(out), matches
