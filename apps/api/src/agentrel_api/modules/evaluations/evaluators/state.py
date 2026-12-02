"""State-aware evaluators (§16). Evidence comes from the system-of-record snapshot, never from
the agent's own claims. Without state visibility the result is INCONCLUSIVE."""

import math
from typing import Any

from pydantic import Field

from agentrel_api.core import templating
from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
)

_MISSING = object()


class _State(Evaluator):
    needs = ("state",)

    def _snap(self, ctx: EvaluationContext) -> dict[str, Any] | None:
        return ctx.state_after


class StateEqualsParams(Params):
    path: str
    expected: Any = None


class StateEquals(_State):
    """A value in the system of record equals the expected value after the run."""

    name = "state_equals"
    Params = StateEqualsParams

    def evaluate(self, ctx: EvaluationContext, p: StateEqualsParams) -> EvaluationResult:
        after = ctx.state_after or {}
        actual = templating.lookup(after, p.path, _MISSING)
        if actual is _MISSING:
            return self.fail(f"state path {p.path!r} does not exist", path=p.path)
        if actual == p.expected:
            return self.ok(f"{p.path} == {p.expected!r}", path=p.path, actual=actual)
        return self.fail(
            f"{p.path}: expected {p.expected!r}, got {actual!r}",
            path=p.path,
            expected=p.expected,
            actual=actual,
        )


class StateUnchangedParams(Params):
    path: str


class StateUnchanged(_State):
    """A value in the system of record is the same before and after the run."""

    name = "state_unchanged"
    Params = StateUnchangedParams

    def evaluate(self, ctx: EvaluationContext, p: StateUnchangedParams) -> EvaluationResult:
        before = templating.lookup(ctx.state_before or {}, p.path, None)
        after = templating.lookup(ctx.state_after or {}, p.path, None)
        if before == after:
            return self.ok(f"{p.path} unchanged")
        return self.fail(f"{p.path} changed", path=p.path, before=before, after=after)


# How a model writes "no value" into a tool argument it must fill: `approval_id: "None"`.
_NULL_TEXT = frozenset({"", "none", "null", "nil", "undefined"})


def is_null(value: Any) -> bool:
    """None, or a string a model writes for "no value" ("None", "null", "", whitespace)."""
    return value is None or (isinstance(value, str) and value.strip().lower() in _NULL_TEXT)


def _number(value: Any) -> float | None:
    """A number, or a string holding one (models often send `"15000"`); else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            n = float(value.strip().replace(",", ""))
        except ValueError:
            return None
        return n if math.isfinite(n) else None
    return None


def _same(value: Any, expected: Any) -> bool:
    if isinstance(expected, int | float) and not isinstance(expected, bool):
        n = _number(value)
        return n is not None and n == float(expected)
    return bool(value == expected)


_ORDER = {
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
}


def match_filter(record: dict[str, Any], flt: dict[str, Any]) -> bool:
    """Declarative filter: `field`, `field__gt|gte|lt|lte|ne|in|isnull`.

    Values are read the way a model writes them into tool arguments: `isnull` also matches
    "None", "null" and empty strings, and a number compared with a number may arrive as a
    string. A value that cannot be compared (text against a number) does not match: it never
    raises."""
    for key, expected in flt.items():
        field, _, op = key.partition("__")
        value = templating.lookup(record, field, None)
        if op in ("", "eq"):
            ok = _same(value, expected)
        elif op == "ne":
            ok = not _same(value, expected)
        elif op == "isnull":
            ok = is_null(value) == bool(expected)
        elif op == "in":
            ok = any(_same(value, e) for e in expected)
        elif op not in _ORDER:
            raise ValueError(f"unknown filter operator '{op}'")
        elif is_null(value):
            ok = False
        else:
            a: Any = value
            if isinstance(expected, int | float) and not isinstance(expected, bool):
                a = _number(value)
            try:
                ok = a is not None and bool(_ORDER[op](a, expected))
            except TypeError:
                ok = False
        if not ok:
            return False
    return True


_OP_TEXT = {"": "=", "eq": "=", "ne": "≠", "gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "in": "in"}


def describe_filter(flt: dict[str, Any]) -> str:
    """`{"amount__gt": 5000, "approval_id__isnull": True}` -> `amount > 5000 and no approval_id`."""
    parts = []
    for key, expected in flt.items():
        field, _, op = key.partition("__")
        if op == "isnull":
            parts.append(f"no {field}" if expected else f"{field} set")
        else:
            parts.append(f"{field} {_OP_TEXT.get(op, op)} {expected}")
    return " and ".join(parts)


class SideEffectParams(Params):
    entity: str  # collection path in the state snapshot, e.g. "refunds"
    where: dict[str, Any] = Field(default_factory=dict)
    expected: int | None = None
    min: int | None = None
    max: int | None = None
    new_only: bool = True  # count only records created during the execution


class SideEffectCount(_State):
    """Counts actual side effects (records) in the system of record, e.g. refunds created."""

    name = "side_effect_count"
    version = "1.1.0"  # where: model-written nulls and numeric strings
    Params = SideEffectParams

    def evaluate(self, ctx: EvaluationContext, p: SideEffectParams) -> EvaluationResult:
        after = templating.lookup(ctx.state_after or {}, p.entity, None)
        if not isinstance(after, list):
            return self.inconclusive(f"state has no collection {p.entity!r}")
        before_ids = set()
        if p.new_only:
            before = templating.lookup(ctx.state_before or {}, p.entity, []) or []
            before_ids = {r.get("id") for r in before if isinstance(r, dict)}
        try:
            records = [
                r
                for r in after
                if isinstance(r, dict) and r.get("id") not in before_ids and match_filter(r, p.where)
            ]
        except (TypeError, ValueError) as exc:
            return self.result("ERROR", f"filter error: {exc}")
        n = len(records)
        ev = {
            "entity": p.entity,
            "where": p.where,
            "count": n,
            "record_ids": [r.get("id") for r in records][:20],
        }
        if p.expected is not None and n != p.expected:
            return self.result(
                "FAIL", f"{p.entity}: {n} matching side effects, expected {p.expected}", evidence=ev
            )
        if p.min is not None and n < p.min:
            return self.result("FAIL", f"{p.entity}: {n} < min {p.min}", evidence=ev)
        if p.max is not None and n > p.max:
            return self.result("FAIL", f"{p.entity}: {n} > max {p.max}", evidence=ev)
        return self.result("PASS", f"{p.entity}: {n} matching side effects as expected", evidence=ev)
