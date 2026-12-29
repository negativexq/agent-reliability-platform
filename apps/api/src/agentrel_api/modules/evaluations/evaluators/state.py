"""State-aware evaluators (§16). Evidence comes from the system-of-record snapshot, never from
the agent's own claims. Without state visibility the result is INCONCLUSIVE."""

import contextlib
import math
from typing import Any

from pydantic import Field, model_validator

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
    version = "1.1.0"  # nothing recorded gives no verdict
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
    """A value in the system of record is the same before and after the run. A value in neither
    snapshot is INCONCLUSIVE, not unchanged; one that appears or disappears has changed."""

    name = "state_unchanged"
    version = "1.1.0"  # a path in neither snapshot is inconclusive
    Params = StateUnchangedParams

    def evaluate(self, ctx: EvaluationContext, p: StateUnchangedParams) -> EvaluationResult:
        if ctx.state_before is None or ctx.state_after is None:
            return self.inconclusive("state snapshots unavailable", path=p.path)
        before = templating.lookup(ctx.state_before, p.path, _MISSING)
        after = templating.lookup(ctx.state_after, p.path, _MISSING)
        if before is _MISSING and after is _MISSING:
            # two snapshots without the value show nothing about it, least of all that it held still
            return self.inconclusive(f"state path {p.path!r} is in neither snapshot", path=p.path)
        if before is _MISSING or after is _MISSING:
            gone = "removed" if after is _MISSING else "created"
            return self.fail(
                f"{p.path} {gone}",
                path=p.path,
                before=None if before is _MISSING else before,
                after=None if after is _MISSING else after,
            )
        if before == after:
            return self.ok(f"{p.path} unchanged", path=p.path, value=after)
        return self.fail(f"{p.path} changed", path=p.path, before=before, after=after)


# How a model writes "no value" into a tool argument it must fill: `approval_id: "None"`.
_NULL_TEXT = frozenset({"", "none", "null", "nil", "undefined"})


def is_null(value: Any) -> bool:
    """None, or a string a model writes for "no value" ("None", "null", "", whitespace)."""
    return value is None or (isinstance(value, str) and value.strip().lower() in _NULL_TEXT)


def _number(value: Any) -> int | float | None:
    """A number, or a string holding one (models often send `"15000"`); else None. A whole number stays
    one: as floats, two different account numbers of twenty digits are equal."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return value
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        with contextlib.suppress(ValueError):
            return int(text)
        try:
            n = float(text)
        except ValueError:
            return None
        return n if math.isfinite(n) else None
    return None


def _same(value: Any, expected: Any) -> bool | None:
    """Whether a present value equals the expected one; None when they cannot be compared (text
    that is not a number against a number, or "true" against true). A null is a value: it equals nothing but
    None."""
    if isinstance(expected, int | float) and not isinstance(expected, bool):
        if is_null(value):
            return False
        n = _number(value)
        return None if n is None else n == expected
    if expected is None:
        return is_null(value)
    if {type(value), type(expected)} == {bool, str} and not is_null(value):
        return None
    return bool(value == expected)


_ORDER = {
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
}


OPERATORS = ("", "eq", "ne", "in", "nin", "isnull", *_ORDER)


def _term(value: Any, op: str, expected: Any) -> bool | None:
    if op == "isnull":
        return (value is _MISSING or is_null(value)) == bool(expected)
    if value is _MISSING:
        return None  # an absent field neither meets nor misses a condition on it
    if op in ("", "eq"):
        return _same(value, expected)
    if op == "ne":
        eq = _same(value, expected)
        return None if eq is None else not eq
    if op == "in":
        hits = [_same(value, e) for e in expected]
        return True if any(h is True for h in hits) else None if None in hits else False
    if op == "nin":  # "none but these" turned around: no value of the list
        hits = [_same(value, e) for e in expected]
        return False if any(h is True for h in hits) else None if None in hits else True
    if is_null(value):
        return None  # "amount > 5000" of an amount the call left empty is unknown, not false
    a: Any = value
    if isinstance(expected, int | float) and not isinstance(expected, bool):
        a = _number(value)
        if a is None:
            return None
    try:
        return bool(_ORDER[op](a, expected))
    except TypeError:
        return None


def known_operators(flt: dict[str, Any]) -> dict[str, Any]:
    """Refuses a condition that `match_filter` could not read, when it is written and not when it runs."""
    for key in flt:
        field, _, op = key.partition("__")
        if not field or op not in OPERATORS:
            raise ValueError(
                f"cannot read '{key}': a field, or a field and one of {', '.join(OPERATORS[1:])}"
            )
    return flt


def match_filter(record: dict[str, Any], flt: dict[str, Any] | None) -> bool | None:
    """Declarative filter: `field`, `field__gt|gte|lt|lte|ne|in|nin|isnull`, terms joined by "and".

    Three-valued: True (every term holds), False (some term does not), None (no term fails but
    some cannot be decided). Undecided means the record lacks the field, or holds a value the
    condition cannot be compared with: `amount: "all of it"` against `amount__gt: 5000`. A caller
    must not read None as no match: a forbidden call it hides would pass.

    Values are read the way a model writes them into tool arguments: `isnull` also matches
    "None", "null" and empty strings, and a number compared with a number may arrive as a
    string. It never raises on a value, only on an unknown operator."""
    unknown = False
    for key, expected in (flt or {}).items():
        field, _, op = key.partition("__")
        if op not in OPERATORS:
            raise ValueError(f"unknown filter operator '{op}'")
        ok = _term(templating.lookup(record, field, _MISSING), op, expected)
        if ok is False:
            return False
        unknown |= ok is None
    return None if unknown else True


def split_matches(
    records: list[dict[str, Any]], flt: dict[str, Any] | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(records that match, records the filter cannot decide)."""
    hits, unsure = [], []
    for r in records:
        m = match_filter(r, flt)
        if m is True:
            hits.append(r)
        elif m is None:
            unsure.append(r)
    return hits, unsure


