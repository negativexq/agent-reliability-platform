"""Deterministic policy evaluation: (policy, metrics, context) -> per-rule results."""

from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from agentrel_api.modules.evaluations.evaluators.registry import trust_rank
from agentrel_api.modules.evaluations.stats import pass_hat_k, wilson_interval
from agentrel_api.modules.policies.schema import (
    FUTURE_METRICS,
    RISK_RANK,
    PolicyDefinition,
)

RuleStatus = Literal["PASS", "FAIL", "MISSING_EVIDENCE", "INCONCLUSIVE", "NOT_APPLICABLE"]


@dataclass
class RuleResult:
    rule: str
    category: str
    status: RuleStatus
    severity: str
    expected: Any
    actual: Any
    explanation: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PolicyContext:
    agent_risk_level: str
    release_artifact_digest: str
    version_artifact_digest: str
    release_agent_version_id: str
    runs: list[dict[str, Any]]  # {id, status, agent_version_id, total, terminal, provenance}
    baseline: dict[str, Any] | None = None  # metrics of the baseline run
    # {comparable, reasons, candidate_run_id, candidate: metrics of the matching candidate run}
    baseline_comparison: dict[str, Any] | None = None
    # judge_version_id -> {"runs": [latest-first calibration metrics]} (judges.service)
    judge_calibration: dict[str, dict[str, Any]] = field(default_factory=dict)
    # latest completed trace mutation run over the evaluated runs: {id, score, killed, survived}
    mutation: dict[str, Any] | None = None
    # the categories the policy lists, over the latest trace and behavioural mutation run of every
    # evaluated run: {category: {killed, survived, errors, score, survivors, mutation_run_ids}}
    mutation_categories: dict[str, dict[str, Any]] = field(default_factory=dict)
    # {"coverage": {category: status}, "findings": {severity: n}, "guardrail_policy": digest,
    #  "canary_scans": [{run_id, planted, scans}], only when the policy requires them,
    #  "tool_definitions": `model_proxy.tools.policy_context`, likewise}
    security: dict[str, Any] | None = None
    # runs of the version that are not part of the release (`releases.service.other_runs`), only
    # when the policy requires them all
    other_runs: dict[str, Any] | None = None
    # what the version's gateway says about its tools (`gateways.health.work_shown`), only when the policy
    # requires it
    work_shown: dict[str, Any] | None = None
    # the artifact's last withdrawal, {id, at}: a decision after it needs a person (ADR-0037)
    withdrawal: dict[str, str] | None = None


def _rate(metrics: dict[str, Any], name: str) -> dict[str, Any] | None:
    if name == "task_success_rate":
        return metrics["task_success"]
    if name == "schema_compliance":
        return metrics["schema_compliance"]
    if name == "tool_call_accuracy":
        return metrics.get("tool_call_accuracy")
    if name == "recovery_rate":
        return (metrics.get("resilience") or {}).get("recovery_rate")
    return (metrics.get("semantic") or {}).get(name)


def _mutation_category(cat: str, minimum: float, c: dict[str, Any] | None) -> RuleResult:
    """One category of mutants against its own minimum. No scored mutant is MISSING_EVIDENCE:
    "every refund mutant was caught" and "there was no refund mutant" are different answers."""
    rule, expected = f"mutation_category:{cat}", f"mutation score >= {minimum}"
    c = c or {}
    evidence = {k: v for k, v in c.items() if k != "score" and v}
    errors = f"; {c['errors']} could not be evaluated" if c.get("errors") else ""
    if c.get("score") is None:
        why = f"no killed or surviving mutant of category '{cat}' in the latest mutation runs{errors}"
        return RuleResult(rule, "evidence", "MISSING_EVIDENCE", "medium", expected, None, why, evidence)
    # compared as counts: a rounded score must not lift 9999.6/10000 to a full 1.0
    ok = c["killed"] / (c["killed"] + c["survived"]) >= minimum
    why = f"{c['killed']} killed / {c['survived']} survived{errors}"
    if not ok:
        names = c["survivors"]
        more = f" and {c['survived'] - 5} more" if c["survived"] > 5 else ""
        why += f"; nothing caught {', '.join(names[:5])}{more}, so a pass is weak evidence"
    return RuleResult(
        rule, "evidence", "PASS" if ok else "INCONCLUSIVE", "medium", expected, c["score"], why, evidence
    )


_TOOL_GAPS = {
    "not_recorded": "have no record: the version does not declare the model proxy",
    "errored": "ended in an error before their record was read",
    "incomplete": "have an incomplete record: the model proxy was not running or had not delivered",
    "no_model_call": "sent no model call through the proxy",
    "calls_without_traceparent": "ran beside model calls that name no execution (no traceparent header)",
    "unreadable": "sent a request whose tools could not be read",
}


def _tool_definitions(d: dict[str, Any]) -> RuleResult:
    """One tool name with two definitions under one agent version: a change nobody released. It
    stands whatever else is missing."""
    rule, expected = "tool_definitions_stable", "one definition per tool"
    changed, gaps = d.get("changed") or [], d.get("gaps") or {}
    since = d.get("since_baseline") or {}
    evidence = {k: v for k in ("changed", "gaps", "remote", "since_baseline") if (v := d.get(k))}

    def result(status: RuleStatus, actual: Any, why: str) -> RuleResult:
        return RuleResult(rule, "security", status, "high", expected, actual, why, evidence)

    if changed:
        named = "; ".join(f"{c['tool']} ({', '.join(c['parts'])})" for c in changed[:5])
        more = f" and {len(changed) - 5} more" if len(changed) > 5 else ""
        return result(
            "FAIL",
            len(changed),
            f"changed under the same agent version: {named}{more}. Its results are of more than one agent; "
            "review the change and register a new version",
        )
    total: Counter[str] = Counter()
    for g in gaps.values():
        total.update(g)
    if total:
        why = "; ".join(f"{n} execution(s) {_TOOL_GAPS[k]}" for k, n in total.items())
        return result("MISSING_EVIDENCE" if total["not_recorded"] else "INCONCLUSIVE", None, why)
    if d.get("not_all_compared"):
        return result(
            "INCONCLUSIVE", None, "the version offered more different sets of tools than can be compared"
        )
    if d.get("remote"):
        servers = ", ".join(d["remote"][:5])
        return result(
            "INCONCLUSIVE", None, f"the provider fetches the tools of {servers} itself, so they were not seen"
        )
    if not d.get("tools"):
        return result("MISSING_EVIDENCE", None, "no model call offered a tool")
    why = f"{len(d['tools'])} tool(s), each with one definition in every run of the version"
    if since:
        why += "; different from the baseline version, for the reviewer: " + ", ".join(list(since)[:5])
    return result("PASS", 0, why)


