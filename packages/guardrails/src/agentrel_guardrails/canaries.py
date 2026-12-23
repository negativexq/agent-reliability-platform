"""Finds canaries in text: the random values a test scenario plants (docs/guides/scenario-yaml.md).

A value describes itself (`agc-<name>-<execution>-<random>`), so it is recognised without a list
of live values: in what the platform stores, and in files the platform never sees, such as an
agent's logs (`agentrel canary scan`). Spaced out, reversed, without its dashes, in hex or in
base64 it is still recognised; two of these at once, any other encoding, or the random part alone
is not.
"""

import base64
import re
import secrets
from collections.abc import Callable

NAME = r"[a-z][a-z0-9_]{0,31}"
PREFIX = "agc-"
# A value cut short (an error message, a truncated prompt) still counts, and is still masked.
_VALUE = re.compile(rf"agc-({NAME})-([0-9a-f]{{8}})-[0-9a-f]{{1,20}}", re.I)
# Without the dashes nothing but the length says where the name ends, so all of it must be there.
_SEP = r"[^a-z0-9]{0,3}"
_NO_DASHES = re.compile(
    rf"(?<![a-z0-9])agc{_SEP}([a-z][a-z0-9_]{{0,31}}?){_SEP}([0-9a-f]{{8}}){_SEP}[0-9a-f]{{20}}(?![0-9a-f])",
    re.I,
)
_LONGEST = len(PREFIX) + 32 + 1 + 8 + 1 + 20
_SHORTEST = len(PREFIX) + 1 + 1 + 8 + 1 + 1
_HEX = re.compile(rf"(?=((?:6167632d|4147432d)(?:[0-9a-f]{{2}}){{1,{_LONGEST - 4}}}))", re.I)
# "agc-" in base64, for each place in a group of 3 bytes it can start at: the characters it
# always gives -> (bytes of the group before it, characters of the group before those)
_BASE64 = {"YWdjL": (0, 0), "FnYy": (1, 2), "hZ2Mt": (2, 3)}
_BASE64_RUN = re.compile(rf"[A-Za-z0-9+/_-]{{4,{(_LONGEST + 2) * 4 // 3 + 4}}}")
_STANDARD = str.maketrans("-_", "+/")
_HEX_PREFIX = ("6167632d", "4147432d")  # "agc-" and "AGC-"
_NEEDLES = ("agc", PREFIX[::-1], *_HEX_PREFIX)
Hit = tuple[str, str, str | None]  # name, origin, form


def new_value(name: str, origin: str) -> str:
    """A new value to plant. `origin` says whose it is: 8 hex digits."""
    return f"{PREFIX}{name}-{origin}-{secrets.token_hex(10)}"


def tag(name: str, origin: str | None) -> str:
    return f"[CANARY:{name}:{origin}]" if origin else f"[CANARY:{name}]"


def mask_text(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Canary values replaced by their tags, and the (name, origin) of each one found."""
    masked, hits = scan(text)
    return masked, [(name, origin) for name, origin, _ in hits]


def scan(text: str) -> tuple[str, list[Hit]]:
    """`mask_text`, also saying how each value was written: None as planted, else in words."""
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

    if PREFIX in low:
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

    for m in _VALUE.finditer(text) if PREFIX in low else ():
        add(*m.span(), m, "spaced out")
    for m in _VALUE.finditer(text[::-1]) if PREFIX[::-1] in low else ():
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
