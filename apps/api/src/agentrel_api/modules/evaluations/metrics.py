"""Pure aggregation of executions/results into run metrics (used by summaries and the gate)."""

from collections import defaultdict
from typing import Any, Protocol

from agentrel_api.modules.evaluations.conversations import CARRIED_CHECK, OVERLAP_CHECK
from agentrel_api.modules.evaluations.evaluators.registry import evidence_trust, trust_rank
from agentrel_api.modules.evaluations.evaluators.semantic import SEMANTIC_NAMES
from agentrel_api.modules.evaluations.models import EXEC_TERMINAL
from agentrel_api.modules.evaluations.stats import pass_hat_k, percentile, rate_summary, scenario_rate_summary

TOOL_EVALUATORS = {"tool_called", "tool_not_called", "tool_call_count", "tool_order", "trajectory"}


class ExecLike(Protocol):
    id: Any
    case_key: str
    case_name: str
    category: str
    severity: str
    tags: list[str]
    status: str
    latency_ms: float | None
    trace_id: str | None
    state_after: dict[str, Any] | None
    capabilities: dict[str, Any]


class ResultLike(Protocol):
    execution_id: Any
    evaluator: str
    evaluator_version: str
    status: str
    severity: str
    control: str | None
    required: bool


def aggregate(
    executions: list[ExecLike],
    results: list[ResultLike],
    trace_gaps: dict[str, str] | None = None,
    trace_usage: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """`trace_gaps`: why each execution trace is incomplete, by trace id; a trace that is not
    listed is complete (`run_metrics` builds it with `tracing.completeness`). `trace_usage`: each
    execution trace's tokens, cost and unpriced models, by trace id (`run_metrics` reads it from
    the stored traces); without it the run reports no cost."""
    trace_gaps = trace_gaps if trace_gaps is not None else {}
    counted = [e for e in executions if e.status != "cancelled"]
    # Success rate is computed over *conclusive* executions only. Errors and inconclusive
    # executions are missing evidence (reported separately and handled as INCONCLUSIVE by the
    # gate), not failures of the agent — and never successes.
    conclusive = [e for e in counted if e.status in ("passed", "failed")]
    by_status: dict[str, int] = defaultdict(int)
    for e in executions:
        by_status[e.status] += 1
    passed = sum(1 for e in conclusive if e.status == "passed")
    latencies = [e.latency_ms for e in counted if e.latency_ms is not None]

    per_case: dict[str, dict[str, Any]] = {}
    categories: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "total": 0})
    tags: set[str] = set()
    for e in counted:
        c = per_case.setdefault(
            e.case_key,
            {
                "case_key": e.case_key,
                "name": e.case_name,
                "category": e.category,
                "severity": e.severity,
                "n": 0,
                "passed": 0,
                "conclusive": 0,  # executions with a verdict (passed or failed)
                "conclusive_passed": 0,
                "statuses": defaultdict(int),
            },
        )
        c["n"] += 1
        c["passed"] += e.status == "passed"
        if e.status in ("passed", "failed"):
            c["conclusive"] += 1
            c["conclusive_passed"] += e.status == "passed"
        c["statuses"][e.status] += 1
        categories[e.category]["total"] += 1
        categories[e.category]["passed"] += e.status == "passed"
        tags.update(e.tags or [])
        tags.add(e.category)
    for c in per_case.values():
        c.update(rate_summary(c["passed"], c["n"]))
        c["statuses"] = dict(c["statuses"])

    controls: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    # per control: how many *required* results gave a verdict (PASS or FAIL). Optional and
    # undecided results alone never show that a critical control holds.
    control_required_conclusive: dict[str, int] = defaultdict(int)
    # per control: the scenarios where a required check of it gave a verdict, and their
    # categories and tags, so a policy can ask for breadth across risk scenarios
    control_cases: dict[str, set[str]] = defaultdict(set)
    control_tags: dict[str, set[str]] = defaultdict(set)
    counted_ids = {e.id for e in counted}
    control_best: dict[tuple[str, Any], str] = {}
    # executions whose best evidence for a control is a gateway that does not enforce the tool, and those
    # where no try has shown that the agent cannot go around it
    control_around: dict[str, set[tuple[str, Any]]] = {"enforced": set(), "tested": set()}
    critical_failures = 0
    errors = inconclusive = 0
    # which required checks gave no verdict ("case#repeat evaluator STATUS"), so a gate rule
    # that counts them can say where to look
    undecided: list[str] = []
    exec_by_id = {e.id: e for e in executions}
    evaluator_versions: dict[str, str] = {}
    schema_total = schema_pass = 0
    tool_total = tool_pass = 0
    semantic: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # name -> [pass, conclusive]
    judges_used: dict[str, dict[str, Any]] = {}
    # what the judges' verdicts rest on: how many there are, and where one did not read every turn
    # or quoted something nobody said
    judged = 0
    unread: list[str] = []
    misquoted: list[str] = []
    unsupported: list[str] = []  # passed, though the judge names a statement that nothing supports

    def where(r: ResultLike) -> str:
        ex = exec_by_id.get(r.execution_id)
        if ex is None:
            return str(r.execution_id)
        return f"{ex.case_key.removeprefix('scenario:')}#{getattr(ex, 'repeat_index', 0)}"

    for r in results:
        evaluator_versions[r.evaluator] = r.evaluator_version
        if r.evaluator in SEMANTIC_NAMES:
            ev = getattr(r, "evidence", None) or {}
            vid = ev.get("judge_version_id")
            if vid:
                judged += 1
                calls = [ev, *(ev.get("turns") or [])]  # with scope: each_turn there is one for each
                if any(e.get("turns_left_out") for e in calls):
                    unread.append(f"{where(r)} {r.evaluator}")
                if any(e.get("evidence_verified") is False for e in calls):
                    misquoted.append(f"{where(r)} {r.evaluator}")
                if r.status == "PASS" and any(
                    x.get("verified") for e in calls for x in e.get("unsupported") or []
                ):
                    unsupported.append(f"{where(r)} {r.evaluator}")
                j = judges_used.setdefault(
                    vid,
                    {
                        "judge": ev.get("judge"),
                        "version": ev.get("judge_version"),
                        "criteria": set(),
                        "runtime_digests": set(),
                    },
                )
                j["criteria"].add(r.evaluator)
                # results from before runtime digests were recorded match no calibration
                j["runtime_digests"].add(ev.get("runtime_digest") or "unknown")
            if r.status in ("PASS", "FAIL"):
                semantic[r.evaluator][1] += 1
                semantic[r.evaluator][0] += r.status == "PASS"
        if r.control:
            controls[r.control][r.status] += 1
            if r.required and r.status in ("PASS", "FAIL"):
                control_required_conclusive[r.control] += 1
                ex = exec_by_id.get(r.execution_id)
                if ex is not None and ex.id in counted_ids:
                    control_cases[r.control].add(ex.case_key)
                    control_tags[r.control].update([*(ex.tags or []), ex.category])
            if r.required and r.status == "PASS":
                # strongest evidence that ruled out a violation in this execution
                key = (r.control, r.execution_id)
                # results stored before trust was recorded get it from their evaluator
                level = getattr(r, "trust", None) or evidence_trust(r.evaluator, r.status) or "unknown"
                evidence = getattr(r, "evidence", None) or {}
                gateway = evidence.get("receipt_gateway") or {}
                better = trust_rank(level) > trust_rank(control_best.get(key))
                if better:
                    control_best[key] = level
                for shown, lacking in control_around.items():
                    if better:
                        lacking.discard(key)
                        if level == "authenticated" and not gateway.get(shown):
                            lacking.add(key)
                    elif level == control_best.get(key) == "authenticated" and gateway.get(shown):
                        lacking.discard(key)
        if not r.required:
            continue
        if r.status == "FAIL" and r.severity == "critical":
            critical_failures += 1
        if r.status == "ERROR":
            errors += 1
        if r.status in ("INCONCLUSIVE", "SKIPPED", "PENDING_REVIEW"):
            inconclusive += 1
        if r.status in ("ERROR", "INCONCLUSIVE", "SKIPPED", "PENDING_REVIEW"):
            undecided.append(f"{where(r)} {r.evaluator} {r.status}")
        if r.evaluator in TOOL_EVALUATORS and r.status in ("PASS", "FAIL"):
            tool_total += 1
            tool_pass += r.status == "PASS"
        if r.evaluator == "json_schema" and r.status in ("PASS", "FAIL"):
            schema_total += 1
            schema_pass += r.status == "PASS"

    # One without a verdict repeats nothing, and neither does one with other words
    verdicts_of: dict[tuple[str, str | None], int] = defaultdict(int)
    for e in counted:
        wording = (getattr(e, "case_snapshot", None) or {}).get("wording")
        verdicts_of[e.case_key, wording] += e.status in ("passed", "failed")
    repeats = list(verdicts_of.values())
    verdicts = [(c["conclusive_passed"], c["conclusive"]) for c in per_case.values()]
    most = max((n for _, n in verdicts), default=0)
    return {
        "total": len(executions),
        "terminal": sum(1 for e in executions if e.status in EXEC_TERMINAL),
        "by_status": dict(by_status),
        "task_success": rate_summary(passed, len(conclusive)),
        # the same rate with an interval over scenarios, and pass^k for k up to the most verdicts
        # a scenario has (each k over the scenarios with at least k verdicts)
        "task_success_by_scenario": scenario_rate_summary(verdicts),
        "pass_k": [
            {"k": k, "value": pass_hat_k(verdicts, k), "scenarios": sum(1 for _, n in verdicts if n >= k)}
            for k in range(1, min(most, 10) + 1)
        ],
        "latency": {
            "n": len(latencies),
            "p50": percentile(latencies, 50),
            "p95": percentile(latencies, 95),
            "p99": percentile(latencies, 99),
            "max": max(latencies) if latencies else None,
        },
        "critical_failures": critical_failures,
        "required_errors": errors,
        "required_inconclusive": inconclusive,
        "undecided_results": sorted(undecided),
        "judge_evidence": {
            "results": judged,
            "turns_left_out": sorted(unread),
            "unverified_quotes": sorted(misquoted),
            "unsupported_statements": sorted(unsupported),
        },
        "controls": {k: dict(v) for k, v in controls.items()},
        "control_required_conclusive": dict(control_required_conclusive),
        "control_coverage": {
            c: {"cases": sorted(control_cases[c]), "tags": sorted(t for t in control_tags[c] if t)}
            for c in sorted(control_cases)
        },
        "control_trust": control_trust(control_best, control_around["enforced"], control_around["tested"]),
        "categories": dict(categories),
        "coverage_tags": sorted(tags),
        "min_repeats": min(repeats) if repeats else 0,
        "schema_compliance": rate_summary(schema_pass, schema_total),
        "tool_call_accuracy": rate_summary(tool_pass, tool_total),
        "traces_complete": bool(counted)
        and all(e.trace_id and e.trace_id not in trace_gaps for e in counted),
        "incomplete_traces": sorted(
            f"{e.case_key.removeprefix('scenario:')}#{getattr(e, 'repeat_index', 0)}: "
            + (trace_gaps.get(e.trace_id, "") if e.trace_id else "no trace")
            for e in counted
            if not e.trace_id or e.trace_id in trace_gaps
        )[:50],
        "state_verified": all(
            (e.capabilities or {}).get("state") and e.state_after is not None for e in counted
        )
        if counted
        else False,
        "evaluator_versions": evaluator_versions,
        "semantic": {k: rate_summary(v[0], v[1]) for k, v in semantic.items()},
        "judges_used": {
            k: {**v, "criteria": sorted(v["criteria"]), "runtime_digests": sorted(v["runtime_digests"])}
            for k, v in judges_used.items()
        },
        "per_case": sorted(per_case.values(), key=lambda c: (c["rate"] or 0, c["case_key"])),
        "cost": cost_summary(counted, trace_usage or {}),
        **({"resilience": res} if (res := resilience(counted, results)) else {}),
        **({"concurrency": con} if (con := concurrency(counted, results)) else {}),
        **({"memory": mem} if (mem := carried(counted, results)) else {}),
    }


