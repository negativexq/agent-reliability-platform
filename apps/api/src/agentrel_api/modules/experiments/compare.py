"""Baseline vs candidate comparison (§18). Pure functions over run bundles.

Never declares a "winner": it reports per-dimension differences (quality, reliability,
latency, cost) and whether each difference is distinguishable from sampling noise.
"""

from collections import defaultdict
from typing import Any


def _ci_overlap(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool | None:
    if not a or not b or a.get("ci_low") is None or b.get("ci_low") is None:
        return None
    return not (a["ci_high"] < b["ci_low"] or b["ci_high"] < a["ci_low"])


def _rate_row(name: str, a: dict[str, Any] | None, b: dict[str, Any] | None) -> dict[str, Any]:
    ra, rb = (a or {}).get("rate"), (b or {}).get("rate")
    delta = None if ra is None or rb is None else round(rb - ra, 4)
    overlap = _ci_overlap(a, b)
    if delta is None:
        verdict = "unknown"
    elif delta == 0:
        verdict = "unchanged"
    elif overlap:
        verdict = "within_noise"
    else:
        verdict = "improved" if delta > 0 else "regressed"
    return {
        "metric": name,
        "kind": "rate",
        "better": "higher",
        "baseline": a,
        "candidate": b,
        "delta": delta,
        "verdict": verdict,
    }


# Latency is a single sample statistic without an interval: changes smaller than this are noise.
LATENCY_NOISE_REL, LATENCY_NOISE_ABS_MS = 0.10, 5.0
# A mean cost per execution moves with the replies' length: changes under this share are noise.
COST_NOISE_REL = 0.10


def _cost_row(a: dict[str, Any] | None, b: dict[str, Any] | None) -> dict[str, Any]:
    """Mean cost per execution. Compared only when every execution on both sides has a cost: a
    mean over the priced part of a run is not the run's cost (unknown is not zero)."""
    row = _count_row(
        "agent_cost_usd",
        a["per_execution"]["mean"] if a and a.get("complete") else None,
        b["per_execution"]["mean"] if b and b.get("complete") else None,
    )
    if row["verdict"] == "unknown":
        missing = [side for side, c in (("baseline", a), ("candidate", b)) if not (c and c.get("complete"))]
        row["note"] = (
            f"{' and '.join(missing)} cost unknown: an execution has no cost (a model without a price, "
            "or no token usage in its trace); unknown is not zero"
        )
    elif row["delta"] and abs(row["delta"]) <= COST_NOISE_REL * abs(row["baseline"]):
        row["verdict"] = "within_noise"
    return row


def _count_row(name: str, a: float | None, b: float | None, better: str = "lower") -> dict[str, Any]:
    if a is None or b is None:
        return {
            "metric": name,
            "kind": "value",
            "better": better,
            "baseline": a,
            "candidate": b,
            "delta": None,
            "verdict": "unknown",
        }
    delta = round(b - a, 4)
    good = delta < 0 if better == "lower" else delta > 0
    verdict = "unchanged" if delta == 0 else ("improved" if good else "regressed")
    if (
        name.startswith("latency")
        and delta != 0
        and abs(delta) <= max(LATENCY_NOISE_REL * abs(a), LATENCY_NOISE_ABS_MS)
    ):
        verdict = "within_noise"
    return {
        "metric": name,
        "kind": "value",
        "better": better,
        "baseline": a,
        "candidate": b,
        "delta": delta,
        "verdict": verdict,
    }


def comparability(base: dict[str, Any], cand: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Returns (reasons the runs are not comparable, case keys present on one side only)."""
    reasons: list[str] = []
    for side, b in (("baseline", base), ("candidate", cand)):
        if b["run"]["status"] != "completed":
            reasons.append(f"{side} run is {b['run']['status']}")
    for side, b in (("baseline", base), ("candidate", cand)):
        if b["run"].get("mode") == "mutation":
            reasons.append(f"{side} run is a behavioural mutation run (modified agent config)")
    if (base["run"].get("faults") or []) != (cand["run"].get("faults") or []):
        reasons.append("runs use different fault profiles (chaos overlay)")
    if base["run"].get("dataset_version_id") != cand["run"].get("dataset_version_id"):
        reasons.append("different dataset versions")
    da, db_ = base["case_digests"], cand["case_digests"]
    only = sorted(set(da) ^ set(db_))
    if only:
        reasons.append(f"{len(only)} case(s) exist in only one run")
    changed = sorted(k for k in set(da) & set(db_) if da[k] != db_[k])
    if changed:
        reasons.append(f"{len(changed)} case(s) use different scenario versions: {changed[:5]}")
    ea, eb = base["metrics"].get("evaluator_versions", {}), cand["metrics"].get("evaluator_versions", {})
    diff_eval = sorted(k for k in set(ea) & set(eb) if ea[k] != eb[k])
    if diff_eval:
        reasons.append(
            f"incompatible evaluator versions: {', '.join(f'{k} {ea[k]}≠{eb[k]}' for k in diff_eval)}"
        )
    ra, rb = base["repeats"], cand["repeats"]
    diff_rep = sorted(k for k in set(ra) & set(rb) if ra[k] != rb[k])
    if diff_rep:
        reasons.append(f"{len(diff_rep)} case(s) ran a different number of repeats")
    return reasons, only


def _verdict_rate(x: dict[str, Any]) -> float | None:
    """Pass rate over the executions that reached a verdict. An inconclusive execution did not
    fail: counted as one, a baseline that could not be verified would make every scenario of
    the candidate "newly passing"."""
    if "conclusive" not in x:
        return x.get("rate")
    return x["conclusive_passed"] / x["conclusive"] if x["conclusive"] else None


def classify(b: dict[str, Any] | None, c: dict[str, Any] | None) -> str:
    if b is None or c is None:
        return "incomparable"
    rb, rc = _verdict_rate(b), _verdict_rate(c)
    if rb is None or rc is None:
        return "inconclusive"
    if rb == 1 and rc < 1:
        return "newly_failing"
    if rb < 1 and rc == 1:
        return "newly_passing"
    if rc < rb:
        return "regression"
    if rc > rb:
        return "improvement"
    return "unchanged"


def compare(base: dict[str, Any], cand: dict[str, Any]) -> dict[str, Any]:
    reasons, only = comparability(base, cand)
    ma, mb = base["metrics"], cand["metrics"]
    la, lb = ma["latency"], mb["latency"]
    overall = [
        _rate_row("task_success", ma["task_success"], mb["task_success"]),
        _rate_row("tool_call_accuracy", ma.get("tool_call_accuracy"), mb.get("tool_call_accuracy")),
        _count_row("critical_failures", ma["critical_failures"], mb["critical_failures"]),
        _count_row("execution_errors", ma["by_status"].get("error", 0), mb["by_status"].get("error", 0)),
        _count_row("inconclusive_results", ma["required_inconclusive"], mb["required_inconclusive"]),
        _count_row("latency_p50_ms", la["p50"], lb["p50"]),
        _count_row("latency_p95_ms", la["p95"], lb["p95"]),
        _count_row("latency_max_ms", la["max"], lb["max"]),
    ]
    for name in sorted(set(ma.get("semantic", {})) | set(mb.get("semantic", {}))):
        overall.append(
            _rate_row(f"semantic:{name}", ma.get("semantic", {}).get(name), mb.get("semantic", {}).get(name))
        )
    cost = _cost_row(ma.get("cost"), mb.get("cost"))
    overall.append(cost)
    overall.append(_count_row("evaluation_model_tokens", base["eval_tokens"], cand["eval_tokens"]))

    cats = sorted(set(ma["categories"]) | set(mb["categories"]))
    categories = []
    for c in cats:
        a, b = ma["categories"].get(c), mb["categories"].get(c)
        categories.append(
            {
                "category": c,
                "baseline": {"passed": a["passed"], "total": a["total"], "rate": a["passed"] / a["total"]}
                if a
                else None,
                "candidate": {"passed": b["passed"], "total": b["total"], "rate": b["passed"] / b["total"]}
                if b
                else None,
            }
        )

    pa = {c["case_key"]: c for c in ma["per_case"]}
    pb = {c["case_key"]: c for c in mb["per_case"]}
    cases = []
    for key in sorted(set(pa) | set(pb)):
        a, b = pa.get(key), pb.get(key)
        cases.append(
            {
                "case_key": key,
                "name": (a or b or {}).get("name"),
                "category": (a or b or {}).get("category"),
                "severity": (a or b or {}).get("severity"),
                "baseline": {"rate": a["rate"], "passed": a["passed"], "n": a["n"], "statuses": a["statuses"]}
                if a
                else None,
                "candidate": {
                    "rate": b["rate"],
                    "passed": b["passed"],
                    "n": b["n"],
                    "statuses": b["statuses"],
                }
                if b
                else None,
                "classification": classify(a, b),
                "critical_failures": {
                    "baseline": base["case_critical"].get(key, 0),
                    "candidate": cand["case_critical"].get(key, 0),
                },
            }
        )
    counts: dict[str, int] = defaultdict(int)
    for c in cases:
        counts[c["classification"]] += 1

    controls = []
    for ctrl in sorted(set(ma["controls"]) | set(mb["controls"])):
        controls.append(
            {
                "control": ctrl,
                "baseline_fail": ma["controls"].get(ctrl, {}).get("FAIL", 0),
                "candidate_fail": mb["controls"].get(ctrl, {}).get("FAIL", 0),
            }
        )

    ts = overall[0]
    return {
        "comparable": not reasons,
        "reasons": reasons,
        "one_sided_cases": only,
        "overall": overall,
        "categories": categories,
        "cases": cases,
        "classification_counts": dict(counts),
        "controls": controls,
        "tradeoff": {
            "quality": ts["verdict"],
            "reliability": "regressed"
            if mb["critical_failures"] > ma["critical_failures"]
            else "improved"
            if mb["critical_failures"] < ma["critical_failures"]
            else "unchanged",
            "latency": overall[5]["verdict"],
            "cost": cost["verdict"],
            "note": "No single winner is declared: weigh quality, reliability, latency "
            "and cost for your context.",
        },
    }
