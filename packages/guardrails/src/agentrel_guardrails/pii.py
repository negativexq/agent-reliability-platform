"""Deterministic PII detection (§20, §21).

Detectors are regular expressions plus checksum validation where the format has one (card
numbers: Luhn; Turkish national id: TCKN check digits; IBAN: ISO 13616 mod-97). Checksum
validated detectors are *high confidence*; email and phone are pattern-only.

Digits inside an identifier (a UUID, or a hex token such as a digest or a trace id) are never
taken for a card, national id or phone number: ids must survive masking and still parse.

Names and addresses (`people.py`) are found on request, where the data says that they are such. This is
not a replacement for a full PII/NER service (e.g. Microsoft Presidio).
"""

import bisect
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from agentrel_guardrails import people
from agentrel_guardrails.people import PEOPLE_TYPES

PII_TYPES = ("credit_card", "tr_national_id", "iban", "email", "phone")
HIGH_CONFIDENCE = frozenset({"credit_card", "tr_national_id", "iban"})
ALL_TYPES = (*PII_TYPES, *PEOPLE_TYPES)  # the last two only where somebody asks for them by name

# What people put between groups of digits: spaces (also the ones that do not break), dots, dashes.
_GAP = r"[ \t\u00a0\u2007\u202f._\u2013-]"
_CARD = re.compile(r"(?<!\d)(?<!\d-)(?:\d[ \u00a0-]?){12,18}\d(?!-?\d)")
# As printed on the card, with any gap. Only first digits that card networks use: a looser form meets
# more numbers that are something else.
_CARD_GROUPS = re.compile(
    rf"(?<!\d)[2-69]\d{{3}}{_GAP}{{1,3}}"
    rf"(?:\d{{4}}{_GAP}{{1,3}}\d{{4}}{_GAP}{{1,3}}\d{{4}}|\d{{6}}{_GAP}{{1,3}}\d{{5}})(?!\d)"
)
_TCKN = re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)")
_TCKN_GROUPS = re.compile(r"(?<!\d)(?<!\d[ .-])[1-9]\d{2}(?:[ \u00a0.-]\d{3}){2}[ \u00a0.-]\d{2}(?![ .-]?\d)")
_IBAN_HEAD = re.compile(r"(?<![0-9A-Za-z])[A-Za-z]{2}\d{2}")
# How long an IBAN of each country is (ISO 13616 registry), so what follows it is not taken for a part.
_IBAN_LENGTHS = {
    15: "NO",
    16: "BE",
    18: "DK FI FO GL NL SD",
    19: "MK SI",
    20: "AT BA EE KZ LT LU XK",
    21: "CH HR LI LV",
    22: "BG BH CR DE GB GE IE ME RS VA",
    23: "AE GI IL IQ TL",
    24: "AD CZ ES MD PK RO SA SE SK TN VG",
    25: "LY PT ST",
    26: "IS TR",
    27: "FR GR IT MC MR SM",
    28: "AL AZ BY CY DO GT HU LB PL SV",
    29: "BR EG PS QA UA",
    30: "JO KW MU",
    31: "MT SC",
    32: "LC",
}
_IBAN_REST = {  # by country: everything after the check digits
    country: re.compile(rf"(?:{_GAP}{{0,2}}[0-9A-Za-z]){{{length - 4}}}(?![0-9A-Za-z])")
    for length, countries in _IBAN_LENGTHS.items()
    for country in countries.split()
}
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}\b")
_PHONE = re.compile(r"(?<!\d)(?:\+90[ -]?|0)?5\d{2}[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?!\d)")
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
    s = re.sub(r"[^0-9A-Za-z]", "", s).upper()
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
    text: str,
    types: Sequence[str] | None = None,
    extra: Sequence[tuple[str, Finder]] = (),
    known: people.Known | None = None,
) -> list[PiiMatch]:
    """All PII matches in `text` (non-overlapping, ordered by position). `extra` adds custom
    rules, `(name, compiled pattern)`, checked after the built-in types; a custom match's
    preview is its tag, `[NAME]`, since its format says nothing about what may be shown. `known`
    holds the names and addresses that the rest of the payload gave away (`people.learn`)."""
    if not text:
        return []
    wanted = set(types or PII_TYPES)
    found: list[PiiMatch] = []  # in order, not overlapping
    ids = [(m.start(), m.end()) for m in _IDENTIFIER.finditer(text)]  # in order, not overlapping
    id_starts = [start for start, _ in ids]

    def in_identifier(start: int, end: int) -> bool:
        i = bisect.bisect_left(id_starts, end) - 1  # the last identifier starting before `end`
        return i >= 0 and ids[i][1] > start

    def add(kind: str, start: int, end: int, preview: str | None = None) -> None:
        if end <= start:
            return
        i = bisect.bisect_left(found, end, key=lambda f: f.start)
        if i and found[i - 1].end > start:
            return  # overlaps what was found first
        if preview is None and in_identifier(start, end):
            return  # digits inside an identifier (a workspace's own rules match as written)
        found.insert(i, PiiMatch(kind, start, end, preview or _preview(kind, text[start:end])))

    if "iban" in wanted:
        for m in _IBAN_HEAD.finditer(text):
            rest = _IBAN_REST.get(m.group(0)[:2].upper())
            whole = rest.match(text, m.end()) if rest else None
            # words can add up to the length and the checksum, but not to an account number
            if not whole or sum(c.isdigit() for c in whole.group(0)) < 5:
                continue
            if iban_valid(text[m.start() : whole.end()]):
                add("iban", m.start(), whole.end())
    if "credit_card" in wanted:
        for pattern in (_CARD, _CARD_GROUPS):
            for m in pattern.finditer(text):
                if luhn_valid(re.sub(r"\D", "", m.group(0))):
                    add("credit_card", m.start(), m.end())
    if "tr_national_id" in wanted:
        for pattern in (_TCKN, _TCKN_GROUPS):
            for m in pattern.finditer(text):
                if tckn_valid(re.sub(r"\D", "", m.group(0))):
                    add("tr_national_id", m.start(), m.end())
    if "email" in wanted:
        for m in _EMAIL.finditer(text):
            add("email", m.start(), m.end())
    if "phone" in wanted:
        for m in _PHONE.finditer(text):
            add("phone", m.start(), m.end())
    if wanted & set(PEOPLE_TYPES):
        for kind, start, end in people.find(text, known):
            if kind in wanted:
                add(kind, start, end, f"[{kind.upper()}]")
    for name, finder in extra:
        for custom in finder.finditer(text):
            add(name, custom.start(), custom.end(), f"[{name.upper()}]")
    return found


def mask(
    text: str,
    types: Sequence[str] | None = None,
    extra: Sequence[tuple[str, Finder]] = (),
    known: people.Known | None = None,
) -> tuple[str, list[PiiMatch]]:
    """Replaces every detected value with its masked preview. Returns (masked text, matches)."""
    matches = detect(text, types, extra, known)
    if not matches:
        return text, []
    out, pos = [], 0
    for m in matches:
        out.append(text[pos : m.start])
        out.append(m.preview if m.type in ("credit_card", "iban") else f"[{m.type.upper()}]")
        pos = m.end
    out.append(text[pos:])
    return "".join(out), matches
