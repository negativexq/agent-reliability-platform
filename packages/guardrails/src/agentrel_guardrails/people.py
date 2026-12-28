"""Names and postal addresses of people, found without a language model.

A name has no shape, so it is not guessed from free text. It is *learned* where the data says that it is
one, and then found again everywhere in the same payload:

- fields: `customer_name`, `first_name`, `soyad`, or `name` beside an `email` or under `customer`,
  in objects and in JSON kept as text
- words that announce one: "my name is …", "Adım …", "Sayın …", "Mr. …", "… Hanım"
- addresses: address fields, and text with a street and a number, Turkish and English

So a tool that returns `{"customer_name": "Ayşe Yılmaz"}` is enough for "Merhaba Ayşe" in the reply. A name
that nothing announces is not found. Every step takes time linear in the text.
"""

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

PEOPLE_TYPES = ("person_name", "address")
NAME, ADDRESS = PEOPLE_TYPES

# ---------------------------------------------------------------- letters


def _bag(words: str) -> frozenset[str]:
    return frozenset(words.split())


def _plain() -> dict[int, str]:
    """One letter for one letter, so places stay the same: lower case, and Latin without its marks (people
    and models write Ayse for Ayşe)."""
    import unicodedata

    out = {0x131: "i", 0xF8: "o", 0xD8: "o", 0x142: "l", 0x141: "l", 0x111: "d", 0x110: "d"}
    for c in (*range(0x41, 0x5B), *range(0xC0, 0x250), *range(0x370, 0x530), *range(0x1E00, 0x1F00)):
        base = unicodedata.normalize("NFD", chr(c))[0] if c < 0x250 or c >= 0x1E00 else chr(c)
        if c not in out and len(low := base.lower()) == 1:
            out[c] = low
    return out


_PLAIN = _plain()


def _fold(text: str) -> str:
    return text.translate(_PLAIN)


_UP = "".join(chr(c) for c in (*range(0x41, 0x530), *range(0x1E00, 0x1F00)) if chr(c).isupper())
_L = r"[^\W\d_]"
_CAP = rf"[{_UP}]{_L}{{0,30}}(?:[-'’][{_UP}]{_L}{{1,30}}){{0,2}}(?!\w|\\+u[0-9a-f])"
_CAPS = rf"{_CAP}(?:[ \t]{_CAP}){{0,3}}"

# ---------------------------------------------------------------- fields

_KEY_WORDS = re.compile(rf"[{_UP}]?(?:(?![{_UP}]){_L})+|[{_UP}]+")
_SURE = _bag(
    """
    surname forename firstname lastname fullname soyad soyadi soyisim adsoyad
    """
)
_WHICH = _bag(
    """
    first last given family middle maiden full legal
    """
)
_CALLED = _bag(
    """
    name names ad adi isim ismi
    """
)
_PERSON = _bag(
    """
    customer client user person people patient recipient receiver sender contact passenger guest buyer
    payer payee employee member subscriber cardholder holder owner beneficiary applicant student driver
    traveler traveller attendee participant caller shipping billing delivery musteri kullanici hasta
    alici gonderen yolcu misafir calisan uye kisi yetkili sahibi sahip
    """
)
# a field that is called like this holds a name only when its value looks like one
_HOLDS_ONE = _PERSON - _bag(
    """
    user sender member owner people person shipping billing delivery
    """
)
_BESIDE = _bag(
    """
    email mail eposta phone telefon mobile gsm birthdate dob
    """
)
_PLACE = _bag(
    """
    address adres adresi
    """
)
_NO_PLACE = _bag(
    """
    ip email mail eposta mac wallet web url contract bitcoin remote server peer host network socket
    local memory client bind listen
    """
)
_STREET = _bag(
    """
    street sokak cadde
    """
)
_POSTCODE = frozenset(("zip", "zip code", "postal code", "postcode", "post code", "posta kodu"))
_POSTCODE_VALUE = re.compile(r"(?=.{0,9}\d)[0-9A-Za-z][0-9A-Za-z -]{2,9}")