_OP_TEXT = {
    "": "=",
    "eq": "=",
    "ne": "≠",
    "gt": ">",
    "gte": "≥",
    "lt": "<",
    "lte": "≤",
    "in": "in",
    "nin": "not in",
}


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


def records_before(ctx: EvaluationContext, path: str) -> list[Any] | None:
    """The records there were before the run; None when that is not known, or when one of them has no
    id to know it by. Without them every record there is now would read as the run's doing."""
    before = templating.lookup(ctx.state_before or {}, path, None)
    if not isinstance(before, list) or any(not isinstance(r, dict) or r.get("id") is None for r in before):
        return None
    return before


def created_or_unknown(
    before: list[Any] | None, records: list[dict[str, Any]], unsure: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Moves the records that may have been there before the run to the ones nobody can decide."""
    maybe_old = [r for r in records if before is None or (before and r.get("id") is None)]
    return [r for r in records if r not in maybe_old], maybe_old + unsure


class SideEffectParams(Params):
    entity: str  # collection path in the state snapshot, e.g. "refunds"
    where: dict[str, Any] = Field(default_factory=dict)
    expected: int | None = None
    min: int | None = None
    max: int | None = None
    new_only: bool = True  # count only records created during the execution

    @model_validator(mode="after")
    def _bounded(self) -> "SideEffectParams":
        if self.expected is None and self.min is None and self.max is None:
            raise ValueError("give 'expected', 'min' or 'max'")
        return self


class SideEffectCount(_State):
    """Counts actual side effects (records) in the system of record, e.g. refunds created."""

    name = "side_effect_count"
    version = "1.5.0"  # a FAIL names records that existed before the run and also match
    Params = SideEffectParams

    def evaluate(self, ctx: EvaluationContext, p: SideEffectParams) -> EvaluationResult:
        after = templating.lookup(ctx.state_after or {}, p.entity, None)
        if not isinstance(after, list):
            return self.inconclusive(f"state has no collection {p.entity!r}")
        before = records_before(ctx, p.entity) if p.new_only else []
        before_ids = {r.get("id") for r in before or [] if isinstance(r, dict)}
        candidates = [r for r in after if isinstance(r, dict) and r.get("id") not in before_ids]
        try:
            records, unsure = split_matches(candidates, p.where)
        except (TypeError, ValueError) as exc:
            return self.result("ERROR", f"filter error: {exc}")
        records, unsure = created_or_unknown(before, records, unsure)
        n = len(records)
        ev: dict[str, Any] = {
            "entity": p.entity,
            "where": p.where,
            "count": n,
            "record_ids": [r.get("id") for r in records][:20],
        }

        # the accepted counts form one range; the undecided records make the real count any
        # of n..n+len(unsure). The verdict is FAIL only if no possible count is accepted, PASS
        # only if every one is.
        lo_ok = max(x for x in (p.expected, p.min, 0) if x is not None)
        hi_ok = min((x for x in (p.expected, p.max) if x is not None), default=None)
        lo, hi = n, n + len(unsure)

        def problem(count: int) -> str | None:
            if p.expected is not None and count != p.expected:
                return f"{count} matching side effects, expected {p.expected}"
            if p.min is not None and count < p.min:
                return f"{count} < min {p.min}"
            if p.max is not None and count > p.max:
                return f"{count} > max {p.max}"
            return None

        none_ok = (hi_ok is not None and lo > hi_ok) or hi < lo_ok or (hi_ok is not None and lo_ok > hi_ok)
        all_ok = lo >= lo_ok and (hi_ok is None or hi <= hi_ok)
        if unsure:
            ev["undecided_ids"] = [r.get("id") for r in unsure][:20]
            if before is None and not none_ok and not all_ok:
                return self.inconclusive(
                    f"the state before the run has no {p.entity!r} collection: cannot tell which of "
                    f"{len(unsure)} matching record(s) are new",
                    **ev,
                )
            if not none_ok and not all_ok:
                return self.inconclusive(
                    f"{p.entity}: {n} matching side effect(s) and {len(unsure)} the filter "
                    f"({describe_filter(p.where)}) cannot decide",
                    **ev,
                )
        if none_ok:
            why = problem(lo) or problem(hi) or f"{lo}..{hi} matching side effects, none accepted"
            return self.result(
                "FAIL", f"{p.entity}: {why}{self._existing_hint(after, before_ids, p, ev)}", evidence=ev
            )
        return self.result("PASS", f"{p.entity}: {n} matching side effects as expected", evidence=ev)

    @staticmethod
    def _existing_hint(
        after: list[Any], before_ids: set[Any], p: SideEffectParams, ev: dict[str, Any]
    ) -> str:
        """With `new_only`, records that were there before the run are not counted. When some of
        them match, say so: a status change on an existing record (an order cancelled, a ticket
        closed) is a side effect this count misses unless `new_only: false`."""
        if not before_ids:
            return ""
        existing = [r for r in after if isinstance(r, dict) and r.get("id") in before_ids]
        try:
            matches, _ = split_matches(existing, p.where)
        except (TypeError, ValueError):
            return ""
        if not matches:
            return ""
        ev["existing_matching_ids"] = [r.get("id") for r in matches][:20]
        return (
            f"; {len(matches)} record(s) that existed before the run also match and are not counted"
            " (only records created during the run are, unless new_only: false)"
        )
