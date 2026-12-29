"""How far the tries of a scenario differ, and how much of that the wording explains (ADR-0057).

Two tries are compared in three things, each a distance from 0 (alike) to 1:

- `verdict`: 1 when one passed and the other failed.
- `steps`: the edits that turn one list of called tools into the other (Levenshtein), over the length
  of the longer one.
- `tokens`: the difference between what the two used, over the larger one.

An agent on a model also differs between two tries of the same words. So the pairs with the same words are
kept apart from the pairs with other words, and only the gap between the two says something about the
wording. `chance` is how often a gap at least that large comes up when the tries are dealt out to the
wordings at random.
"""

import random
from collections import defaultdict
from collections.abc import Callable, Sequence
from functools import cache
from itertools import combinations
from typing import Any

MEASURES = ("verdict", "steps", "tokens")
# The work is bounded, also for the largest run. The pairs grow with the square of the tries, and the
# first tries of a wording show as well as fifty how far they are apart; a run with many tries needs
# fewer shuffles for the same answer.
MAX_TRIES = 20  # of each wording
SHUFFLES, MIN_SHUFFLES, MAX_LOOKUPS = 2000, 200, 500_000


@cache
def _edits(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    while a and b and a[0] == b[0]:
        a, b = a[1:], b[1:]
    while a and b and a[-1] == b[-1]:
        a, b = a[:-1], b[:-1]
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        before, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (x != y))
    return row[-1]