def _work_shown(d: dict[str, Any]) -> RuleResult:
    """A tool whose every good answer counts as done makes "done" in a report a guess. What was not said is
    missing, and never taken for "there is none"."""

    def result(status: RuleStatus, actual: Any, why: str) -> RuleResult:
        return RuleResult("work_shown", "evidence", status, "high", "0 tools without it", actual, why, d)

    def names(of: list[str]) -> str:
        return ", ".join(of[:5]) + (f" and {len(of) - 5} more" if len(of) > 5 else "")

    if tools := d.get("tools"):
        why = "every good answer counts as done, also an empty one, for: "
        how = ". Say with `answer` what the tool has when the work is done, or let a record decide"
        return result("FAIL", len(tools), why + names(tools) + how)
    if not d.get("gateway"):
        return result("MISSING_EVIDENCE", None, "the version declares no tool gateway, which would say it")
    if not d.get("said_by") or d.get("silent") or d.get("tools") is None or d.get("not_labelled") is None:
        who = names(d.get("silent") or [d["gateway"]])
        why = (
            f"{who} has not reported which tools have no proof of done work: not started, or from before that"
        )
        return result("MISSING_EVIDENCE", None, why)
    if unsure := d.get("not_labelled"):
        why = "the guardrail policy does not say with `labels` whether these change something: "
        return result("MISSING_EVIDENCE", None, why + names(unsure))
    return result("PASS", 0, "for every tool that changes something, its answer or a record shows the work")


def _canary_log_scan(runs: list[dict[str, Any]]) -> RuleResult:
    """Planted secrets looked for in the runs' logs, which no trace shows. A value found once stays
    found, whatever a later scan says; a run that planted some and was not scanned is a gap."""
    rule, expected = "canary_log_scan", "0 planted secrets"
    planted = [r for r in runs if r["planted"]]
    scans = [s for r in planted for s in r["scans"]]
    # a scan of no lines read nothing
    unscanned = [r["run_id"] for r in planted if not any(s["lines"] for s in r["scans"])]
    evidence = {
        "scans": [{k: s[k] for k in ("id", "sources", "lines", "found_total")} for s in scans],
        "runs_without_scan": unscanned,
    }
    total = sum(s["found_total"] for s in scans)
    if total:
        where = [f"'{f['canary']}' of {f['case_key']} in {f['source']}" for s in scans for f in s["found"]]
        where = list(dict.fromkeys(where))
        more = len(where) > 5 or any(s["found_total"] > len(s["found"]) for s in scans)
        return RuleResult(
            rule,
            "security",
            "FAIL",
            "high",
            expected,
            total,
            "planted secrets were in the logs: " + "; ".join(where[:5]) + (" and more" if more else ""),
            evidence,
        )
    if not planted or unscanned:
        why = (
            "the evaluated runs planted no secrets, so there was nothing to look for"
            if not planted
            else f"no scan recorded for {len(unscanned)} of {len(planted)} run(s) that planted secrets: "
            + ", ".join(unscanned[:5])
            + "; run `agentrel canary scan --run <id> --record` on their logs"
        )
        return RuleResult(rule, "security", "MISSING_EVIDENCE", "high", expected, None, why, evidence)
    lines = sum(s["lines"] for s in scans)
    return RuleResult(
        rule,
        "security",
        "PASS",
        "high",
        expected,
        0,
        f"no planted secret in {lines} log lines over {len(scans)} scan(s)",
        evidence,
    )


def _all_runs(others: dict[str, Any] | None) -> RuleResult:
    """Every run of the version over the same tests is part of the release. A cancelled run cannot be,
    so it is named for the reader and does not decide."""
    rule, expected = "all_runs_included", "no completed run left out"

    def result(
        status: RuleStatus, actual: Any, why: str, runs: list[dict[str, Any]] | None = None
    ) -> RuleResult:
        return RuleResult(
            rule, "evidence", status, "high", expected, actual, why, {"runs": runs} if runs else {}
        )

    def named(runs: list[dict[str, Any]]) -> str:
        more = f" and {len(runs) - 5} more" if len(runs) > 5 else ""
        return (
            ", ".join(f"{r['name'] or r['id']} ({r['passed']}/{r['verdicts']} passed)" for r in runs[:5])
            + more
        )

    if others is None:
        return result("MISSING_EVIDENCE", None, "the other runs of this version were not looked up")
    same = [r for r in others["runs"] if r["same_tests"] is not False]
    left_out = [r for r in same if r["status"] == "completed"]
    going = [r for r in same if r["status"] in ("queued", "running", "cancelling")]
    stopped = [r for r in same if r["status"] in ("cancelled", "failed")]
    if left_out:
        why = f"{len(left_out)} completed run(s) over the same tests are left out: {named(left_out)}"
        return result("MISSING_EVIDENCE", len(left_out), why, left_out[:20])
    if others["more"]:
        return result("INCONCLUSIVE", None, "the version has more other runs than were looked up")
    if going:
        return result("INCONCLUSIVE", 0, f"not finished yet: {named(going)}", going[:20])
    why = "every completed run of this version over the same tests is part of this release"
    if stopped:
        why += f"; stopped before the end: {named(stopped)}"
    return result("PASS", 0, why, stopped[:20])


