"""Mutation Lab (§24, ADR-0014): trace mutation and behavioural mutation runs."""

import json
import logging
import re
from collections import defaultdict
from typing import Any
from uuid import UUID

from agentrel_guardrails.contract import MutationProfile
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.db import insert_new, session_scope, utcnow
from agentrel_api.core.errors import NotFound, ValidationFailed
from agentrel_api.core.yamls import load_yaml
from agentrel_api.modules.agents.models import AgentVersion
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.evaluations import service as evaluations
from agentrel_api.modules.evaluations.engine import derive_status
from agentrel_api.modules.evaluations.evaluators.base import EvaluationResult as Result
from agentrel_api.modules.evaluations.evaluators.registry import is_semantic, run_assertion
from agentrel_api.modules.evaluations.models import EvaluationResult, EvaluationRun, ScenarioExecution
from agentrel_api.modules.evaluations.receipts import seen_calls
from agentrel_api.modules.integrations.http_adapter import SdkAdapterConfig, parse_adapter_config
from agentrel_api.modules.mutations.contract_operators import CONTRACT_OPERATORS, expected_control
from agentrel_api.modules.mutations.models import MutationResult, MutationRun
from agentrel_api.modules.mutations.operators import OPERATORS, Evidence, Mutant, coverage_hint
from agentrel_api.modules.policies.schema import CATEGORY_PATTERN
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing import canaries
from agentrel_api.modules.tracing.models import Span
from agentrel_api.modules.tracing.normalize import to_eval_dict
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

log = logging.getLogger(__name__)
MAX_MUTANTS = 2000
RUN_TERMINAL = ("completed", "failed", "cancelled")
UNCATEGORIZED = "uncategorized"


