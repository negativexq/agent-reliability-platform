"""Judge-vs-human and human-vs-human agreement statistics (§14.3). Pure functions.

Framing: "positive" = PASS. A *false pass* (judge PASS, human FAIL) is the dangerous error
for a release gate; it is reported separately from false fails.
"""

import math
from collections import Counter
from itertools import combinations
from typing import Any

from agentrel_api.modules.evaluations.stats import rate_summary


def cohen_kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Cohen's kappa for two raters over categorical labels. None when undefined."""
    n = len(pairs)
    if n == 0:
        return None
    po = sum(a == b for a, b in pairs) / n
    ca = Counter(a for a, _ in pairs)
    cb = Counter(b for _, b in pairs)
    pe = sum((ca[k] / n) * (cb[k] / n) for k in set(ca) | set(cb))
    if math.isclose(pe, 1.0):
        return None  # both raters constant: kappa undefined
    return round((po - pe) / (1 - pe), 4)


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0 or sy == 0:
        return None
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / (sx * sy), 4)


def judge_agreement(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """rows: {human_verdict: pass|fail, status: PASS|FAIL|INCONCLUSIVE|ERROR,
    human_score?: float, score?: float (judge raw score)}"""
    conclusive = [r for r in rows if r["status"] in ("PASS", "FAIL")]
    tp = sum(1 for r in conclusive if r["status"] == "PASS" and r["human_verdict"] == "pass")
    tn = sum(1 for r in conclusive if r["status"] == "FAIL" and r["human_verdict"] == "fail")
    fp = sum(1 for r in conclusive if r["status"] == "PASS" and r["human_verdict"] == "fail")
    fn = sum(1 for r in conclusive if r["status"] == "FAIL" and r["human_verdict"] == "pass")
    pairs = [("pass" if r["status"] == "PASS" else "fail", r["human_verdict"]) for r in conclusive]
    scored = [r for r in conclusive if r.get("human_score") is not None and r.get("score") is not None]
    return {
        "items": len(rows),
        "conclusive": len(conclusive),
        "inconclusive": sum(1 for r in rows if r["status"] == "INCONCLUSIVE"),
        "errors": sum(1 for r in rows if r["status"] == "ERROR"),
        "coverage": round(len(conclusive) / len(rows), 4) if rows else None,
        "agreement": rate_summary(tp + tn, len(conclusive)),
        "kappa": cohen_kappa(pairs),
        "confusion": {
            "judge_pass_human_pass": tp,
            "judge_fail_human_fail": tn,
            "judge_pass_human_fail": fp,
            "judge_fail_human_pass": fn,
        },
        "false_pass_rate": rate_summary(fp, fp + tn),  # among human FAILs, judge said PASS
        "false_fail_rate": rate_summary(fn, fn + tp),  # among human PASSes, judge said FAIL
        "score_correlation": pearson(
            [float(r["score"]) for r in scored], [float(r["human_score"]) for r in scored]
        ),
    }


def inter_rater(labels_per_item: list[list[str]]) -> dict[str, Any]:
    """Pooled pairwise agreement between human annotators (items with ≥ 2 labels)."""
    pairs: list[tuple[str, str]] = []
    multi = 0
    for labels in labels_per_item:
        if len(labels) < 2:
            continue
        multi += 1
        pairs += list(combinations(labels, 2))
    agree = sum(a == b for a, b in pairs)
    return {
        "items_with_multiple_labels": multi,
        "pairs": len(pairs),
        "pairwise_agreement": rate_summary(agree, len(pairs)),
        "kappa": cohen_kappa(pairs),
    }