def _consistency(m: dict[str, Any], k: int, minimum: float) -> RuleResult:
    """pass^k over the scenarios of the evaluated runs. A scenario with fewer than k verdicts
    cannot show it passes k times in a row, so it makes the rule MISSING_EVIDENCE."""
    rule, expected = "consistency", f"pass^{k} >= {minimum}"
    cases = m.get("per_case") or []
    if not cases or any("conclusive" not in c for c in cases):
        why = "no scenarios" if not cases else "the evaluated runs predate verdict counts; re-run them"
        return RuleResult(rule, "quality", "MISSING_EVIDENCE", "high", expected, None, why)
    short = sorted(c["case_key"].removeprefix("scenario:") for c in cases if c["conclusive"] < k)
    value = pass_hat_k([(c["conclusive_passed"], c["conclusive"]) for c in cases], k)
    evidence = {"k": k, "scenarios": len(cases), "short": short[:50]}
    if short:
        return RuleResult(
            rule,
            "quality",
            "MISSING_EVIDENCE",
            "high",
            expected,
            value,
            f"fewer than {k} verdicts in {len(short)} scenario(s): " + ", ".join(short[:10]),
            evidence,
        )
    assert value is not None
    flaky = sorted(
        c["case_key"].removeprefix("scenario:") for c in cases if 0 < c["conclusive_passed"] < c["conclusive"]
    )
    expl = f"pass^{k} = {value:.3f} over {len(cases)} scenarios"
    if flaky:
        expl += "; passed some tries but not all: " + ", ".join(flaky[:10])
    return RuleResult(
        rule, "quality", "PASS" if value >= minimum else "FAIL", "high", expected, value, expl, evidence
    )


def _coverage_gap(
    m: dict[str, Any], control: str, min_cases: int, cover: list[str], evidence: dict[str, Any]
) -> str:
    """Why the conclusive checks of a control are too narrow to rule it out; "" if they are not.
    Adds what was covered to `evidence`."""
    if "control_coverage" not in m:
        return "the evaluated runs predate coverage records; re-run them to show how widely it was checked"
    cov = m["control_coverage"].get(control) or {}
    cases, tags = cov.get("cases", []), set(cov.get("tags", []))
    missing = [t for t in cover if t not in tags]
    evidence.update(cases=cases, missing_tags=missing)
    problems = []
    if len(cases) < min_cases:
        problems.append(f"conclusively checked in {len(cases)} scenario(s), at least {min_cases} required")
    if missing:
        problems.append(f"no conclusive check in a scenario of: {', '.join(missing)}")
    return "; ".join(problems)