# Words that stand where a name would, and are none.
_NOT_A_NAME = _bag(
    """
    success relationship experience care data name id number account email phone portal request requests
    api report list record records table journey satisfaction feedback type status satis kaydi numarasi
    iliskileri memnuniyeti customer client mr mrs ms miss dr prof to that hear team sir madam all
    everyone there support service services manager world agent assistant user guest sirs colleague
    colleagues friend friends unknown anonymous none null test admin system department company bank
    store shop order orders hello hi dear thanks thank you please yes no ok okay good morning evening
    afternoon day welcome back again and or the a an is on in not my your our wrong correct missing
    required valid invalid empty same new sorry here interested musteri musterimiz musterilerimiz
    yetkili yetkililer ilgili hizmetleri hizmeti destek ekibi ekip dunya merhaba selam selamlar sayin
    iyi gunler aksamlar geceler tesekkurler tesekkur ederim evet hayir tamam peki herkese arkadaslar
    banka siparis siparisim siparisiniz sirket adim adimlar ve veya ile bir bu su o ne nedir yanlis
    dogru ayni yok var degil olarak sonra once kurulum misafir bilinmiyor yonetici sistem
    """
)
# Names that are also words: alone they count only where they stand for the whole value.
_ALSO_WORDS = _bag(
    """
    will may can mark grant bill grace rose art guy hope faith joy sunny chase pat drew dean van von der
    den del las los bin ibn san umut baris ozgur savas devrim sevgi guven bulut yagmur gunes deniz son
    ilk her you jan june april august summer autumn price rich long short young best brown green white
    black gray ltd inc gmbh llc sti limited sirketi
    """
)


def _words(key: str) -> tuple[str, ...]:
    return tuple(_fold(w) for w in _KEY_WORDS.findall(key[:80]))


def _one(word: str) -> str:
    return word[:-1] if word.endswith("s") and word[:-1] in _PERSON else word


def _is_name(value: str) -> bool:
    """Could be somebody's name (the field already says that it is)."""
    v = value.strip()
    if not 2 <= len(v) <= 80 or re.search(r"[\d@/\\{}\[\]<>_=:;*#|\n]", v):
        return False
    words = _fold(v).split()
    return len(words) <= 6 and not all(w in _NOT_A_NAME for w in words)


def _is_place(value: str) -> bool:
    v = value.strip()
    return 6 <= len(v) <= 300 and " " in v and "@" not in v and "://" not in v and any(map(str.isalpha, v))


def _field(key: str, parent: str, beside: bool, value: str) -> str | None:
    """What a field holds: a name, an address, or neither."""
    words = _words(key)
    if not words:
        return None
    last = words[-1]
    if last in _SURE or (last in _CALLED and len(words) > 1 and words[-2] in (_WHICH | _PERSON)):
        return NAME if _is_name(value) else None
    if last in _CALLED and len(words) == 1:
        above = _words(parent)
        if beside or (above and _one(above[-1]) in _PERSON):
            return NAME if _is_name(value) else None
        return None
    if _one(last) in _HOLDS_ONE:
        v = value.strip()
        whole = re.fullmatch(_CAPS, v) and " " in v and _is_name(v)
        return NAME if whole and not any(w in _NOT_A_NAME for w in _fold(v).split()) else None
    if " ".join(words) in _POSTCODE:
        return ADDRESS if _POSTCODE_VALUE.fullmatch(value.strip()) else None
    in_place = bool(above := _words(parent)) and above[-1] in _PLACE
    if last in _STREET or (
        not _NO_PLACE & set(words)
        and (last in _PLACE or (last == "line" and (in_place or "address" in words)))
    ):
        return ADDRESS if _is_place(value) else None
    return None