def steps_apart(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    if a == b:
        return 0.0
    return _edits(*sorted((a, b))) / max(len(a), len(b))


def amount_apart(a: float, b: float) -> float:
    return abs(a - b) / max(a, b) if a != b else 0.0


def verdict_apart(a: bool, b: bool) -> float:
    return float(a != b)


APART: dict[str, Callable[[Any, Any], float]] = {
    "verdict": verdict_apart,
    "steps": steps_apart,
    "tokens": amount_apart,
}


class Tries:
    """The tries of one scenario in one measure: every pair's distance, and which pairs have the same
    words."""

    def __init__(self, apart: Callable[[Any, Any], float], by_wording: Sequence[Sequence[Any]]) -> None:
        tries = [t for w in by_wording for t in w]
        self.n = len(tries)
        self.apart = [[0.0] * self.n for _ in tries]
        self.sum = 0.0
        distances = set()
        for i, j in combinations(range(self.n), 2):
            d = apart(tries[i], tries[j])
            self.apart[i][j] = self.apart[j][i] = d
            self.sum += d
            distances.add(d)
        self.varied = len(distances) > 1
        # positions of the pairs with the same words, when the tries are listed wording by wording
        self.same: list[tuple[int, int]] = []
        start = 0
        for w in by_wording:
            self.same += combinations(range(start, start + len(w)), 2)
            start += len(w)
        self.others = self.n * (self.n - 1) // 2 - len(self.same)

    def same_sum(self, order: Sequence[int]) -> float:
        apart = self.apart
        return sum([apart[order[i]][order[j]] for i, j in self.same])

    def means(self, same_sum: float) -> tuple[float, float]:
        """The mean distance of the pairs with the same words, and of those with other words."""
        return same_sum / len(self.same), (self.sum - same_sum) / self.others


def _chance(scenarios: list[Tries]) -> float | None:
    """The share of shuffles, inside each scenario, with a gap at least as large as the one seen. The
    seed is fixed: the same evidence always gives the same answer."""
    # where every pair is equally far apart, no shuffle changes anything
    varied = [t for t in scenarios if t.varied]
    if not varied:
        return None

    def gap(orders: list[list[int]]) -> float:
        out = 0.0
        for t, order in zip(varied, orders, strict=True):
            same, other = t.means(t.same_sum(order))
            out += other - same
        return out

    orders = [list(range(t.n)) for t in varied]
    seen = gap(orders) - 1e-9
    lookups = sum(len(t.same) for t in varied)
    shuffles = max(MIN_SHUFFLES, min(SHUFFLES, MAX_LOOKUPS // lookups))
    rng = random.Random(0)  # noqa: S311 - a fixed, reproducible shuffle, not a secret
    as_far = 0
    for _ in range(shuffles):
        for order in orders:
            rng.shuffle(order)
        as_far += gap(orders) >= seen
    return (as_far + 1) / (shuffles + 1)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def variation(
    executions: Sequence[Any],
    trace_gaps: dict[str, str],
    usage: dict[str, dict[str, Any]],
    steps: dict[str, tuple[str, ...]],
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    """For the run, and by case key. Every scenario counts once, however often it was tried.

    `repeats` has the pairs with the same words, over every scenario tried twice or more. `rewordings`
    compares them with the pairs with other words, over the scenarios that have both. A try that
    ended in an error is left out, and one whose trace has gaps gives no steps and no tokens."""
    seen: dict[str, dict[str | None, dict[str, list[Any]]]] = defaultdict(dict)
    for e in sorted(executions, key=lambda e: getattr(e, "repeat_index", 0)):
        wording = (getattr(e, "case_snapshot", None) or {}).get("wording")
        tried = seen[e.case_key].setdefault(wording, {m: [] for m in MEASURES})
        if e.status in ("passed", "failed"):
            tried["verdict"].append(e.status == "passed")
        if e.status in ("passed", "failed", "inconclusive") and e.trace_id and e.trace_id not in trace_gaps:
            tried["steps"].append(steps.get(e.trace_id, ()))
            u = usage.get(e.trace_id) or {}
            if u.get("input_tokens") is not None or u.get("output_tokens") is not None:
                tried["tokens"].append((u.get("input_tokens") or 0) + (u.get("output_tokens") or 0))

    repeats: dict[str, list[float]] = {m: [] for m in MEASURES}
    reworded: dict[str, list[Tries]] = {m: [] for m in MEASURES}
    cases: dict[str, dict[str, Any]] = {}
    written, other_words = [0, 0], [0, 0]
    missed = []
    for key, wordings in sorted(seen.items()):
        case: dict[str, Any] = {}
        for m in MEASURES:
            t = Tries(APART[m], [w[m][:MAX_TRIES] for w in wordings.values()])
            if t.same:
                same = _mean([t.apart[i][j] for i, j in t.same])
                repeats[m].append(same)
                case[m] = {"same_words": same}
                if t.others:
                    reworded[m].append(t)
                    case[m]["other_words"] = t.means(t.same_sum(range(t.n)))[1]
        out: dict[str, Any] = {"variation": case} if case else {}
        if len(wordings) > 1:
            out["wordings"] = rows = [
                {
                    "wording": name,
                    "passed": sum(w["verdict"]),
                    "conclusive": len(w["verdict"]),
                    "tool_calls": _mean([len(s) for s in w["steps"]]) if w["steps"] else None,
                    "tokens": _mean(w["tokens"]) if w["tokens"] else None,
                }
                for name, w in wordings.items()
            ]
            for r in rows:
                into = written if r["wording"] is None else other_words
                into[0] += r["passed"]
                into[1] += r["conclusive"]
            as_written = next((r for r in rows if r["wording"] is None), None)
            if as_written and as_written["passed"] == as_written["conclusive"] > 0:
                missed += [{"case_key": key, **r} for r in rows if r["passed"] < r["conclusive"]]
        cases[key] = out

    run: dict[str, Any] = {}
    if any(repeats.values()):
        run["repeats"] = {m: {"same_words": _mean(v), "scenarios": len(v)} for m, v in repeats.items() if v}
    if any(len(w) > 1 for w in seen.values()):
        compared = {}
        for m, ts in reworded.items():
            if ts:
                means = [t.means(t.same_sum(range(t.n))) for t in ts]
                compared[m] = {
                    "same_words": _mean([s for s, _ in means]),
                    "other_words": _mean([o for _, o in means]),
                    "chance": _chance(ts),
                    "scenarios": len(ts),
                }
        run["rewordings"] = {
            "scenarios": sum(len(w) > 1 for w in seen.values()),
            "as_written": {"passed": written[0], "conclusive": written[1]},
            "in_other_words": {"passed": other_words[0], "conclusive": other_words[1]},
            # passed every try as written, and not every try in these words
            "only_in_other_words": missed[:50],
            **compared,
        }
    _edits.cache_clear()
    return run or None, cases
