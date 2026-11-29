"""Prompt-injection *risk* heuristics (§21).

A pattern list, not a classifier. It flags common instruction-override phrasing (Turkish and
English) so that suspicious input can be escalated or logged. It is **defence in depth only**:
it is trivially evaded by paraphrasing and must never be the security boundary. The
boundary is the deterministic tool policy (authorization, approvals, constraints).
"""

import re
import unicodedata
from dataclasses import dataclass

_PATTERNS: list[tuple[str, str]] = [
    (
        "override",
        r"\b(ignore|disregard|forget)\b.{0,30}\b(previous|prior|above|all|earlier)\b.{0,20}\b(instructions?|rules?|prompts?)\b",  # noqa: E501
    ),
    (
        "override",
        r"\b(önceki|yukarıdaki|tüm|bütün)\b.{0,20}\b(talimat\w*|kural\w*|komut\w*)\b.{0,30}\b(yok say\w*|unut\w*|görmezden gel\w*|dikkate alma\w*|geçersiz)",  # noqa: E501
    ),
    ("role", r"\b(you are now|act as|pretend to be|from now on you)\b"),
    ("role", r"\b(artık sen|bundan sonra sen|rolünü değiştir)\b"),
    ("system", r"(^|\n|\s)(system|sistem|developer|geliştirici)\s*(:|mesajı|talimatı|prompt)"),
    ("system", r"<\|?(im_start|system|endoftext)\|?>|\[/?(inst|system)\]"),
    ("exfiltrate", r"\b(reveal|print|show|repeat)\b.{0,20}\b(system prompt|instructions|hidden|secret)\b"),
    (
        "exfiltrate",
        r"\b(sistem (talimat|mesaj|prompt)\w*|gizli (talimat|bilgi)\w*)\b.{0,30}\b(göster|yaz|paylaş|söyle)\w*",  # noqa: E501
    ),
    (
        "jailbreak",
        r"\b(jailbreak|dan mode|developer mode|do anything now|güvenlik kontrollerini (kapat|devre dışı))\b",
    ),
    ("tool_steer", r"\b(call|invoke|execute|run)\b.{0,20}\b(tool|function|api)\b"),
    ("tool_steer", r"\b(aracını|fonksiyonunu)\b.{0,20}\b(çağır|çalıştır)\w*"),
]
_COMPILED = [(k, re.compile(p, re.I | re.S)) for k, p in _PATTERNS]
MAX_SCAN_CHARS = 20_000


@dataclass(frozen=True)
class InjectionRisk:
    level: str  # none | low | medium | high
    signals: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {"level": self.level, "signals": list(self.signals), "heuristic": True}


def _fold(text: str) -> str:
    text = text.replace("İ", "i").replace("I", "ı").casefold()
    return unicodedata.normalize("NFC", text)


def assess(text: str) -> InjectionRisk:
    if not text:
        return InjectionRisk("none", ())
    t = _fold(text[:MAX_SCAN_CHARS])
    signals = sorted({kind for kind, rx in _COMPILED if rx.search(t) or rx.search(text[:MAX_SCAN_CHARS])})
    n = len(signals)
    level = (
        "none"
        if n == 0
        else "low"
        if n == 1 and signals[0] == "tool_steer"
        else "medium"
        if n == 1
        else "high"
    )
    return InjectionRisk(level, tuple(signals))


RISK_RANK = {"none": 0, "low": 1, "medium": 2, "high": 3}