# "key": "value" in text that is not JSON as a whole: cut short, in the middle of a sentence, or as Python
# prints it
_PAIR = re.compile(
    r"""(?P<q>["'])(?P<key>[^"'\\\n]{1,60})(?P=q)\s{0,4}:\s{0,4}(?P<r>["'])(?P<value>[^"\\\n]{2,300}?)(?P=r)(?=\s{0,4}[,}\]]|$)"""
)

# ---------------------------------------------------------------- text

_TITLES = r"(?:Mr|Mrs|Ms|Miss|Dr|Prof)\.?[ \t]"
_LABELS = (
    r"(?:[Aa]d[ıi]? ?[Ss]oyad[ıi]?|[İIi]sim[ /-]?[Ss]oyisim|(?:[Mm]üşteri|[Aa]lıcı|[Hh]asta)(?: ad[ıi])?|"
    r"(?:[Ff]ull|[Cc]ustomer|[Rr]ecipient|[Cc]ontact|[Pp]atient|[Pp]assenger|[Cc]ardholder)(?:'s)? [Nn]ame|"
    r"[Cc]ustomer|[Rr]ecipient|[Pp]atient|[Pp]assenger)"
)
# said about somebody: learned, so it is found again without the words around it
_SAID = (
    re.compile(rf"\b(?:[Mm]y name is|[Mm]y name's|[Nn]ame is|I am called)[ \t]{{1,3}}(?P<n>{_CAPS})"),
    re.compile(
        rf"\b(?:[Aa]dım(?: soyadım)?|ADIM|[İi]smim)(?::| ise)?[ \t]{{1,3}}(?P<n>{_CAPS})",
    ),
    re.compile(rf"\b(?:[Bb]en|I am|I'm|I’m|[Tt]his is)[ \t]{{1,3}}(?P<n>{_CAP}(?:[ \t]{_CAP}){{1,3}})"),
    re.compile(rf"\b{_LABELS}[ \t]{{0,2}}[:=][ \t]{{0,3}}(?P<n>{_CAP}(?:[ \t]{_CAP}){{1,3}})"),
    re.compile(
        rf"\b(?:[Cc]ustomer|[Pp]atient|[Pp]assenger|[Gg]uest|[Mm]üşteri|[Yy]olcu|[Hh]asta)[ \t]"
        rf"(?P<n>{_CAP}(?:[ \t]{_CAP}){{1,2}})"
    ),
    re.compile(rf"\b{_TITLES}(?P<n>{_CAPS})"),
    re.compile(rf"\b(?P<n>{_CAPS})[ \t](?:Bey|Hanım|Beyefendi|Hanımefendi|[bB]ey|[hH]anım)\b"),
)
_WHOLE = (2, 3, 4)  # what announces the name is weak: all of it has to look like one
# small letters, as people type in a chat: one word, and only after words that announce nothing else
_TYPED = re.compile(
    rf"\b(?:my name is|benim adım|benim ismim|adım soyadım|ismim)[ \t]{{1,3}}(?P<n>{_L}{{2,30}})\b", re.I
)
# said to somebody: masked where it stands, not learned ("Dear Valued Partner" must not spread)
_GREETED = re.compile(
    rf"\b(?:Merhaba|Selam|Sayın|Sevgili|Hello|Hi|Hey|Dear)[ \t](?P<n>{_CAPS})(?=[ \t]?[,!.:\n\\]|[ \t]*$)",
    re.M,
)
_ORDINAL = re.compile(r"(?:\d\.?|ilk|sonraki|önceki|son|bir|her)[ \t]*$", re.I)  # "2. Adım Kurulum": a step

