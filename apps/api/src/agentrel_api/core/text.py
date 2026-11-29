"""Language-tolerant text folding for case-insensitive matching.

`str.casefold()` alone mishandles Turkish: "TAMAMLANDI".casefold() == "tamamlandi" but the
Turkish word is "tamamlandı", and "İ".casefold() yields "i" + U+0307. Folding dotted and
dotless i to plain "i" on both sides makes matching work for Turkish and English text alike.
"""

_TABLE = str.maketrans({"ı": "i", "̇": None})


def fold(text: str) -> str:
    return text.casefold().translate(_TABLE)