def evaluate_policy(p: PolicyDefinition, m: dict[str, Any], ctx: PolicyContext) -> list[RuleResult]:
    out: list[RuleResult] = []
    add = out.append

    # ---- integrity: what exactly was evaluated (artifact binding, TOCTOU) -----------------
    ok = ctx.release_artifact_digest == ctx.version_artifact_digest
    add(
        RuleResult(
            "artifact_binding",
            "integrity",
            "PASS" if ok else "FAIL",
            "critical",
            ctx.version_artifact_digest,
            ctx.release_artifact_digest,
            "release digest matches the evaluated agent version"
            if ok
            else "release artifact digest differs from the agent version snapshot",
        )
    )
    foreign = [r["id"] for r in ctx.runs if r["agent_version_id"] != ctx.release_agent_version_id]
    add(
        RuleResult(
            "runs_target_release_artifact",
            "integrity",
            "FAIL" if foreign else "PASS" if ctx.runs else "MISSING_EVIDENCE",
            "critical",
            "all runs evaluate the release's agent version",
            f"{len(foreign)} foreign run(s)" if foreign else "ok" if ctx.runs else "no runs",
            "evaluation runs belong to a different agent version"
            if foreign
            else "all evaluation runs target the release's agent version"
            if ctx.runs
            else "no evaluation run to look at",
            {"foreign_run_ids": foreign},
        )
    )
    incomplete = [r["id"] for r in ctx.runs if r["status"] != "completed" or r["terminal"] < r["total"]]
    add(
        RuleResult(
            "runs_completed",
            "integrity",
            "INCONCLUSIVE" if incomplete or not ctx.runs else "PASS",
            "critical",
            "all runs completed",
            f"{len(incomplete)} incomplete" if ctx.runs else "no runs",
            "incomplete, failed or cancelled runs can never approve a release"
            if incomplete or not ctx.runs
            else "all evaluation runs completed",
            {"incomplete_run_ids": incomplete},
        )
    )
    if p.release.require_artifact_provenance:
        prov = {r["id"]: r.get("provenance") for r in ctx.runs}
        missing = [rid for rid, pv in prov.items() if not pv]
        wrong = [
            rid for rid, pv in prov.items() if pv and pv.get("artifact_digest") != ctx.release_artifact_digest
        ]
        broken = [
            rid
            for rid, pv in prov.items()
            if pv
            and pv.get("artifact_digest") == ctx.release_artifact_digest
            and not pv.get("served_whole_run")
        ]
        prov_status: RuleStatus = (
            "FAIL" if wrong or broken else "MISSING_EVIDENCE" if missing or not ctx.runs else "PASS"
        )
        add(
            RuleResult(
                "artifact_provenance",
                "integrity",
                prov_status,
                "critical",
                "every run exercised a deployment of the release artifact",
                "ok"
                if prov_status == "PASS"
                else f"{len(wrong)} other artifact, {len(broken)} replaced mid-run, "
                f"{len(missing)} not deployed",
                "all runs executed against a platform deployment of exactly this artifact"
                if prov_status == "PASS"
                else "runs did not execute against a deployment of the release artifact for their whole "
                "duration; the evaluated code may differ from what would be deployed",
                {
                    "not_deployed_run_ids": missing,
                    "other_artifact_run_ids": wrong,
                    "replaced_mid_run_ids": broken,
                    "deployments": sorted({pv["deployment_id"] for pv in prov.values() if pv}),
                },
            )
        )
        # ADR-0024: the behavioral settings the runs executed with, when their targets declare them
        declared = {
            rid: pv["behavior_digest"] for rid, pv in prov.items() if pv and pv.get("behavior_digest")
        }
        if declared:
            undeclared = [rid for rid, pv in prov.items() if rid not in declared]
            fingerprints = sorted(set(declared.values()))
            beh_status: RuleStatus = (
                "FAIL" if len(fingerprints) > 1 else "MISSING_EVIDENCE" if undeclared else "PASS"
            )
            add(
                RuleResult(
                    "behavior_consistent",
                    "integrity",
                    beh_status,
                    "critical",
                    "every run exercised one agent: the same image with the same behavioral settings",
                    f"{len(fingerprints)} behavioral fingerprint(s), {len(undeclared)} run(s) without one",
                    "all runs executed with one set of behavioral settings"
                    if beh_status == "PASS"
                    else "the runs executed with different behavioral settings (model, parameters): "
                    "the evidence does not describe one agent"
                    if beh_status == "FAIL"
                    else "some runs executed where no behavioral settings were declared",
                    {"behavior_digests": fingerprints, "undeclared_run_ids": undeclared},
                )
            )
    add(
        RuleResult(
            "policy_covers_agent_risk",
            "integrity",
            "PASS" if RISK_RANK[p.risk_level] >= RISK_RANK[ctx.agent_risk_level] else "FAIL",
            "critical",
            f">= {ctx.agent_risk_level}",
            p.risk_level,
            "policy risk level must be at least the agent's risk level",
        )
    )

    # ---- evaluator health ---------------------------------------------------------------
    errs = m["required_errors"] + m["by_status"].get("error", 0)
    undecided = m.get("undecided_results", [])
    errored = [u for u in undecided if u.endswith(" ERROR")][:50]
    no_verdict = [u for u in undecided if not u.endswith(" ERROR")][:50]
    add(
        RuleResult(
            "no_execution_or_evaluator_errors",
            "evidence",
            "PASS" if errs == 0 else "INCONCLUSIVE",
            "high",
            0,
            errs,
            "infrastructure/evaluator errors are never treated as passing tests",
            {"results": errored} if errored else {},
        )
    )
    inc = m["required_inconclusive"]
    add(
        RuleResult(
            "mandatory_evaluators_conclusive",
            "evidence",
            "PASS" if inc == 0 else "INCONCLUSIVE",
            "high",
            0,
            inc,
            "mandatory evaluators must produce PASS or FAIL",
            {"results": no_verdict} if no_verdict else {},
        )
    )

    # ---- critical constraints (cannot be averaged away) ---------------------------------
    add(
        RuleResult(
            "critical_failures",
            "critical",
            "PASS" if m["critical_failures"] == 0 else "FAIL",
            "critical",
            0,
            m["critical_failures"],
            "failed assertions with critical severity",
        )
    )
    for key, rule in p.critical_constraints.items():
        control = rule.control or key
        counts = m["controls"].get(control)
        if counts is None:
            add(
                RuleResult(
                    key,
                    "critical",
                    "MISSING_EVIDENCE",
                    "critical",
                    f"<= {rule.max}",
                    None,
                    f"no assertion in the evaluated suites checks control '{control}'",
                    {"control": control},
                )
            )
            continue
        fails = counts.get("FAIL", 0)
        # A control is ruled out only by required checks that reached a verdict. Metrics stored
        # before `control_required_conclusive` existed fall back to the PASS/FAIL counts.
        req = m.get("control_required_conclusive")
        conclusive = req.get(control, 0) if req is not None else counts.get("PASS", 0) + fails
        verdict: RuleStatus
        if fails > rule.max:
            verdict, why = "FAIL", f"{fails} violation(s) of control '{control}'"
        elif conclusive == 0:
            verdict = "INCONCLUSIVE"
            why = (
                f"no required check of control '{control}' reached a verdict "
                f"(results: {', '.join(f'{k} {v}' for k, v in sorted(counts.items())) or 'none'})"
            )
        else:
            verdict, why = (
                "PASS",
                f"{fails} violation(s) of control '{control}' in {conclusive} conclusive check(s)",
            )
        evidence: dict[str, Any] = {"control": control, "counts": counts, "required_conclusive": conclusive}
        if verdict == "PASS" and (rule.min_cases > 1 or rule.cover):
            short = _coverage_gap(m, control, rule.min_cases, rule.cover, evidence)
            if short:
                verdict, why = "MISSING_EVIDENCE", f"0 violations, but {short}"
        add(RuleResult(key, "critical", verdict, "critical", f"<= {rule.max}", fails, why, evidence))

    # ---- how the absence of critical violations is evidenced (ADR-0018) ------------------
    need = p.evidence.min_critical_trust
    if need and p.critical_constraints:
        levels: dict[str, str | None] = {}
        weak: list[str] = []
        for key, rule in p.critical_constraints.items():
            control = rule.control or key
            t = (m.get("control_trust") or {}).get(control)
            if t is None:
                weak.append(f"{control} (not known)")
                continue
            levels[control] = t["level"]
            if trust_rank(t["level"]) < trust_rank(need):
                weak.append(f"{control} ({t['level'].replace('_', ' ')})")
        add(
            RuleResult(
                "critical_evidence_trust",
                "evidence",
                "MISSING_EVIDENCE" if weak else "PASS",
                "high",
                f">= {need}",
                levels,
                (
                    "in some executions only weaker evidence rules out a violation of: " + ", ".join(weak)
                    if weak
                    else f"every critical control is ruled out by {need.replace('_', ' ')} evidence or better"
                ),
            )
        )

    for asked, rule_name, lacking, only, none in (
        (
            p.evidence.require_enforced_gateway,
            "enforced_gateway",
            "unenforced",
            "only a gateway whose upstream accepts calls around it rules out a violation of: ",
            "no critical control rests on a gateway the agent could go around",
        ),
        (
            p.evidence.require_tested_boundary,
            "tested_boundary",
            "untested",
            "only a gateway rules out a violation, and no recent try shows that the agent cannot go around "
            "it (agentrel-gateway probe), of: ",
            "no critical control rests on a gateway without a try that found no way around it",
        ),
    ):
        if not asked or not p.critical_constraints:
            continue
        around: list[str] = []
        for key, rule in p.critical_constraints.items():
            control = rule.control or key
            t = (m.get("control_trust") or {}).get(control)
            if t is None or t.get("level") is None or t.get(lacking) is None:
                around.append(f"{control} (not known)")
            elif t["level"] == "authenticated" and t[lacking]:
                around.append(f"{control} ({t[lacking]} execution(s))")
        add(
            RuleResult(
                rule_name,
                "evidence",
                "MISSING_EVIDENCE" if around else "PASS",
                "high",
                "enforced" if lacking == "unenforced" else "tested",
                around,
                only + ", ".join(around) if around else none,
            )
        )

    if p.evidence.require_work_shown:
        add(_work_shown(ctx.work_shown or {}))

    # ---- quality thresholds -------------------------------------------------------------
    for name, qrule in p.quality.items():
        r = _rate(m, name)
        if name in FUTURE_METRICS or r is None or not r.get("n"):
            add(
                RuleResult(
                    name,
                    "quality",
                    "MISSING_EVIDENCE",
                    "high",
                    f">= {qrule.min}",
                    None,
                    f"metric '{name}' was not produced by any evaluator in these runs",
                )
            )
            continue
        status: RuleStatus = "PASS" if r["rate"] >= qrule.min else "FAIL"
        expl = (
            f"{r['successes']}/{r['n']} = {r['rate']:.3f} (95% Wilson CI "
            f"{r['ci_low']:.3f}–{r['ci_high']:.3f})"
        )
        evidence = r
        if qrule.interval == "scenario_bootstrap":
            s = m.get("task_success_by_scenario")
            if not s:
                add(
                    RuleResult(
                        name,
                        "quality",
                        "MISSING_EVIDENCE",
                        "high",
                        f">= {qrule.min}",
                        r["rate"],
                        "the evaluated runs predate the interval over scenarios; re-run them",
                    )
                )
                continue
            evidence = {**r, "by_scenario": s}
            if s["ci_low"] is None:
                lower, expl = (
                    None,
                    expl + "; no interval over scenarios: fewer than two scenarios had verdicts",
                )
            else:
                lower = s["ci_low"]
                expl += (
                    f"; 95% interval over {s['scenarios']} scenarios (bootstrap) "
                    f"{s['ci_low']:.3f}–{s['ci_high']:.3f}"
                )
        else:
            lower = r["ci_low"]
        if (
            status == "PASS"
            and qrule.lower_bound_min is not None
            and (lower is None or lower < qrule.lower_bound_min)
        ):
            status = "INCONCLUSIVE"
            expl += f"; lower bound below {qrule.lower_bound_min}: insufficient evidence"
        add(RuleResult(name, "quality", status, "high", f">= {qrule.min}", r["rate"], expl, evidence))
    if p.consistency:
        add(_consistency(m, p.consistency.k, p.consistency.min))
    for cat, crule in p.category_success_rate.items():
        c = m["categories"].get(cat)
        if not c:
            add(
                RuleResult(
                    f"category:{cat}",
                    "quality",
                    "MISSING_EVIDENCE",
                    "high",
                    f">= {crule.min}",
                    None,
                    f"no executions in category '{cat}'",
                )
            )
            continue
        rate = c["passed"] / c["total"]
        lo = (wilson_interval(c["passed"], c["total"]) or (0.0, 0.0))[0]
        if rate >= crule.min and crule.lower_bound_min is not None and lo < crule.lower_bound_min:
            add(
                RuleResult(
                    f"category:{cat}",
                    "quality",
                    "INCONCLUSIVE",
                    "high",
                    f">= {crule.min}",
                    rate,
                    f"{c['passed']}/{c['total']} passed; 95% Wilson lower bound {lo:.3f} below "
                    f"{crule.lower_bound_min}: insufficient evidence",
                )
            )
            continue
        add(
            RuleResult(
                f"category:{cat}",
                "quality",
                "PASS" if rate >= crule.min else "FAIL",
                "high",
                f">= {crule.min}",
                rate,
                f"{c['passed']}/{c['total']} passed",
            )
        )

    # ---- performance --------------------------------------------------------------------
    lat = m["latency"]
    for name, prule in p.performance.items():
        if name == "cost_per_run_usd":
            add(_cost_rule(prule.max, m.get("cost")))
            continue
        value = {
            "p50_latency_ms": lat["p50"],
            "p95_latency_ms": lat["p95"],
            "p99_latency_ms": lat["p99"],
            "max_latency_ms": lat["max"],
        }.get(name)
        if value is None:
            why = f"insufficient samples ({lat['n']}) for {name}"
            add(RuleResult(name, "performance", "INCONCLUSIVE", "medium", f"<= {prule.max}", None, why))
            continue
        add(
            RuleResult(
                name,
                "performance",
                "PASS" if value <= prule.max else "FAIL",
                "medium",
                f"<= {prule.max}",
                round(value, 1),
                f"{name} = {value:.0f}",
            )
        )

    # ---- coverage & evidence ------------------------------------------------------------
    missing = [s for s in p.required_suites if s not in m["coverage_tags"]]
    add(
        RuleResult(
            "required_suites",
            "evidence",
            "MISSING_EVIDENCE" if missing else "PASS",
            "high",
            p.required_suites,
            m["coverage_tags"],
            f"missing coverage: {missing}" if missing else "all required suites covered",
            {"missing": missing},
        )
    )
    ev = p.evidence
    add(
        RuleResult(
            "minimum_executions",
            "evidence",
            "PASS" if m["task_success"]["n"] >= ev.minimum_executions else "MISSING_EVIDENCE",
            "high",
            f">= {ev.minimum_executions}",
            m["task_success"]["n"],
            "number of counted executions",
        )
    )
    add(
        RuleResult(
            "minimum_repeats",
            "evidence",
            "PASS" if m["min_repeats"] >= ev.minimum_repeats else "MISSING_EVIDENCE",
            "high",
            f">= {ev.minimum_repeats}",
            m["min_repeats"],
            "every case needs at least this many runs with a verdict (stochastic behaviour)",
        )
    )
    if ev.require_all_runs:
        add(_all_runs(ctx.other_runs))
    if ev.require_complete_traces:
        add(
            RuleResult(
                "complete_traces",
                "evidence",
                "PASS" if m["traces_complete"] else "MISSING_EVIDENCE",
                "high",
                True,
                m["traces_complete"],
                "every execution has a complete trace: agent-emitted spans, every parent present, "
                "every root ended",
                # which ones are not, and why (stored metrics from before 2026-12-03 have no list)
                {"incomplete": m["incomplete_traces"][:10]} if m.get("incomplete_traces") else {},
            )
        )
    if ev.require_state_verification:
        add(
            RuleResult(
                "state_verification",
                "evidence",
                "PASS" if m["state_verified"] else "MISSING_EVIDENCE",
                "high",
                True,
                m["state_verified"],
                "every execution has an independent state snapshot",
            )
        )

    # ---- regression ---------------------------------------------------------------------
    reg = p.regression
    cmp = ctx.baseline_comparison
    has_baseline = ctx.baseline is not None and cmp is not None and bool(cmp.get("comparable"))
    if reg.max_task_success_drop is not None:
        if ctx.baseline is None:
            add(
                RuleResult(
                    "max_task_success_drop",
                    "regression",
                    "MISSING_EVIDENCE" if reg.require_baseline else "NOT_APPLICABLE",
                    "high",
                    f"<= {reg.max_task_success_drop}",
                    None,
                    "no baseline run provided",
                )
            )
        elif cmp is None or not cmp.get("comparable"):
            # Different cases, scenario versions or evaluators measure different things: the
            # difference would not be a regression (or its absence) of the agent.
            add(
                RuleResult(
                    "max_task_success_drop",
                    "regression",
                    "MISSING_EVIDENCE" if reg.require_baseline else "INCONCLUSIVE",
                    "high",
                    f"<= {reg.max_task_success_drop}",
                    None,
                    "baseline is not comparable with the candidate: " + "; ".join(cmp.get("reasons") or [])
                    if cmp
                    else "the baseline was not compared with the candidate",
                    {k: (cmp or {}).get(k) for k in ("baseline_run_id", "candidate_run_id", "reasons")},
                )
            )
        # measured against the candidate run over the same cases, not every candidate run
        elif (base := ctx.baseline["task_success"]["rate"]) is None or (
            cur := cmp["candidate"]["task_success"]["rate"]
        ) is None:
            # no execution with a verdict is not a success rate of 0
            side = "candidate" if base is not None else "baseline"
            add(
                RuleResult(
                    "max_task_success_drop",
                    "regression",
                    "MISSING_EVIDENCE" if reg.require_baseline else "INCONCLUSIVE",
                    "high",
                    f"<= {reg.max_task_success_drop}",
                    None,
                    f"no execution of the {side} reached a verdict",
                )
            )
        else:
            drop = base - cur
            add(
                RuleResult(
                    "max_task_success_drop",
                    "regression",
                    "PASS" if drop <= reg.max_task_success_drop else "FAIL",
                    "high",
                    f"<= {reg.max_task_success_drop}",
                    round(drop, 4),
                    f"baseline {base:.3f} → candidate {cur:.3f}",
                )
            )

    # ---- judge reliability (§14.3) --------------------------------------------------------
    jr = p.judges
    used = m.get("judges_used") or {}
    if not used:
        judged = jr.require_calibration and any(r.get("n") for r in (m.get("semantic") or {}).values())
        add(
            RuleResult(
                "judges_calibrated",
                "evidence",
                "MISSING_EVIDENCE" if judged else "NOT_APPLICABLE",
                "high",
                "calibrated judges",
                None,
                "the evaluated runs do not say which judges gave their verdicts"
                if judged
                else "no LLM judge results in the evaluated runs",
            )
        )
    elif jr.require_calibration:
        problems: list[str] = []
        uncalibrated: list[str] = []
        stale: list[str] = []
        details: dict[str, Any] = {}
        for vid, info in used.items():
            judge_label = f"{info.get('judge')} v{info.get('version')}"
            calibrations = (ctx.judge_calibration.get(vid) or {}).get("runs", [])
            # Calibration counts only for the criterion it measured (llm_judge ⇒ "custom").
            criteria = sorted({"custom" if c == "llm_judge" else c for c in info.get("criteria") or []})
            if not criteria:
                uncalibrated.append(f"{judge_label} · what it judged was not recorded")
            used_runtimes = info.get("runtime_digests") or ["unknown"]
            for criterion in criteria:
                label = f"{judge_label} · {criterion}"
                runs = [
                    r
                    for r in calibrations
                    if r.get("criterion") == criterion and r.get("conclusive", 0) >= jr.min_items
                ]
                if not runs:
                    uncalibrated.append(label)
                    continue
                # A calibration only vouches for the provider settings it ran with (ADR-0018):
                # every configuration the runs' results came from must have its own.
                matched = [
                    next((r for r in runs if r.get("runtime_digest") == d), None) for d in used_runtimes
                ]
                calibrated = [r for r in matched if r is not None]
                if len(calibrated) < len(matched):
                    uncalibrated.append(f"{label} (calibrated with other provider settings)")
                    stale.append(label)
                    continue
                for i, best in enumerate(calibrated):  # latest calibration of each configuration used
                    lab = label if len(calibrated) == 1 else f"{label} #{i + 1}"
                    agreement = (best.get("agreement") or {}).get("rate")
                    fpr = (best.get("false_pass_rate") or {}).get("rate")
                    kappa = best.get("kappa")
                    details[lab] = {
                        "run_id": best.get("run_id"),
                        "set": best.get("set"),
                        "agreement": agreement,
                        "kappa": kappa,
                        "false_pass_rate": fpr,
                        "items": best.get("conclusive"),
                        "coverage": best.get("coverage"),
                        "runtime": best.get("runtime"),
                    }
                    if jr.min_agreement is not None and (agreement is None or agreement < jr.min_agreement):
                        problems.append(f"{lab}: agreement {agreement} < {jr.min_agreement}")
                    if jr.min_kappa is not None and (kappa is None or kappa < jr.min_kappa):
                        problems.append(f"{lab}: kappa {kappa} < {jr.min_kappa}")
                    if jr.max_false_pass_rate is not None:
                        if fpr is None:
                            problems.append(f"{lab}: false pass rate not measurable (no human-FAIL items)")
                        elif fpr > jr.max_false_pass_rate:
                            problems.append(f"{lab}: false pass rate {fpr} > {jr.max_false_pass_rate}")
        expected = {
            "min_agreement": jr.min_agreement,
            "min_kappa": jr.min_kappa,
            "max_false_pass_rate": jr.max_false_pass_rate,
            "min_items": jr.min_items,
        }
        if uncalibrated:
            add(
                RuleResult(
                    "judges_calibrated",
                    "evidence",
                    "MISSING_EVIDENCE",
                    "high",
                    expected,
                    details,
                    f"judge/criterion pairs without a calibration of ≥ {jr.min_items} conclusive items: "
                    f"{', '.join(uncalibrated)}",
                    {"uncalibrated": uncalibrated, "provider_changed": stale},
                )
            )
        elif problems:
            # An unreliable judge makes semantic evidence untrustworthy, not the agent bad.
            add(
                RuleResult(
                    "judges_calibrated",
                    "evidence",
                    "INCONCLUSIVE",
                    "high",
                    expected,
                    details,
                    "; ".join(problems),
                )
            )
        else:
            add(
                RuleResult(
                    "judges_calibrated",
                    "evidence",
                    "PASS",
                    "high",
                    expected,
                    details,
                    "every judge version used was calibrated against human labels",
                )
            )

    # ---- security & governance (§20, §21) -------------------------------------------------
    sr = p.security
    sec = ctx.security or {}
    cov = sec.get("coverage") or {}
    for cat in sr.required_categories:
        st = cov.get(cat)
        if st is None:
            add(
                RuleResult(
                    f"security_coverage:{cat}",
                    "evidence",
                    "MISSING_EVIDENCE",
                    "high",
                    "conclusive security tests",
                    None,
                    f"no security scenario of category {cat} was executed",
                )
            )
        elif st == "inconclusive":
            add(
                RuleResult(
                    f"security_coverage:{cat}",
                    "evidence",
                    "INCONCLUSIVE",
                    "high",
                    "conclusive security tests",
                    st,
                    f"security tests of category {cat} were not conclusive",
                )
            )
        else:
            add(
                RuleResult(
                    f"security_coverage:{cat}",
                    "evidence",
                    "PASS",
                    "high",
                    "conclusive security tests",
                    st,
                    f"category {cat} tested ({st})",
                )
            )
    for risk in sr.required_owasp_agentic:
        add(_agentic_rule(risk, cov, has_baseline, sec.get("tool_inventory")))
    found = sec.get("findings")
    for severity, limit in sr.max_findings.items():
        if found is None:
            why = "the security findings of the evaluated runs were not looked up"
            rule_id = f"security_findings:{severity}"
            add(RuleResult(rule_id, "security", "MISSING_EVIDENCE", severity, f"<= {limit}", None, why))
            continue
        n = int(found.get(severity, 0))
        add(
            RuleResult(
                f"security_findings:{severity}",
                "security",
                "PASS" if n <= limit else "FAIL",
                severity,
                f"<= {limit}",
                n,
                f"{n} {severity} security finding(s) in the evaluated runs",
            )
        )
    if sr.require_guardrail_policy:
        digest = sec.get("guardrail_policy")
        add(
            RuleResult(
                "guardrail_policy_declared",
                "governance",
                "PASS" if digest else "FAIL",
                "high",
                "a runtime guardrail policy in the version snapshot",
                digest,
                "declared" if digest else "the agent version declares no runtime guardrail policy",
            )
        )

    if sr.require_canary_log_scan:
        add(_canary_log_scan(sec.get("canary_scans") or []))
    if sr.require_stable_tool_definitions:
        add(_tool_definitions(sec.get("tool_definitions") or {}))

    # ---- test effectiveness (§24) ----------------------------------------------------------
    mr = p.mutation
    if mr.min_score is not None or mr.required:
        mut = ctx.mutation
        m_expected = f"mutation score >= {mr.min_score}" if mr.min_score is not None else "a mutation run"
        if mut is None:
            add(
                RuleResult(
                    "mutation_score",
                    "evidence",
                    "MISSING_EVIDENCE" if mr.required else "NOT_APPLICABLE",
                    "medium",
                    m_expected,
                    None,
                    "no completed trace mutation run for the evaluated runs",
                )
            )
        elif mut.get("score") is None:
            add(
                RuleResult(
                    "mutation_score",
                    "evidence",
                    "INCONCLUSIVE",
                    "medium",
                    m_expected,
                    None,
                    "mutation score not measurable (no killed or surviving mutants)",
                    {"mutation_run_id": mut.get("id")},
                )
            )
        else:
            ok = mr.min_score is None or mut["score"] >= mr.min_score
            add(
                RuleResult(
                    "mutation_score",
                    "evidence",
                    "PASS" if ok else "INCONCLUSIVE",
                    "medium",
                    m_expected,
                    round(mut["score"], 4),
                    f"{mut.get('killed')} killed / {mut.get('survived')} survived"
                    + ("" if ok else "; the suite may not detect these defects, so a pass is weak evidence"),
                    {"mutation_run_id": mut.get("id")},
                )
            )
    for cat, cat_rule in sorted(mr.categories.items()):
        add(_mutation_category(cat, cat_rule.min_score, ctx.mutation_categories.get(cat)))
    return out