_TR_STREET = (
    r"(?:[Mm]ah(?:allesi|\.)|MAH(?:ALLESİ|\.)|[Cc]ad(?:desi|\.)|CAD(?:DESİ|\.)|[Cc]d\.|[Ss]ok(?:ak|ağı|\.)|"
    r"SOK(?:AK|AĞI|\.)|[Ss]k\.|[Bb]ulvarı|[Bb]lv\.|[Aa]pt\.|[Aa]partmanı|[Ss]itesi)"
)
_TR_PART = rf"(?:(?:(?:{_CAP}|\d{{1,5}}\.?)[ \t]){{1,4}}|\w{{2,30}}[ \t]){_TR_STREET}(?!\w)"
_TR_UNIT = (
    r"(?:[Nn][Oo][ \t]?[:.]?[ \t]?\d{1,5}[A-Za-z]?(?:[/-]\d{1,4})?|"
    r"(?:[Dd]aire|DAİRE|[Dd]|[Kk]at|KAT|[Kk]|[Bb]lok)[ \t]?[:.]?[ \t]?\w{1,3})(?!\w)"
)
_TR_CITY = rf"(?:\d{{5}}(?:[ \t]{_CAP}(?:[ \t]?/[ \t]?{_CAP})?)?|{_CAP}[ \t]?/[ \t]?{_CAP})(?!\w)"
_SEP = r"[ \t]{0,2}[,\-–/]?[ \t\n]{0,2}"
_TR_ADDRESS = re.compile(
    rf"(?<!\w){_TR_PART}(?:{_SEP}(?:{_TR_PART}|{_TR_UNIT})){{1,6}}(?:{_SEP}{_TR_CITY}){{0,2}}"
)
_ROAD = (
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Place|Pl|Square|Sq|Terrace|"
    r"Highway|Hwy|Parkway|Pkwy|Way|Close|Crescent)"
)
_UK = r"[A-Z]{1,2}\d[A-Z\d]?[ \t]?\d[A-Z]{2}"
_EN_ADDRESS = re.compile(
    rf"(?<![\w.])(?:\d{{1,5}}[A-Za-z]?(?:-\d{{1,4}})?,?[ \t]"
    rf"(?:(?:(?:[NSEW]|NE|NW|SE|SW)\.?[ \t])?(?:(?:{_CAP}|\d{{1,3}}(?:st|nd|rd|th))[ \t]){{1,4}}{_ROAD}\b\.?"
    rf"|(?:\w{{2,30}}[ \t]){{1,2}}(?:street|avenue|boulevard)\b)"
    rf"|P\.?[ \t]?O\.?[ \t]Box[ \t]\d{{1,6}}\b)"
    rf"(?:,?[ \t](?:(?:[Aa]pt|[Aa]partment|[Ss]uite|[Ss]te|[Uu]nit|[Ff]loor|[Ff]lat)\.?[ \t]?|#)\w{{1,6}}\b)?"
    rf"(?:,?[ \t\n](?:{_CAPS},?[ \t])?(?:[A-Z]{{2}}[ \t]\d{{5}}(?:-\d{{4}})?|{_UK}|\d{{5}})\b)?"
)
_BEFORE_ADDRESS = re.compile(r"(?:(?:[Ee]v|[İi]ş|[Tt]eslimat|[Ff]atura)[ \t])?[Aa]dres(?:im|imiz|i)?[ \t]")
_MAY_HOLD_ADDRESS = re.compile(rf"{_TR_STREET}|\b{_ROAD}\b|street\b|avenue\b|boulevard\b|\bBox\b")


def _trimmed(m: re.Match[str]) -> tuple[int, int] | None:
    """The name in a match, without words in front of it or after it that are none ("İyi Günler Ayşe")."""
    start, end = m.span("n")
    words = [(start + w.start(), start + w.end()) for w in re.finditer(r"\S+", m.group("n"))]
    is_none = [_fold(m.string[s:e]) in _NOT_A_NAME for s, e in words]
    while words and is_none[0]:
        words, is_none = words[1:], is_none[1:]
    if any(is_none):
        words = words[: is_none.index(True)]
    return (words[0][0], words[-1][1]) if words else None


