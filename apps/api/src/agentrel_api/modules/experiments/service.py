from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.errors import NotFound, ValidationFailed
from agentrel_api.modules.agents.models import AgentVersion
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.evaluations import service as evaluations
from agentrel_api.modules.evaluations.models import EvaluationResult, EvaluationRun, ScenarioExecution
from agentrel_api.modules.experiments.compare import compare
from agentrel_api.modules.experiments.models import Experiment
from agentrel_api.modules.judges.runner import state_changes
from agentrel_api.modules.scenarios.models import Scenario, ScenarioVersion, SuiteScenario, TestSuite
from agentrel_api.modules.tracing.models import Span

CONFIG_FIELDS = (
    "model_identifier",
    "model_parameters",
    "prompt_version",
    "agent_config",
    "adapter_config",
    "tool_schemas",
    "guardrail_config",
)


def _version(db: Session, p: Principal, vid: UUID) -> AgentVersion:
    av = db.get(AgentVersion, vid)
    if av is None or av.workspace_id != p.workspace_id:
        raise NotFound("agent version not found")
    return av


def _run(db: Session, p: Principal, rid: UUID) -> EvaluationRun:
    r = db.get(EvaluationRun, rid)
    if r is None or r.workspace_id != p.workspace_id:
        raise NotFound("evaluation run not found")
    return r


def pinned_suite_versions(db: Session, suite_id: UUID) -> list[str]:
    rows = db.scalars(
        select(ScenarioVersion.id)
        .join(Scenario, Scenario.id == ScenarioVersion.scenario_id)
        .join(SuiteScenario, SuiteScenario.scenario_id == Scenario.id)
        .where(SuiteScenario.suite_id == suite_id, ScenarioVersion.version == Scenario.latest_version)
    ).all()
    return [str(r) for r in rows]


def create(db: Session, p: Principal, body: Any) -> Experiment:
    base, cand = _version(db, p, body.baseline_version_id), _version(db, p, body.candidate_version_id)
    if base.agent_id != cand.agent_id:
        raise ValidationFailed("baseline and candidate must be versions of the same agent")
    if base.id == cand.id:
        raise ValidationFailed("baseline and candidate must differ")
    if body.suite_id is None and body.dataset_version_id is None:
        raise ValidationFailed("provide suite_id and/or dataset_version_id")
    extra: dict[str, Any] = {"experiment": body.name}
    if body.suite_id:
        suite = db.get(TestSuite, body.suite_id)
        if suite is None or suite.workspace_id != p.workspace_id:
            raise NotFound("test suite not found")
        # Both runs execute exactly the same scenario versions (fair comparison).
        extra["pinned_scenario_versions"] = pinned_suite_versions(db, body.suite_id)
    runs = []
    for av, role in ((base, "baseline"), (cand, "candidate")):
        runs.append(
            evaluations.create_run(
                db,
                p,
                agent_version_id=av.id,
                suite_id=body.suite_id,
                dataset_version_id=body.dataset_version_id,
                repeat=body.repeat,
                name=f"{body.name} · {role} {av.version}",
                extra_config={**extra, "role": role},
                commit=False,
            )
        )
    exp = Experiment(
        workspace_id=p.workspace_id,
        name=body.name,
        hypothesis=body.hypothesis,
        description=body.description,
        agent_id=base.agent_id,
        baseline_version_id=base.id,
        candidate_version_id=cand.id,
        suite_id=body.suite_id,
        dataset_version_id=body.dataset_version_id,
        environment=body.environment,
        repeat=body.repeat,
        baseline_run_id=runs[0].id,
        candidate_run_id=runs[1].id,
        config={"mode": "launched"},
        created_by=p.email,
    )
    db.add(exp)
    db.flush()
    record(
        db,
        p,
        "experiment.create",
        "experiment",
        exp.id,
        data={"baseline_run_id": str(runs[0].id), "candidate_run_id": str(runs[1].id)},
    )
    db.commit()
    return exp


def attach(db: Session, p: Principal, body: Any) -> Experiment:
    """Experiment over two existing runs; comparability is checked, not assumed."""
    rb, rc = _run(db, p, body.baseline_run_id), _run(db, p, body.candidate_run_id)
    base, cand = _version(db, p, rb.agent_version_id), _version(db, p, rc.agent_version_id)
    if base.agent_id != cand.agent_id:
        raise ValidationFailed("runs must evaluate versions of the same agent")
    exp = Experiment(
        workspace_id=p.workspace_id,
        name=body.name,
        hypothesis=body.hypothesis,
        description=body.description,
        agent_id=base.agent_id,
        baseline_version_id=base.id,
        candidate_version_id=cand.id,
        suite_id=rb.suite_id,
        dataset_version_id=rb.dataset_version_id,
        environment=body.environment,
        repeat=None,
        baseline_run_id=rb.id,
        candidate_run_id=rc.id,
        config={"mode": "attached"},
        created_by=p.email,
    )
    db.add(exp)
    db.flush()
    record(
        db,
        p,
        "experiment.attach",
        "experiment",
        exp.id,
        data={"baseline_run_id": str(rb.id), "candidate_run_id": str(rc.id)},
    )
    db.commit()
    return exp