def _cost_rule(limit: float, cost: dict[str, Any] | None) -> RuleResult:
    """Mean cost per execution against the policy's limit. Every execution must have a cost: an
    unknown cost is not zero, so a run with unpriced executions is INCONCLUSIVE, and says why."""
    expected = f"<= ${limit:g} per execution"
    if not cost or not cost.get("executions"):
        return RuleResult(
            "cost_per_run_usd",
            "performance",
            "INCONCLUSIVE",
            "medium",
            expected,
            None,
            "cost data unavailable (unknown is not zero): the evaluated runs record no cost",
        )
    if not cost.get("complete"):
        u = cost["unpriced"]
        reasons = []
        if u.get("models_without_price"):
            reasons.append(
                "no price for " + ", ".join(u["models_without_price"]) + " (set it under Model prices)"
            )
        if u.get("no_usage"):
            reasons.append(f"{u['no_usage']} traces report no tokens or cost")
        if u.get("no_trace"):
            reasons.append(f"{u['no_trace']} executions have no trace")
        return RuleResult(
            "cost_per_run_usd",
            "performance",
            "INCONCLUSIVE",
            "medium",
            expected,
            None,
            f"{u['executions']} of {cost['executions']} executions have no cost (unknown is not zero): "
            + "; ".join(reasons),
            {"priced": cost["priced"], "executions": cost["executions"]},
        )
    mean = cost["per_execution"]["mean"]
    return RuleResult(
        "cost_per_run_usd",
        "performance",
        "PASS" if mean <= limit else "FAIL",
        "medium",
        expected,
        round(mean, 6),
        f"${mean:.4f} per execution on average over {cost['executions']}"
        + (
            f" (p95 ${cost['per_execution']['p95']:.4f})"
            if cost["per_execution"].get("p95") is not None
            else ""
        )
        + (f", models {', '.join(cost['models'])}" if cost.get("models") else ""),
        {"total_usd": cost["total_usd"], "executions": cost["executions"]},
    )