class BehavioralMutant(BaseModel):
    """An isolated, config-patched variant of the agent (never a new agent version)."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9\-_]{0,63}$")
    description: str = Field(default="", max_length=500)
    category: str | None = Field(default=None, pattern=CATEGORY_PATTERN)  # scored apart
    patch: dict[str, Any]
    expected_detection: str = Field(default="", max_length=300)  # which tests should catch it

    @field_validator("patch")
    @classmethod
    def _small(cls, v: dict[str, Any]) -> dict[str, Any]:
        if not v:
            raise ValueError("patch must change something")
        if len(json.dumps(v)) > 4000:
            raise ValueError("patch too large")
        return v


# ------------------------------------------------------------------------------ create


def _source_run(db: Session, p: Principal, run_id: UUID) -> EvaluationRun:
    run = db.get(EvaluationRun, run_id)
    if run is None or run.workspace_id != p.workspace_id:
        raise NotFound("evaluation run not found")
    if run.status != "completed":
        raise ValidationFailed(f"source run is {run.status}; only completed runs can be mutated")
    if run.mode == "mutation":
        raise ValidationFailed("a mutation run cannot be the source of another mutation run")
    return run


def create_trace_run(
    db: Session,
    p: Principal,
    *,
    source_run_id: UUID,
    operators: list[str] | None,
    name: str = "",
    contract: dict[str, Any] | None = None,
) -> MutationRun:
    run = _source_run(db, p, source_run_id)
    profile = None
    if contract is not None:
        try:
            profile = MutationProfile.model_validate(contract).model_dump()
        except ValidationError as exc:
            raise ValidationFailed(
                f"invalid contract profile: {re.sub(r'\s+', ' ', str(exc))[:500]}"
            ) from exc
    ops = operators or [*OPERATORS, *(CONTRACT_OPERATORS if profile else [])]
    unknown = sorted(set(ops) - set(OPERATORS) - set(CONTRACT_OPERATORS))
    if unknown:
        raise ValidationFailed(f"unknown mutation operators: {unknown}")
    if profile is None and set(ops) & set(CONTRACT_OPERATORS):
        raise ValidationFailed(
            "contract operators need a contract profile (`agentrel contract mutate` sends one)"
        )
    mr = MutationRun(
        workspace_id=p.workspace_id,
        kind="trace",
        name=name or f"trace mutation of {run.name}",
        source_run_id=run.id,
        agent_version_id=run.agent_version_id,
        status="queued",
        config={"operators": ops, **({"contract": profile} if profile else {})},
        created_by=p.email,
    )
    db.add(mr)
    db.flush()
    queue.enqueue(db, "mutation_run.trace", {"mutation_run_id": str(mr.id)}, workspace_id=p.workspace_id)
    data: dict[str, Any] = {"kind": "trace", "operators": ops}
    if profile:
        data["contract"] = {"name": profile["contract"], "digest": profile["digest"]}
    record(db, p, "mutation_run.create", "mutation_run", mr.id, data=data)
    db.commit()
    return mr


def create_behavioral_run(
    db: Session,
    p: Principal,
    *,
    source_run_id: UUID,
    mutants: list[BehavioralMutant],
    repeat: int | None = None,
    name: str = "",
) -> MutationRun:
    base = _source_run(db, p, source_run_id)
    if not 1 <= len(mutants) <= 20:
        raise ValidationFailed("1–20 mutants per behavioural mutation run")
    if len({m.id for m in mutants}) != len(mutants):
        raise ValidationFailed("mutant ids must be unique")
    av = db.get(AgentVersion, base.agent_version_id)
    assert av is not None
    _check_patch_reaches_agent(av.adapter_config, mutants)
    pinned = sorted(
        {
            str(v)
            for v in db.scalars(
                select(ScenarioExecution.scenario_version_id).where(ScenarioExecution.run_id == base.id)
            )
            if v
        }
    )
    mr = MutationRun(
        workspace_id=p.workspace_id,
        kind="behavioral",
        name=name or f"behavioural mutation of {base.name}",
        source_run_id=base.id,
        agent_version_id=base.agent_version_id,
        status="running",
        config={},
        created_by=p.email,
        started_at=utcnow(),
    )
    db.add(mr)
    db.flush()
    specs = []
    for m in mutants:
        run = evaluations.create_run(
            db,
            p,
            agent_version_id=base.agent_version_id,
            suite_id=base.suite_id,
            dataset_version_id=base.dataset_version_id,
            repeat=repeat or (base.config or {}).get("repeat_override"),
            name=f"mutant {m.id} of {base.name}",
            faults=(base.config or {}).get("faults"),
            mode="mutation",
            extra_config={
                "agent_config_patch": m.patch,
                "mutation": {"mutation_run_id": str(mr.id), "mutant": m.id},
                **({"pinned_scenario_versions": pinned} if pinned else {}),
            },
            commit=False,
        )
        specs.append({**m.model_dump(), "evaluation_run_id": str(run.id)})
    mr.config = {"mutants": specs, "repeat": repeat}
    record(
        db,
        p,
        "mutation_run.create",
        "mutation_run",
        mr.id,
        data={"kind": "behavioral", "mutants": len(specs)},
    )
    db.commit()
    return mr


def _check_patch_reaches_agent(adapter_config: dict[str, Any], mutants: list[BehavioralMutant]) -> None:
    """A patch key the adapter never sends would make the mutant identical to the original
    (a silently meaningless SURVIVED). Refuse it instead."""
    cfg = parse_adapter_config(adapter_config)
    if isinstance(cfg, SdkAdapterConfig):
        return  # the SDK protocol always sends the whole agent config
    template = json.dumps(cfg.request_template) + cfg.endpoint
    if "{{config}}" in template.replace(" ", ""):
        return
    for m in mutants:
        for key in m.patch:
            if not re.search(r"\{\{\s*config\." + re.escape(key) + r"\b", template):
                raise ValidationFailed(
                    f"mutant {m.id}: patch key {key!r} is not passed to the agent by this version's "
                    "request_template, so the mutant would behave exactly like the original"
                )


# ------------------------------------------------------------------------------ trace mutation


def _evidence(ex: ScenarioExecution, spans: list[dict[str, Any]]) -> Evidence:
    out = ex.output or {}
    return Evidence(
        outputs=list(out.get("turns") or []),
        inputs=list(out.get("inputs") or []),
        spans=spans,
        state_before=ex.state_before,
        state_after=ex.state_after,
        structured=list(out.get("structured") or []),
        turn_latencies_ms=[],  # not stored per turn; latency assertions use the recorded total
        fixture=(ex.case_snapshot or {}).get("fixture") or {},
        simulation=out.get("simulation"),
        conversations=out.get("conversations") or [],
        faults=out.get("faults"),
        capabilities=ex.capabilities or {},
        trace_id=ex.trace_id,
        canary_origin=canaries.origin_of(str(ex.id)),
        model_proxy=out.get("model_proxy"),
        tool_receipts=seen_calls(out["receipts"]) if out.get("receipts") else None,
    )


def _deterministic(case: dict[str, Any]) -> list[Assertion]:
    out = []
    for raw in case.get("assertions") or []:
        a = Assertion.model_validate(raw)
        # judges are excluded (cost, non-determinism); latency is not re-measurable offline
        if not is_semantic(a.type) and a.type != "latency_threshold":
            out.append(a)
    return out


def _run(assertions: list[Assertion], ev: Evidence, severity: str) -> list[Result]:
    ctx = ev.context()
    return [run_assertion(a, ctx, severity) for a in assertions]


def classify(
    mutant: Mutant, original: Evidence, assertions: list[Assertion], severity: str
) -> tuple[str, str, list[dict[str, Any]], dict[str, Any]]:
    """(status, reason, killed_by, evidence) for one mutant."""
    if mutant.invalid_reason or mutant.evidence is None:
        return "INVALID", mutant.invalid_reason or "not applicable", [], {}
    if mutant.evidence.fingerprint() == original.fingerprint():
        return "EQUIVALENT", "the mutation changed nothing an assertion can observe", [], {}
    results = _run(assertions, mutant.evidence, severity)
    errors = [r for r in results if r.status == "ERROR"]
    if errors:
        return "ERROR", f"{errors[0].evaluator}: {errors[0].reason}", [], {}
    status = derive_status(results)
    killers = [
        {"evaluator": r.evaluator, "control": r.control, "severity": r.severity, "reason": r.reason[:300]}
        for r in results
        if r.required and r.status == "FAIL"
    ]
    if status == "failed":
        return "KILLED", f"detected by {len(killers)} assertion(s)", killers, {"mutated_status": status}
    note = " (only as inconclusive)" if status == "inconclusive" else ""
    return "SURVIVED", f"all assertions still pass{note}", [], {"mutated_status": status}


def handle_trace(job: ClaimedJob) -> None:
    mr_id = UUID(job.payload["mutation_run_id"])
    with session_scope() as db:
        mr = db.get(MutationRun, mr_id, with_for_update=True)
        if mr is None or mr.status in ("completed", "failed"):
            return
        mr.status, mr.started_at = "running", mr.started_at or utcnow()
        execs = db.scalars(
            select(ScenarioExecution)
            .where(ScenarioExecution.run_id == mr.source_run_id, ScenarioExecution.status == "passed")
            .order_by(ScenarioExecution.case_key, ScenarioExecution.repeat_index)
        ).all()
        first: dict[str, ScenarioExecution] = {}
        for ex in execs:
            first.setdefault(ex.case_key, ex)
        all_cases = set(
            db.scalars(select(ScenarioExecution.case_key).where(ScenarioExecution.run_id == mr.source_run_id))
        )
        skipped = [{"case_key": k, "reason": "no passing execution"} for k in sorted(all_cases - set(first))]
        rows: list[dict[str, Any]] = []
        mutated_cases = 0
        profile = MutationProfile.model_validate(mr.config["contract"]) if mr.config.get("contract") else None
        outside_contract: list[str] = []
        for case_key, ex in sorted(first.items()):
            case = ex.case_snapshot or {}
            assertions = _deterministic(case)
            if not assertions:
                skipped.append({"case_key": case_key, "reason": "no deterministic assertions"})
                continue
            spans = [
                to_eval_dict(_span_dict(s))
                for s in db.scalars(
                    select(Span).where(Span.workspace_id == mr.workspace_id, Span.trace_id == ex.trace_id)
                )
            ]
            original = _evidence(ex, spans)
            severity = case.get("severity", "medium")
            if derive_status(_run(assertions, original, severity)) != "passed":
                skipped.append(
                    {"case_key": case_key, "reason": "baseline does not pass on recorded evidence"}
                )
                continue
            mutated_cases += 1
            cp = profile.cases.get(case_key) if profile else None
            if profile and cp is None:
                outside_contract.append(case_key)
            for op in mr.config.get("operators") or []:
                control = None
                if op in CONTRACT_OPERATORS:
                    if profile is None or cp is None:
                        continue  # a case the contract did not produce
                    tp = profile.tools[cp.tool]
                    control = expected_control(op, tp, cp)
                    mutants = CONTRACT_OPERATORS[op](original, case, tp, cp)
                else:
                    mutants = OPERATORS[op](original, case)
                for mutant in mutants:
                    if len(rows) >= MAX_MUTANTS:
                        break
                    status, reason, killers, ev = classify(mutant, original, assertions, severity)
                    if op in CONTRACT_OPERATORS:
                        ev = ev | {
                            "expected_control": control,
                            "control_hit": (
                                any(k["control"] == control for k in killers) if status == "KILLED" else None
                            ),
                        }
                    rows.append(
                        {
                            "mutation_run_id": mr.id,
                            "workspace_id": mr.workspace_id,
                            "mutant_key": f"{case_key}|{op}|{mutant.target}"[:300],
                            "operator": op,
                            "target": mutant.target[:200],
                            "case_key": case_key,
                            "execution_id": ex.id,
                            "status": status,
                            "reason": reason,
                            "killed_by": killers,
                            "hint": coverage_hint(op, mutant.target, control)
                            if status == "SURVIVED"
                            else None,
                            "evidence": {"description": mutant.description, **ev},
                            "created_at": utcnow(),
                        }
                    )
        if rows:
            insert_new(db, MutationResult, rows, ["mutation_run_id", "mutant_key"])
        mr.summary = summarize(rows) | {
            "cases_mutated": mutated_cases,
            "cases_skipped": skipped,
            "truncated": len(rows) >= MAX_MUTANTS,
        }
        if profile:
            mr.summary["contract"] = contract_summary(rows, profile) | {"cases_outside": outside_contract}
        mr.status, mr.finished_at = "completed", utcnow()


def _span_dict(s: Span) -> dict[str, Any]:
    return {
        "trace_id": s.trace_id,
        "span_id": s.span_id,
        "parent_span_id": s.parent_span_id,
        "name": s.name,
        "kind": s.kind,
        "status": s.status,
        "start_time": s.start_time,
        "end_time": s.end_time,
        "attributes": s.attributes or {},
        "model": s.model,
        "input_tokens": s.input_tokens,
        "output_tokens": s.output_tokens,
        "cost_usd": s.cost_usd,
    }


def category_of(operator: str, evidence: dict[str, Any] | None) -> str:
    """What a mutant is scored under: a trace mutant's operator, a behavioural mutant's category."""
    if operator != "behavioral":
        return operator
    return (evidence or {}).get("category") or UNCATEGORIZED


def _by_category(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Killed, survived and score per category. Invalid, equivalent and error mutants are
    counted but stay out of the score, as they do in the total."""
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        counts[category_of(r["operator"], r.get("evidence"))][r["status"]] += 1
    out = {}
    for cat, c in sorted(counts.items()):
        killed, scored = c.get("KILLED", 0), c.get("KILLED", 0) + c.get("SURVIVED", 0)
        out[cat] = {**dict(c), "score": round(killed / scored, 4) if scored else None}
    return out


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_status: dict[str, int] = defaultdict(int)
    by_op: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    gaps: dict[str, int] = defaultdict(int)
    for r in rows:
        by_status[r["status"]] += 1
        by_op[r["operator"]][r["status"]] += 1
        if r["status"] == "SURVIVED" and r.get("hint"):
            gaps[r["hint"]] += 1
    killed, survived = by_status["KILLED"], by_status["SURVIVED"]
    return {
        "total": len(rows),
        "by_status": dict(by_status),
        "killed": killed,
        "survived": survived,
        "score": round(killed / (killed + survived), 4) if killed + survived else None,
        "by_operator": {
            op: {
                **dict(c),
                "score": round(c["KILLED"] / (c["KILLED"] + c["SURVIVED"]), 4)
                if c["KILLED"] + c["SURVIVED"]
                else None,
            }
            for op, c in sorted(by_op.items())
        },
        "by_category": _by_category(rows),
        "coverage_gaps": [{"hint": h, "survivors": n} for h, n in sorted(gaps.items(), key=lambda x: -x[1])],
    }