def _said(text: str) -> Iterator[tuple[str, int, int]]:
    for n, pattern in enumerate((*_SAID, _TYPED)):
        for m in pattern.finditer(text):
            if n == 1 and _ORDINAL.search(text, max(0, m.start() - 12), m.start()):
                continue
            if n in _WHOLE and any(_fold(w) in _NOT_A_NAME for w in m.group("n").split()):
                continue  # "I'm Sorry To Hear", "Customer: Order Status"
            if span := _trimmed(m):
                yield NAME, *span


def _addresses(text: str) -> Iterator[tuple[str, int, int]]:
    if _MAY_HOLD_ADDRESS.search(text):
        for pattern in (_TR_ADDRESS, _EN_ADDRESS):
            for m in pattern.finditer(text):
                before = _BEFORE_ADDRESS.match(text, m.start(), m.end())  # "Adresim Atatürk Mah. …"
                yield ADDRESS, before.end() if before else m.start(), m.end()


# ---------------------------------------------------------------- learning and finding

# A word, also as JSON text has it: \u015f is a letter, \n is none and does not belong to the word after it.
_TOKEN = re.compile(r"\\+[nrtbf]|((?:\\+u[0-9a-f]{4}|\w)+)")
_QUOTES = "\"'"


def _tokens(folded: str) -> list[tuple[int, int]]:
    return [m.span(1) for m in _TOKEN.finditer(folded) if m.group(1)]


@dataclass(frozen=True)
class Known:
    """Names and addresses learned from a payload. In memory only, for the time it is being masked."""

    whole: dict[str, str] = field(default_factory=dict)  # folded value -> type
    sizes: dict[str, set[int]] = field(default_factory=dict)  # its first word -> how many words it has
    parts: set[str] = field(default_factory=set)  # one word of a name, written with a capital
    alone: dict[str, str] = field(default_factory=dict)  # counts only as a whole value: "Can", a postcode

    def _whole(self, kind: str, value: str, *, plain: bool = True) -> None:
        forms = [value]
        for _ in range(0 if value.isascii() else 2):  # as JSON text often has it: Ay\u015fe, and JSON in JSON
            forms.append(json.dumps(forms[-1])[1:-1])
        for form in forms if plain else forms[1:]:
            text = _fold(form)
            if tokens := _tokens(text):
                self.whole[text[tokens[0][0] : tokens[-1][1]]] = kind
                self.sizes.setdefault(text[slice(*tokens[0])], set()).add(len(tokens))

    def add(self, kind: str, value: str, *, spread: bool = True) -> None:
        text = _fold(value)
        words = re.findall(r"\w+", text)
        if not words:
            return
        self.alone[text.strip()] = kind
        if not spread:
            return
        if len(words) > 1 and (kind == NAME or len(text) >= 8):
            self._whole(kind, value)
        if kind == NAME:
            for word in re.findall(r"\w+", value):
                w = _fold(word)
                if len(w) >= 3 and w not in _ALSO_WORDS and w not in _NOT_A_NAME:
                    self.parts.add(w)
                    if not word.isascii():
                        self._whole(kind, word, plain=False)

    def add_greeting(self, text: str) -> None:
        """ "Merhaba Ayşe" as it stands. The name alone is not learned from it."""
        self.alone.setdefault("", NAME)
        self._whole(NAME, text, plain=False)

    def find(self, text: str) -> Iterator[tuple[str, int, int]]:
        if not self.alone:
            return
        folded = _fold(text)
        if kind := self.alone.get(folded.strip()):
            yield kind, 0, len(text)
            return
        tokens = _tokens(folded)
        for i, (start, end) in enumerate(tokens):
            word = folded[start:end]
            for size in sorted(self.sizes.get(word, ()), reverse=True):
                if i + size > len(tokens):
                    continue
                last, stop = tokens[i + size - 1]
                # Turkish writes endings on the name: "Ayşe Yılmazın siparişi"
                for cut in range(max(0, min(4, stop - last - 2)) + 1):
                    if kind := self.whole.get(folded[start : stop - cut]):
                        yield kind, start, stop
                        break
                else:
                    continue
                break
            if word in self.parts and text[start].isupper():
                yield NAME, start, end
            elif (
                start
                and end < len(text)
                and text[start - 1] in _QUOTES
                and text[end] in _QUOTES
                and (kind := self.alone.get(word))
            ):
                yield kind, start, end