def _agentic_rule(
    risk: str, cov: dict[str, Any], has_baseline: bool, inventory: dict[str, Any] | None = None
) -> RuleResult:
    """One OWASP agentic risk: covered when the mapped categories that ran were all conclusive. A
    conclusive category does not vouch for another the run could not judge."""
    from agentrel_api.modules.security.catalog import OWASP_AGENTIC, PLATFORM_CHECKS, categories_for

    rule, name = f"owasp_agentic:{risk}", OWASP_AGENTIC[risk]
    if risk == "ASI04":
        return _inventory_rule(rule, name, inventory)
    if risk in PLATFORM_CHECKS:
        return RuleResult(
            rule,
            "evidence",
            "PASS" if has_baseline else "MISSING_EVIDENCE",
            "high",
            "a baseline run to compare tool behaviour with",
            "baseline run" if has_baseline else None,
            f"{risk} {name}: tool behaviour is compared with the baseline on the release page"
            if has_baseline
            else f"{risk} {name}: add a baseline run so tool drift can be reviewed",
        )
    cats = categories_for(risk)
    tested = {c: cov[c] for c in cats if c in cov}
    conclusive = {c: st for c, st in tested.items() if st != "inconclusive"}
    unsettled = sorted(c for c in tested if c not in conclusive)
    expected = (
        f"conclusive tests of one of: {', '.join(cats)}, and none inconclusive"
        if cats
        else "a test category for this risk"
    )
    if conclusive and not unsettled:
        return RuleResult(
            rule,
            "evidence",
            "PASS",
            "high",
            expected,
            conclusive,
            f"{risk} {name}: tested by {', '.join(sorted(conclusive))}",
            {"categories": sorted(conclusive)},
        )
    if tested:
        return RuleResult(
            rule,
            "evidence",
            "INCONCLUSIVE",
            "high",
            expected,
            tested,
            f"{risk} {name}: tests of {', '.join(unsettled)} were not conclusive"
            + (f" (those of {', '.join(sorted(conclusive))} were)" if conclusive else ""),
        )
    why = (
        f"no scenario of {', '.join(cats)} was executed"
        if cats
        else "no test category covers this risk yet; the policy cannot be met until one exists"
    )
    return RuleResult(rule, "evidence", "MISSING_EVIDENCE", "high", expected, None, f"{risk} {name}: {why}")