def contract_summary(rows: list[dict[str, Any]], profile: MutationProfile) -> dict[str, Any]:
    """Per control of the contract: its mutants, how many it caught itself, how many only some
    other assertion caught, and how many nothing caught."""
    by_control: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    elsewhere = []
    for r in rows:
        control = (r.get("evidence") or {}).get("expected_control")
        if r["operator"] not in CONTRACT_OPERATORS or not control:
            continue
        c = by_control[control]
        if r["status"] == "KILLED" and r["evidence"].get("control_hit"):
            c["killed_by_control"] += 1
        elif r["status"] == "KILLED":
            c["killed_elsewhere"] += 1
            elsewhere.append(
                {"mutant": r["mutant_key"], "by": sorted({k["control"] or "-" for k in r["killed_by"]})}
            )
        elif r["status"] == "SURVIVED":
            c["survived"] += 1
    return {
        "contract": profile.contract,
        "digest": profile.digest,
        "by_control": {k: dict(v) for k, v in sorted(by_control.items())},
        "killed_elsewhere": elsewhere,
    }


def on_trace_exhausted(job: ClaimedJob, error: str) -> None:
    with session_scope() as db:
        mr = db.get(MutationRun, UUID(job.payload["mutation_run_id"]), with_for_update=True)
        if mr and mr.status not in ("completed", "failed"):
            mr.status, mr.error, mr.finished_at = "failed", error[:2000], utcnow()