def bundle(db: Session, run: EvaluationRun) -> dict[str, Any]:
    execs = db.scalars(select(ScenarioExecution).where(ScenarioExecution.run_id == run.id)).all()
    digests: dict[str, str] = {}
    repeats: dict[str, int] = defaultdict(int)
    tokens = 0
    for e in execs:
        src = (e.case_snapshot or {}).get("source") or {}
        digests[e.case_key] = str(
            src.get("digest") or src.get("dataset_item_id") or src.get("scenario_version_id")
        )
        repeats[e.case_key] += 1
        u = (e.output or {}).get("llm_usage") or {}
        sim = ((e.output or {}).get("simulation") or {}).get("usage") or {}
        tokens += int(u.get("prompt_tokens") or 0) + int(u.get("completion_tokens") or 0)
        tokens += int(sim.get("prompt_tokens") or 0) + int(sim.get("completion_tokens") or 0)
    crit: dict[str, int] = defaultdict(int)
    rows = db.execute(
        select(ScenarioExecution.case_key)
        .join(EvaluationResult, EvaluationResult.execution_id == ScenarioExecution.id)
        .where(
            EvaluationResult.run_id == run.id,
            EvaluationResult.status == "FAIL",
            EvaluationResult.severity == "critical",
            EvaluationResult.required.is_(True),
        )
    ).all()
    for (k,) in rows:
        crit[k] += 1
    return {
        "run": {
            "id": str(run.id),
            "status": run.status,
            "dataset_version_id": str(run.dataset_version_id) if run.dataset_version_id else None,
            "mode": run.mode,
            "faults": (run.config or {}).get("faults") or [],
        },
        "metrics": evaluations.run_metrics(db, [run.id]),
        "case_digests": digests,
        "repeats": dict(repeats),
        "case_critical": dict(crit),
        "eval_tokens": tokens,
    }


def config_diff(base: AgentVersion, cand: AgentVersion) -> list[dict[str, Any]]:
    a = {f: getattr(base, f) for f in CONFIG_FIELDS}
    b = {f: getattr(cand, f) for f in CONFIG_FIELDS}
    return state_changes(a, b)


def compare_runs(db: Session, p: Principal, baseline_run_id: UUID, candidate_run_id: UUID) -> dict[str, Any]:
    rb, rc = _run(db, p, baseline_run_id), _run(db, p, candidate_run_id)
    result = compare(bundle(db, rb), bundle(db, rc))
    vb, vc = db.get(AgentVersion, rb.agent_version_id), db.get(AgentVersion, rc.agent_version_id)
    assert vb is not None and vc is not None
    result["config_diff"] = config_diff(vb, vc)
    result["baseline"] = {"run_id": str(rb.id), "version": vb.version, "status": rb.status}
    result["candidate"] = {"run_id": str(rc.id), "version": vc.version, "status": rc.status}
    return result


def _tool_sequence(db: Session, ex: ScenarioExecution) -> list[dict[str, Any]]:
    if not ex.trace_id:
        return []
    spans = db.scalars(
        select(Span)
        .where(Span.workspace_id == ex.workspace_id, Span.trace_id == ex.trace_id, Span.kind == "tool")
        .order_by(Span.start_time)
    ).all()
    return [
        {
            "tool": (s.attributes or {}).get("tool.name", s.name),
            "status": (s.attributes or {}).get("tool.status"),
            "arguments": (s.attributes or {}).get("tool.arguments"),
        }
        for s in spans
    ]


def side_by_side(db: Session, p: Principal, exp: Experiment, case_key: str) -> dict[str, Any]:
    out: dict[str, Any] = {"case_key": case_key}
    for role, rid in (("baseline", exp.baseline_run_id), ("candidate", exp.candidate_run_id)):
        execs = db.scalars(
            select(ScenarioExecution)
            .where(ScenarioExecution.run_id == rid, ScenarioExecution.case_key == case_key)
            .order_by(ScenarioExecution.repeat_index)
        ).all()
        items = []
        for e in execs:
            results = db.scalars(
                select(EvaluationResult)
                .where(EvaluationResult.execution_id == e.id)
                .order_by(EvaluationResult.assertion_index)
            ).all()
            items.append(
                {
                    "id": str(e.id),
                    "repeat_index": e.repeat_index,
                    "status": e.status,
                    "trace_id": e.trace_id,
                    "latency_ms": e.latency_ms,
                    "error": e.error,
                    "inputs": (e.output or {}).get("inputs") or (e.case_snapshot or {}).get("steps") or [],
                    "outputs": (e.output or {}).get("turns") or [],
                    "simulation": (e.output or {}).get("simulation"),
                    "tools": _tool_sequence(db, e),
                    "results": [
                        {
                            "evaluator": r.evaluator,
                            "status": r.status,
                            "severity": r.severity,
                            "control": r.control,
                            "reason": r.reason,
                            "required": r.required,
                        }
                        for r in results
                    ],
                    "state_changes": state_changes(e.state_before, e.state_after),
                }
            )
        out[role] = items
    return out


def status_of(db: Session, exp: Experiment) -> str:
    runs = [db.get(EvaluationRun, exp.baseline_run_id), db.get(EvaluationRun, exp.candidate_run_id)]
    statuses = {r.status if r else "missing" for r in runs}
    if statuses == {"completed"}:
        return "completed"
    if statuses & {"failed", "cancelled"}:
        return "failed"
    return "running"