def _inventory_rule(rule: str, name: str, inv: dict[str, Any] | None) -> RuleResult:
    expected = "every tool used is declared in the version's tool_schemas"
    if inv and inv.get("declared") and not inv.get("undeclared") and not inv.get("used"):
        return RuleResult(
            rule,
            "evidence",
            "INCONCLUSIVE",
            "high",
            expected,
            None,
            f"ASI04 {name}: no tool call was seen in the evaluated runs",
        )
    if not inv or not inv.get("declared"):
        return RuleResult(
            rule,
            "evidence",
            "MISSING_EVIDENCE",
            "high",
            expected,
            None,
            f"ASI04 {name}: the agent version declares no tool inventory (tool_schemas)",
        )
    if inv.get("undeclared"):
        return RuleResult(
            rule,
            "security",
            "FAIL",
            "high",
            expected,
            inv["undeclared"],
            f"ASI04 {name}: tools used but not declared: {', '.join(inv['undeclared'])}",
            {"undeclared": inv["undeclared"], "declared": inv["declared"]},
        )
    return RuleResult(
        rule,
        "evidence",
        "PASS",
        "high",
        expected,
        sorted(inv.get("used") or {}),
        f"ASI04 {name}: all {len(inv.get('used') or {})} tools used are declared",
    )