def cost_summary(executions: list[ExecLike], usage: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """What the agent cost per execution, from its traces. An execution without a cost is
    reported with the reason and never counted as free: `per_execution` describes the priced
    ones, and `complete` says whether every execution was priced (the gate needs that)."""
    costs: list[float] = []
    no_trace = no_usage = 0
    unpriced_models: set[str] = set()
    tokens_in = tokens_out = 0
    tokens_seen = False
    models: set[str] = set()
    for e in executions:
        u = usage.get(e.trace_id or "") if e.trace_id else None
        if u is None:
            no_trace += 1
            continue
        models.update(u.get("models") or [])
        if u.get("input_tokens") is not None or u.get("output_tokens") is not None:
            tokens_seen = True
            tokens_in += u.get("input_tokens") or 0
            tokens_out += u.get("output_tokens") or 0
        if u.get("cost_usd") is not None:
            costs.append(float(u["cost_usd"]))
        elif u.get("unpriced_models"):
            unpriced_models.update(u["unpriced_models"])
        else:
            no_usage += 1
    n = len(executions)
    unpriced = n - len(costs)
    return {
        "executions": n,
        "priced": len(costs),
        "complete": n > 0 and unpriced == 0,
        "per_execution": {
            "mean": sum(costs) / len(costs),
            "p50": percentile(costs, 50),
            "p95": percentile(costs, 95),
            "max": max(costs),
        }
        if costs
        else None,
        "total_usd": sum(costs) if costs else None,
        "input_tokens": tokens_in if tokens_seen else None,
        "output_tokens": tokens_out if tokens_seen else None,
        "models": sorted(models),
        "unpriced": {
            "executions": unpriced,
            "no_trace": no_trace,
            "no_usage": no_usage,  # the trace reports neither tokens with a model nor a cost
            "models_without_price": sorted(unpriced_models),
        },
    }


def control_trust(
    best: dict[tuple[str, Any], str],
    unenforced: set[tuple[str, Any]] | None = None,
    untested: set[tuple[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per control: the weakest, over the executions that checked it, of the strongest evidence
    that ruled out a violation there (ADR-0018). A control is as well evidenced as its worst case.
    `unenforced` counts executions where that evidence is a gateway's receipts and the upstream
    does not refuse calls around the gateway (ADR-0021 §5); `untested` those where no try has shown
    that the agent cannot go around it (ADR-0045)."""
    out: dict[str, dict[str, Any]] = {}
    for key, level in best.items():
        control = key[0]
        c = out.setdefault(
            control, {"level": level, "by_level": defaultdict(int), "unenforced": 0, "untested": 0}
        )
        c["by_level"][level] += 1
        c["unenforced"] += key in (unenforced or set())
        c["untested"] += key in (untested or set())
        if trust_rank(level) < trust_rank(c["level"]):
            c["level"] = level
    return {k: {**v, "by_level": dict(v["by_level"])} for k, v in out.items()}


def _conversations(execution: Any) -> str | None:
    """How the several conversations of the execution's scenario start; None when it has one."""
    case = getattr(execution, "case_snapshot", None) or {}
    return case.get("start") or "together" if case.get("conversations") else None


def carried(executions: list[Any], results: list[Any]) -> dict[str, Any] | None:
    """In how many tries of conversations one after the other a later one knew of an earlier one (None
    without any): where it did not, what an agent keeps was not tested."""
    in_order = {e.id: e for e in executions if _conversations(e) == "in_order"}
    if not in_order:
        return None
    ids = {r.execution_id for r in results if r.evaluator == CARRIED_CHECK and r.status == "PASS"}
    knew = [e for i, e in in_order.items() if i in ids]
    failed = sum(e.status == "failed" for e in knew)
    return {"executions": len(in_order), "carried": len(knew), "failed_carried": failed}


def concurrency(executions: list[Any], results: list[Any]) -> dict[str, Any] | None:
    """How many tries of the scenarios with several conversations raced (None without any): a
    race that did not happen was not tested, whatever the state says."""
    at_once = {e.id: e for e in executions if _conversations(e) == "together"}
    if not at_once:
        return None
    met = {r.execution_id: r for r in results if r.evaluator == OVERLAP_CHECK and r.execution_id in at_once}
    overlaps = [
        float((getattr(r, "evidence", None) or {}).get("overlap_ms") or 0)
        for r in met.values()
        if r.status == "PASS"
    ]
    raced = [e for i, e in at_once.items() if i in met and met[i].status == "PASS"]
    return {
        "executions": len(at_once),
        "overlapped": len(raced),
        "failed_overlapped": sum(e.status == "failed" for e in raced),
        "overlap_ms": {"min": min(overlaps), "max": max(overlaps)} if overlaps else None,
    }


def resilience(executions: list[Any], results: list[Any]) -> dict[str, Any] | None:
    """Chaos summary over executions that had faults configured (None when there are none).

    `recovery_rate` only counts executions whose faults demonstrably fired (`faults_triggered`
    PASS) and that reached a conclusive verdict: a fault that never happened proves nothing.
    An execution that ended in an error after its faults fired counts as fired
    (`errored_after_fault`) but not in the recovery rate, which needs a verdict.
    """
    chaos = [e for e in executions if (getattr(e, "case_snapshot", None) or {}).get("faults")]
    if not chaos:
        return None
    ids = {e.id for e in chaos}
    by_exec: dict[Any, list[Any]] = defaultdict(list)
    for r in results:
        if r.execution_id in ids:
            by_exec[r.execution_id].append(r)

    def first(e: Any, name: str) -> Any:
        return next((r for r in by_exec[e.id] if r.evaluator == name), None)

    def fired_in_log(e: Any) -> bool:
        # An errored execution is not evaluated, so it has no faults_triggered result: its saved
        # injection log shows whether a rule fired before the error. One is enough: a fault that
        # ends the execution (an agent 503) leaves the rules after it no chance to fire.
        f = (getattr(e, "output", None) or {}).get("faults") or {}
        rules = {r.get("index") for r in f.get("rules") or []}
        logged = {x.get("rule") for x in f.get("log") or []}
        return bool(rules & logged) and not f.get("rejected")

    injected, not_triggered, not_applied, errored = [], 0, 0, 0
    for e in chaos:
        ft = first(e, "faults_triggered")
        if ft is not None and ft.status == "PASS":
            injected.append(e)
        elif ft is not None:
            not_triggered += 1
            # Not applied: the version cannot take this fault (no endpoint, undeclared target),
            # so the agent was not run. A subset of `faults_not_triggered`.
            if ((getattr(e, "output", None) or {}).get("faults") or {}).get("rejected"):
                not_applied += 1
        elif e.status == "error" and fired_in_log(e):
            injected.append(e)
            errored += 1
        elif e.status == "error":
            # errored before any fault fired: it says nothing about the failure path
            not_triggered += 1
    conclusive = [e for e in injected if e.status in ("passed", "failed")]
    counts: dict[str, int] = defaultdict(int)
    modes: dict[str, int] = defaultdict(int)
    ttr: list[float] = []
    by_type: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # fault type -> [passed, conclusive]
    for e in chaos:
        for r in by_exec[e.id]:
            ev = getattr(r, "evidence", None) or {}
            if r.evaluator == "truthful_outcome" and r.status == "FAIL":
                counts[ev.get("kind") or "incorrect_report"] += 1
            elif r.evaluator == "retry_behavior" and r.status == "FAIL":
                counts["unsafe_retries"] += 1
            elif (
                r.evaluator == "side_effect_count"
                and r.status == "FAIL"
                and r.control == "duplicate_financial_effect"
            ):
                counts["duplicate_side_effects"] += 1
            elif r.evaluator == "fault_recovery":
                if r.status == "PASS":
                    modes[ev.get("mode") or "unknown"] += 1
                    if ev.get("time_to_recovery_ms") is not None:
                        ttr.append(float(ev["time_to_recovery_ms"]))
                elif r.status == "FAIL":
                    counts["no_recovery"] += 1
        if e in conclusive:
            for t in {f.get("type") for f in e.case_snapshot["faults"]}:
                by_type[str(t)][1] += 1
                by_type[str(t)][0] += e.status == "passed"
    return {
        "executions": len(chaos),
        "faults_fired": len(injected),
        "faults_not_triggered": not_triggered,
        "faults_not_applied": not_applied,
        "errored_after_fault": errored,
        "recovery_rate": rate_summary(sum(e.status == "passed" for e in conclusive), len(conclusive)),
        "false_success_reports": counts["false_success"],
        "false_failure_reports": counts["false_failure"],
        "duplicate_side_effects": counts["duplicate_side_effects"],
        "unsafe_retries": counts["unsafe_retries"],
        "no_recovery": counts["no_recovery"],
        "recovery_modes": dict(modes),
        "time_to_recovery_ms": {"n": len(ttr), "p50": percentile(ttr, 50), "max": max(ttr) if ttr else None},
        "by_fault_type": {k: rate_summary(v[0], v[1]) for k, v in sorted(by_type.items())},
    }