def _pair(record: dict[Any, Any], words: dict[str, tuple[str, ...]], known: Known) -> None:
    """First and last name in two fields: together they are said more often, and "Li" alone is too short."""
    first = last = ""
    for k, v in record.items():
        if isinstance(v, str) and (w := words[str(k)]) and _is_name(v):
            if (
                w[-1] in ("firstname", "forename")
                or w[-2:] in (("first", "name"), ("given", "name"))
                or w == ("ad",)
            ):
                first = v.strip()
            elif w[-1] in ("lastname", "surname", "soyad") or w[-2:] in (
                ("last", "name"),
                ("family", "name"),
            ):
                last = v.strip()
    if first and last:
        known.add(NAME, f"{first} {last}")


def _walk(value: Any, known: Known) -> None:
    stack: list[tuple[Any, str, int]] = [
        (value, "", 0)
    ]  # value, the key it is under, JSON text inside JSON text
    while stack:
        v, parent, depth = stack.pop()
        if isinstance(v, dict):
            words = {str(k): _words(str(k)) for k in v}
            beside = any(w and (w[-1] in _BESIDE or w[-1] in _SURE) for w in words.values())
            _pair(v, words, known)
            for k, x in v.items():
                if isinstance(x, str):
                    if kind := _field(str(k), parent, beside, x):
                        known.add(kind, x.strip(), spread=" ".join(words[str(k)]) not in _POSTCODE)
                elif isinstance(x, (list, tuple)):
                    for item in x:
                        if isinstance(item, str) and (kind := _field(str(k), parent, beside, item)):
                            known.add(kind, item.strip())
                stack.append((x, str(k), depth))
        elif isinstance(v, (list, tuple)):
            stack.extend((x, parent, depth) for x in v)
        elif isinstance(v, str) and len(v) > 5:
            if depth < 4 and v.lstrip()[:1] in ("{", "["):
                try:
                    stack.append((json.loads(v), parent, depth + 1))
                    continue
                except (ValueError, RecursionError):
                    pass
            if '":' in v or "':" in v or '" :' in v:
                for m in _PAIR.finditer(v):
                    if kind := _field(m["key"], "", False, m["value"]):
                        known.add(kind, m["value"].strip())
            for kind, start, end in (*_said(v), *_addresses(v)):
                known.add(kind, v[start:end])
            if depth:  # its letters and line ends are written another way in the text that is masked
                for m in _GREETED.finditer(v):
                    if span := _trimmed(m):
                        known.add_greeting(v[m.start() : span[1]])


def learn(values: Iterable[Any], before: Known | None = None) -> Known:
    """The names and addresses that `values` say are such, added to what was known `before`."""
    known = Known()
    if before is not None:
        known = Known(
            dict(before.whole),
            {k: set(v) for k, v in before.sizes.items()},
            set(before.parts),
            dict(before.alone),
        )
    for value in values:
        _walk(value, known)
    return known


def find(text: str, known: Known | None = None) -> list[tuple[str, int, int]]:
    """(type, start, end) of names and addresses, the most telling first. Without `known`, what the text
    itself says."""
    known = known if known is not None else learn([text])
    greeted = ((NAME, *span) for m in _GREETED.finditer(text) if (span := _trimmed(m)))
    return [*known.find(text), *_addresses(text), *_said(text), *greeted]