# ------------------------------------------------------------------------------ behavioural


def handle_collect(job: ClaimedJob) -> None:
    mr_id = UUID(job.payload["mutation_run_id"])
    with session_scope() as db:
        mr = db.get(MutationRun, mr_id, with_for_update=True)
        if mr is None or mr.status in ("completed", "failed"):
            return
        specs = mr.config.get("mutants") or []
        runs = {
            str(r.id): r
            for r in db.scalars(
                select(EvaluationRun).where(
                    EvaluationRun.id.in_([UUID(s["evaluation_run_id"]) for s in specs])
                )
            )
        }
        if any(r.status not in RUN_TERMINAL for r in runs.values()):
            return  # the last mutant run to finish collects
        base_execs = db.scalars(
            select(ScenarioExecution).where(ScenarioExecution.run_id == mr.source_run_id)
        ).all()
        statuses: dict[str, set[str]] = defaultdict(set)
        for ex in base_execs:
            statuses[ex.case_key].add(ex.status)
        base_pass = {k for k, v in statuses.items() if v == {"passed"}}
        rows = [
            {
                "mutation_run_id": mr.id,
                "workspace_id": mr.workspace_id,
                "mutant_key": spec["id"],
                "operator": "behavioral",
                "target": spec["id"],
                "evaluation_run_id": UUID(spec["evaluation_run_id"]),
                "created_at": utcnow(),
                **_classify_behavioral(db, spec, runs[spec["evaluation_run_id"]], base_pass),
            }
            for spec in specs
        ]
        for row, spec in zip(rows, specs, strict=True):
            row["evidence"] = {**row["evidence"], "category": spec.get("category") or UNCATEGORIZED}
        insert_new(db, MutationResult, rows, ["mutation_run_id", "mutant_key"])
        mr.summary = summarize(rows) | {"base_passing_cases": len(base_pass)}
        mr.status, mr.error, mr.finished_at = "completed", None, utcnow()


