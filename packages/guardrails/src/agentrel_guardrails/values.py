"""When two values of a tool call are the same, and which one is larger.

An argument comes from a model, a fact from a system of record, a limit from a policy: the same amount
may be `5`, `5.0` or `"5"`. So a text that is written as a number counts as that number. Nothing else
does. `"007"`, `"+90555"` and `"0e12"` are identifiers, `true` is not 1, and numbers are compared digit by
digit: as floats, two different account numbers of twenty digits are equal."""

import math
import re
from decimal import Context, Decimal
from typing import Any

_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
PLACES = 9  # below this, a difference is what arithmetic on floats leaves behind


def number(v: Any) -> Decimal | None:
    """The number a value stands for. None: it is not one, or not a finite one."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, float):
        return Decimal(repr(v)) if math.isfinite(v) else None
    if isinstance(v, str) and _NUMBER.fullmatch(v):
        return Decimal(v)
    return None


def _written(d: Decimal) -> str:
    """One text for each number, to `PLACES` places: 5, 5.0 and 5.0000000000000001 are all "5"."""
    _, digits, exp = d.as_tuple()
    assert isinstance(exp, int)  # `number` gives finite ones only
    if exp < -PLACES:
        d = d.quantize(Decimal(1).scaleb(-PLACES), context=Context(prec=len(digits) + PLACES + 1))
    sign, digits, exp = d.as_tuple()
    assert isinstance(exp, int)
    text = "".join(map(str, digits)).lstrip("0")
    short = text.rstrip("0")
    if not short:
        return "0"
    exp += len(text) - len(short)
    return ("-" if sign else "") + format(Decimal((0, tuple(map(int, short)), exp)), "f")


def same_as(v: Any) -> Any:
    """What a value is compared by: two values are the same exactly when this is equal for both."""
    n = number(v)
    if n is not None:
        return _written(n)
    if isinstance(v, bool):
        return ("bool", v)  # or Python finds True equal to 1
    if isinstance(v, list | tuple):
        return ("list", [same_as(x) for x in v])
    if isinstance(v, dict):
        return ("object", {k: same_as(x) for k, x in v.items()})
    if isinstance(v, float):
        return ("float", repr(v))
    return v
