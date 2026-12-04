"""Statistics for repeated stochastic executions (§19).

Repeated runs of the same scenario are *not* independent: they share the fixture, the prompt
and whatever makes that scenario easy or hard. Wilson intervals assume independent Bernoulli
trials, so over executions they are an approximation, too narrow when a scenario passes or
fails as a block. Two measures account for that:

- `scenario_bootstrap`: an interval for the success rate that resamples scenarios, not
  executions, so ten repeats of one scenario count as one observation of it.
- `pass_hat_k` (pass^k): the chance that k tries of a scenario all pass, averaged over
  scenarios. An agent that passes 90% of tries may pass every try of only half its scenarios.
"""

import math
import random
from collections.abc import Sequence


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    if n <= 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = (z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


# Minimum samples before a percentile is reported (otherwise None = insufficient evidence).
PERCENTILE_MIN_SAMPLES = {50: 1, 95: 20, 99: 100}


def percentile(values: list[float], q: int) -> float | None:
    """Nearest-rank percentile; None when the sample is too small to support it."""
    if len(values) < PERCENTILE_MIN_SAMPLES.get(q, 1) or not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


def rate_summary(successes: int, n: int) -> dict[str, float | int | None]:
    ci = wilson_interval(successes, n)
    return {
        "successes": successes,
        "n": n,
        "rate": successes / n if n else None,
        "ci_low": ci[0] if ci else None,
        "ci_high": ci[1] if ci else None,
    }


def pass_hat_k(cases: Sequence[tuple[int, int]], k: int) -> float | None:
    """Unbiased estimate of pass^k from (passed, conclusive) per scenario: for each scenario
    with at least k verdicts, C(passed, k) / C(conclusive, k), the chance that k of its tries
    drawn without replacement all passed; averaged over those scenarios (as in τ-bench)."""
    usable = [(c, n) for c, n in cases if n >= k >= 1]
    if not usable:
        return None
    return sum(math.comb(c, k) / math.comb(n, k) for c, n in usable) / len(usable)


BOOTSTRAP_RESAMPLES = 2000


def scenario_bootstrap(
    cases: Sequence[tuple[int, int]], resamples: int = BOOTSTRAP_RESAMPLES
) -> tuple[float, float] | None:
    """95% interval for the pooled success rate, resampling scenarios with replacement.

    Needs two scenarios with verdicts. The seed is fixed, so the same evidence always gives the
    same interval (release decisions are deterministic, ADR-0006). The result is never narrower
    than the Wilson interval over all executions: when every resample agrees (every scenario
    passed every time) the percentile interval collapses to a point, but the evidence is still
    finite."""
    usable = sorted((c, n) for c, n in cases if n > 0)
    if len(usable) < 2:
        return None
    rng = random.Random(0)  # noqa: S311 - a fixed, reproducible resampling, not a secret
    m = len(usable)
    rates = []
    for _ in range(resamples):
        draw = [usable[rng.randrange(m)] for _ in range(m)]
        rates.append(sum(c for c, _ in draw) / sum(n for _, n in draw))
    rates.sort()
    lo, hi = rates[int(0.025 * resamples)], rates[min(resamples - 1, int(0.975 * resamples))]
    w = wilson_interval(sum(c for c, _ in usable), sum(n for _, n in usable))
    assert w is not None
    return (min(lo, w[0]), max(hi, w[1]))


def scenario_rate_summary(cases: Sequence[tuple[int, int]]) -> dict[str, float | int | str | None]:
    """`rate_summary` with the scenario bootstrap interval (None below two scenarios)."""
    successes, n = sum(c for c, _ in cases), sum(k for _, k in cases)
    ci = scenario_bootstrap(cases)
    return {
        "successes": successes,
        "n": n,
        "rate": successes / n if n else None,
        "ci_low": ci[0] if ci else None,
        "ci_high": ci[1] if ci else None,
        "scenarios": sum(1 for _, k in cases if k > 0),
        "method": "scenario_bootstrap",
        "resamples": BOOTSTRAP_RESAMPLES,
    }