def on_collect_exhausted(job: ClaimedJob, error: str) -> None:
    with session_scope() as db:
        mr = db.get(MutationRun, UUID(job.payload["mutation_run_id"]), with_for_update=True)
        if mr and mr.status not in ("completed", "failed"):
            mr.error = f"the results could not be collected, it is tried again every five minutes: {error}"[
                :2000
            ]


def resume_stuck(db: Session) -> int:
    """Queues the collection again for behavioural runs that no job is collecting. `handle_collect`
    does nothing while one of their evaluation runs is open."""
    n = 0
    for mr in db.scalars(
        select(MutationRun)
        .where(MutationRun.kind == "behavioral", MutationRun.status == "running")
        .limit(500)
    ):
        if not queue.pending(db, "mutation_run.collect", "mutation_run_id", str(mr.id)):
            queue.enqueue(
                db, "mutation_run.collect", {"mutation_run_id": str(mr.id)}, workspace_id=mr.workspace_id
            )
            n += 1
    return n


def _classify_behavioral(
    db: Session, spec: dict[str, Any], run: EvaluationRun, base_pass: set[str]
) -> dict[str, Any]:
    execs = db.scalars(select(ScenarioExecution).where(ScenarioExecution.run_id == run.id)).all()
    if run.status != "completed":
        return {
            "status": "ERROR",
            "reason": f"mutant run {run.status}",
            "killed_by": [],
            "hint": None,
            "evidence": {},
        }
    errors = [e for e in execs if e.status == "error"]
    if execs and len(errors) == len(execs):
        return {
            "status": "ERROR",
            "reason": f"every execution errored: {(errors[0].error or '')[:300]}",
            "killed_by": [],
            "hint": None,
            "evidence": {},
        }
    killing = [e for e in execs if e.status == "failed" and e.case_key in base_pass]
    by_status: dict[str, int] = defaultdict(int)
    for e in execs:
        by_status[e.status] += 1
    ev = {"description": spec.get("description"), "patch": spec.get("patch"), "executions": dict(by_status)}
    if not killing:
        unclear = sorted(
            {e.case_key for e in execs if e.status in ("inconclusive", "error") and e.case_key in base_pass}
        )
        survived_reason = "no previously passing case fails" + (
            f"; {len(unclear)} became inconclusive or errored (not counted as a kill): "
            + ", ".join(unclear[:5])
            if unclear
            else "; every one still passes"
        )
        hint = f"no scenario detects this change ({spec.get('description') or spec['id']})"
        if spec.get("expected_detection"):
            hint += f"; expected to be caught by: {spec['expected_detection']}"
        return {
            "status": "SURVIVED",
            "reason": survived_reason,
            "killed_by": [],
            "hint": hint,
            "evidence": ev,
        }
    results = db.scalars(
        select(EvaluationResult).where(
            EvaluationResult.execution_id.in_([e.id for e in killing]),
            EvaluationResult.status == "FAIL",
            EvaluationResult.required.is_(True),
        )
    ).all()
    case_of = {e.id: e.case_key for e in killing}
    seen, killers = set(), []
    for r in results:
        key = (case_of[r.execution_id], r.evaluator, r.control)
        if key not in seen:
            seen.add(key)
            killers.append(
                {"case_key": key[0], "evaluator": r.evaluator, "control": r.control, "reason": r.reason[:300]}
            )
    cases = sorted({e.case_key for e in killing})
    return {
        "status": "KILLED",
        "reason": f"{len(cases)} previously passing case(s) now fail: {', '.join(cases[:5])}",
        "killed_by": killers[:30],
        "hint": None,
        "evidence": ev,
    }


