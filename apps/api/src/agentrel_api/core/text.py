"""Language-tolerant text folding for case-insensitive matching.

`str.casefold()` alone mishandles Turkish: "TAMAMLANDI".casefold() == "tamamlandi" but the
Turkish word is "tamamlandı", and "İ".casefold() yields "i" + U+0307. Folding dotted and
dotless i to plain "i" on both sides makes matching work for Turkish and English text alike.
"""

import json
import unicodedata

_TABLE = str.maketrans({"ı": "i", "̇": None})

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
