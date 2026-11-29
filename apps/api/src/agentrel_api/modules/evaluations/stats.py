"""Statistics for repeated stochastic executions (§19).

Repeated runs of the same scenario are *not* guaranteed independent (shared model state,
caching, identical fixtures). Wilson intervals assume independent Bernoulli trials, so they
are reported as an approximation of uncertainty, not as a guarantee.
"""

import math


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