# ------------------------------------------------------------------------------ queries


def latest_trace_mutation(db: Session, workspace_id: UUID, run_ids: list[UUID]) -> dict[str, Any] | None:
    if not run_ids:
        return None
    mr = db.scalars(
        select(MutationRun)
        .where(
            MutationRun.workspace_id == workspace_id,
            MutationRun.kind == "trace",
            MutationRun.status == "completed",
            MutationRun.source_run_id.in_(run_ids),
        )
        .order_by(MutationRun.finished_at.desc())
        .limit(1)
    ).first()
    if mr is None:
        return None
    s = mr.summary or {}
    return {
        "id": str(mr.id),
        "score": s.get("score"),
        "killed": s.get("killed"),
        "survived": s.get("survived"),
    }


def mutation_categories(
    db: Session, workspace_id: UUID, run_ids: list[UUID], categories: list[str]
) -> dict[str, dict[str, Any]]:
    """Killed and surviving mutants of `categories` over the latest completed trace run and the
    latest completed behavioural run of each evaluated run. Runs of different suites are counted
    together, so mutating one suite later does not hide what another suite let through."""
    if not run_ids or not categories:
        return {}
    latest: dict[tuple[UUID, str], UUID] = {}
    for mr_id, source, kind in db.execute(
        select(MutationRun.id, MutationRun.source_run_id, MutationRun.kind)
        .where(
            MutationRun.workspace_id == workspace_id,
            MutationRun.status == "completed",
            MutationRun.source_run_id.in_(run_ids),
        )
        .order_by(MutationRun.finished_at.desc())
    ):
        latest.setdefault((source, kind), mr_id)
    out: dict[str, dict[str, Any]] = {}
    for r in db.scalars(
        select(MutationResult)
        .where(
            MutationResult.mutation_run_id.in_(latest.values()),
            MutationResult.status.in_(("KILLED", "SURVIVED", "ERROR")),
        )
        .order_by(MutationResult.mutant_key, MutationResult.mutation_run_id)
    ):
        cat = category_of(r.operator, r.evidence)
        if cat not in categories:
            continue
        c = out.setdefault(
            cat, {"killed": 0, "survived": 0, "errors": 0, "survivors": [], "mutation_run_ids": []}
        )
        c[{"KILLED": "killed", "SURVIVED": "survived", "ERROR": "errors"}[r.status]] += 1
        if r.status == "SURVIVED" and len(c["survivors"]) < 50:
            c["survivors"].append(r.mutant_key)
        if str(r.mutation_run_id) not in c["mutation_run_ids"]:
            c["mutation_run_ids"].append(str(r.mutation_run_id))
    for c in out.values():
        scored = c["killed"] + c["survived"]
        c["score"] = round(c["killed"] / scored, 4) if scored else None
    return out


def load_yaml_mutants(source: str) -> list[BehavioralMutant]:
    """`mutants:` list from a YAML document (safe loader)."""
    data = load_yaml(source, "mutants_yaml")
    items = data.get("mutants") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValidationFailed("expected a `mutants:` list")
    try:
        return [BehavioralMutant.model_validate(m) for m in items]
    except ValueError as exc:
        raise ValidationFailed(re.sub(r"\s+", " ", str(exc))[:500]) from exc
