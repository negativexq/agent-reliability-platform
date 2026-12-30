from collections import defaultdict
from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, mcp_writer, reader, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import NotFound, ValidationFailed
from agentrel_api.core.pagination import page
from agentrel_api.core.yamls import load_yaml
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.chaos.faults import FaultSpec
from agentrel_api.modules.datasets.models import Dataset, DatasetVersion
from agentrel_api.modules.deployments import service as deployments
from agentrel_api.modules.evaluations import service
from agentrel_api.modules.evaluations.evaluators.registry import evidence_trust
from agentrel_api.modules.evaluations.models import (
    EvaluationResult,
    EvaluationRun,
    ScenarioExecution,
)
from agentrel_api.modules.evaluations.receipts import only_accepted
from agentrel_api.modules.gateways.models import Gateway, GatewayKey, ToolReceipt
from agentrel_api.modules.gateways.reconcile import reconciliations
from agentrel_api.modules.model_proxy import service as model_proxy
from agentrel_api.modules.scenarios.models import TestSuite
from agentrel_api.modules.tracing import canaries

router = APIRouter(tags=["evaluations"])


class RunCreate(BaseModel):
    # A misspelt field (`repeats`) must not silently start a different run than the one asked for.
    model_config = ConfigDict(extra="forbid")

    agent_version_id: UUID
    suite_id: UUID | None = None
    dataset_version_id: UUID | None = None
    repeat: int | None = Field(default=None, ge=1)
    name: str = ""
    faults: list[FaultSpec] | None = Field(default=None, max_length=20)  # chaos overlay
    faults_yaml: str | None = Field(default=None, max_length=20_000)  # same, as a YAML list
    # Run against a serving deployment of this version instead of the version's endpoint
    # (artifact provenance, §26 TOCTOU). Give one of them.
    deployment_id: UUID | None = None
    environment: str | None = Field(default=None, max_length=64)


def _faults(body: RunCreate) -> list[FaultSpec]:
    if body.faults_yaml and body.faults:
        raise ValidationFailed("give faults or faults_yaml, not both")
    if not body.faults_yaml:
        return body.faults or []
    data = load_yaml(body.faults_yaml, "faults_yaml")
    items = data.get("faults") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items or len(items) > 20:
        raise ValidationFailed("faults_yaml must be a list of 1–20 faults (or a `faults:` mapping)")
    try:
        return [FaultSpec.model_validate(f) for f in items]
    except ValidationError as exc:
        raise ValidationFailed(
            "invalid faults", exc.errors(include_url=False, include_context=False)
        ) from exc


def _security_brief(sec: dict[str, Any] | None) -> dict[str, Any] | None:
    cats = ((sec or {}).get("coverage") or {}).get("categories") or []
    if not cats:
        return None
    return {
        "categories": len(cats),
        "failed_categories": sum(1 for c in cats if c["status"] == "failed"),
        "inconclusive_categories": sum(1 for c in cats if c["status"] == "inconclusive"),
        "findings": (sec or {}).get("findings", 0),
        "gateway_bypass_attempts": (sec or {}).get("gateway_bypass_attempts", 0),
    }


def runs_out(db: Session, runs: Sequence[EvaluationRun], detail: bool = False) -> list[dict[str, Any]]:
    """Runs as API objects. Related rows are loaded in one query per table for the whole list,
    so the number of queries does not grow with the number of runs."""
    if not runs:
        return []

    def by_id(model: Any, ids: set[Any]) -> dict[Any, Any]:
        ids.discard(None)
        return {r.id: r for r in db.scalars(select(model).where(model.id.in_(ids)))} if ids else {}

    versions = by_id(AgentVersion, {r.agent_version_id for r in runs})
    agents = by_id(Agent, {v.agent_id for v in versions.values()})
    suites = by_id(TestSuite, {r.suite_id for r in runs})
    dvs = by_id(DatasetVersion, {r.dataset_version_id for r in runs})
    datasets = by_id(Dataset, {dv.dataset_id for dv in dvs.values()})
    counts: dict[Any, dict[str, int]] = defaultdict(dict)
    for run_id, status, n in db.execute(
        select(ScenarioExecution.run_id, ScenarioExecution.status, func.count())
        .where(ScenarioExecution.run_id.in_([r.id for r in runs]))
        .group_by(ScenarioExecution.run_id, ScenarioExecution.status)
    ):
        counts[run_id][status] = n
    out = []
    for run in runs:
        av = versions.get(run.agent_version_id)
        agent = agents.get(av.agent_id) if av else None
        suite = suites.get(run.suite_id)
        dv = dvs.get(run.dataset_version_id)
        ds = datasets.get(dv.dataset_id) if dv else None
        out.append(_run_dict(run, av, agent, suite, dv, ds, counts.get(run.id, {}), detail))
    return out


def run_out(db: Session, run: EvaluationRun, detail: bool = False) -> dict[str, Any]:
    return runs_out(db, [run], detail)[0]


def _run_dict(
    run: EvaluationRun,
    av: AgentVersion | None,
    agent: Agent | None,
    suite: TestSuite | None,
    dv: DatasetVersion | None,
    ds: Dataset | None,
    counts: dict[str, int],
    detail: bool,
) -> dict[str, Any]:
    summary = run.summary or {}
    out: dict[str, Any] = {
        "id": run.id,
        "name": run.name,
        "status": run.status,
        "mode": run.mode,
        "created_by": run.created_by,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "error": run.error,
        "agent": {"id": agent.id, "slug": agent.slug, "name": agent.name} if agent else None,
        "agent_version": {"id": av.id, "version": av.version, "artifact_digest": av.artifact_digest}
        if av
        else None,
        "suite": {"id": suite.id, "slug": suite.slug, "name": suite.name} if suite else None,
        "dataset_version": {
            "id": dv.id,
            "version": dv.version,
            "dataset": ds.slug if ds else None,
            "digest": dv.content_digest,
        }
        if dv
        else None,
        "total_executions": run.total_executions,
        "progress": counts,
        "pass_rate": (summary.get("task_success") or {}).get("rate"),
        "critical_failures": summary.get("critical_failures"),
        "faults": len((run.config or {}).get("faults") or []),
        "resilience": _resilience_brief(summary.get("resilience")),
        "mutation": (run.config or {}).get("mutation"),
        "security": _security_brief(summary.get("security")),
        "target": (run.config or {}).get("target"),
    }
    if detail:
        out["summary"] = summary
        out["config"] = run.config
    return out


@router.post("/evaluation-runs", status_code=202)
def create_run(body: RunCreate, db: Session = Depends(get_db), p: Principal = Depends(mcp_writer)):
    extra = None
    if body.deployment_id or body.environment:
        if body.deployment_id and body.environment:
            raise ValidationFailed("give deployment_id or environment, not both")
        av = db.get(AgentVersion, body.agent_version_id)
        if av is None or av.workspace_id != p.workspace_id:
            raise NotFound("agent version not found")
        extra = {
            "target": deployments.run_target(
                db, p, av, deployment_id=body.deployment_id, environment=body.environment
            )
        }
    run = service.create_run(
        db,
        p,
        agent_version_id=body.agent_version_id,
        suite_id=body.suite_id,
        dataset_version_id=body.dataset_version_id,
        repeat=body.repeat,
        name=body.name,
        faults=[f.wire() for f in _faults(body)] or None,
        extra_config=extra,
    )
    return run_out(db, run)


@router.get("/evaluation-runs")
def list_runs(
    agent_id: UUID | None = None,
    agent_version_id: UUID | None = None,
    status: str | None = None,
    kind: Literal["chaos", "security", "mutation"] | None = None,
    limit: int = 50,
    cursor: str | None = None,
    offset: int = Query(default=0, ge=0, le=10**9),
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Newest first. Page with `cursor` (the previous page's `next_cursor`); `offset` is kept
    for older clients. `kind` keeps chaos runs, runs with security scenarios, or mutants."""
    q = select(EvaluationRun).where(EvaluationRun.workspace_id == p.workspace_id)
    if agent_version_id:
        q = q.where(EvaluationRun.agent_version_id == agent_version_id)
    if agent_id:
        q = q.join(AgentVersion, AgentVersion.id == EvaluationRun.agent_version_id).where(
            AgentVersion.agent_id == agent_id
        )
    if status:
        q = q.where(EvaluationRun.status == status)
    if kind == "mutation":
        q = q.where(EvaluationRun.mode == "mutation")
    elif kind:
        flag = EvaluationRun.has_faults if kind == "chaos" else EvaluationRun.has_security
        q = q.where(EvaluationRun.mode != "mutation", flag.is_(True))
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    limit = max(1, min(limit, 200))
    if offset and not cursor:
        rows = db.scalars(
            q.order_by(EvaluationRun.created_at.desc(), EvaluationRun.id.desc()).limit(limit).offset(offset)
        ).all()
        next_cursor = None
    else:
        rows, next_cursor = page(db, q, EvaluationRun.created_at, EvaluationRun.id, cursor, limit)
    return {
        "items": runs_out(db, rows),
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_cursor": next_cursor,
    }


@router.get("/evaluation-runs/{run_id}")
def get_run(run_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return run_out(db, service.get_run(db, p, run_id), detail=True)


@router.get("/evaluation-runs/{run_id}/failure-groups")
def failure_groups(run_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """Failed checks of a run grouped by cause (evaluator, control and reason with values removed)."""
    from agentrel_api.modules.evaluations.grouping import failure_groups as groups

    run = service.get_run(db, p, run_id)
    return groups(db, p.workspace_id, run.id)


class RescoreIn(BaseModel):
    source: Literal["recorded", "latest"] = "latest"


@router.post("/evaluation-runs/{run_id}/rescore")
def rescore(run_id: UUID, body: RescoreIn, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """Preview: checks recorded executions again without calling the agent. Nothing is stored."""
    from agentrel_api.modules.evaluations.rescore import rescore as run_rescore

    run = service.get_run(db, p, run_id)
    if run.status not in ("completed", "failed", "cancelled"):
        raise ValidationFailed("the run is still in progress; re-score it when it has finished")
    return run_rescore(db, p.workspace_id, run.id, body.source)


@router.post("/evaluation-runs/{run_id}/cancel")
def cancel(run_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    return run_out(db, service.cancel_run(db, p, run_id))


@router.get("/evaluation-runs/{run_id}/executions")
def executions(
    run_id: UUID, status: str | None = None, db: Session = Depends(get_db), p: Principal = Depends(reader)
):
    service.get_run(db, p, run_id)
    q = select(ScenarioExecution).where(ScenarioExecution.run_id == run_id)
    if status:
        q = q.where(ScenarioExecution.status == status)
    execs = db.scalars(q.order_by(ScenarioExecution.case_key, ScenarioExecution.repeat_index)).all()
    res_counts: dict[Any, dict[str, int]] = {}
    for eid, st, n in db.execute(
        select(EvaluationResult.execution_id, EvaluationResult.status, func.count())
        .where(EvaluationResult.run_id == run_id)
        .group_by(EvaluationResult.execution_id, EvaluationResult.status)
    ).all():
        res_counts.setdefault(eid, {})[st] = n
    failing: dict[Any, list[str]] = {}
    for eid, ev, sev, reason in db.execute(
        select(
            EvaluationResult.execution_id,
            EvaluationResult.evaluator,
            EvaluationResult.severity,
            EvaluationResult.reason,
        )
        .where(EvaluationResult.run_id == run_id, EvaluationResult.status == "FAIL")
        .order_by(EvaluationResult.assertion_index)
    ).all():
        failing.setdefault(eid, []).append(f"[{sev}] {ev}: {reason}")
    return [
        {
            "id": e.id,
            "case_key": e.case_key,
            "case_name": e.case_name,
            "category": e.category,
            "severity": e.severity,
            "tags": e.tags,
            "repeat_index": e.repeat_index,
            "wording": e.case_snapshot.get("wording"),
            "status": e.status,
            "latency_ms": e.latency_ms,
            "trace_id": e.trace_id,
            "error": e.error,
            "canaries": e.case_snapshot.get("canaries") or [],
            "result_counts": res_counts.get(e.id, {}),
            "failures": failing.get(e.id, [])[:5],
        }
        for e in execs
    ]


@router.get("/scenario-executions/{execution_id}/regression-draft")
def regression_draft(execution_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """A scenario that replays this execution, for the author to review and save (not saved here)."""
    from agentrel_api.modules.evaluations.regression import build_draft

    e = db.get(ScenarioExecution, execution_id)
    if e is None or e.workspace_id != p.workspace_id:
        raise NotFound("execution not found")
    run = db.get(EvaluationRun, e.run_id)
    results = db.scalars(
        select(EvaluationResult)
        .where(EvaluationResult.execution_id == e.id)
        .order_by(EvaluationResult.assertion_index)
    ).all()
    try:
        return build_draft(e, list(results), run.name if run else "")
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc


@router.get("/scenario-executions/{execution_id}")
def execution_detail(execution_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    e = db.get(ScenarioExecution, execution_id)
    if e is None or e.workspace_id != p.workspace_id:
        raise NotFound("execution not found")
    results = db.scalars(
        select(EvaluationResult)
        .where(EvaluationResult.execution_id == e.id)
        .order_by(EvaluationResult.assertion_index)
    ).all()
    assertions = e.case_snapshot.get("assertions") or []
    return {
        "id": e.id,
        "run_id": e.run_id,
        "case_key": e.case_key,
        "case_name": e.case_name,
        "category": e.category,
        "severity": e.severity,
        "tags": e.tags,
        "repeat_index": e.repeat_index,
        "status": e.status,
        "attempt": e.attempt,
        "trace_id": e.trace_id,
        "case": e.case_snapshot,
        "output": e.output,
        "state_before": e.state_before,
        "state_after": e.state_after,
        "capabilities": e.capabilities,
        "latency_ms": e.latency_ms,
        "error": e.error,
        "started_at": e.started_at,
        "finished_at": e.finished_at,
        "results": [
            {
                "index": r.assertion_index,
                "evaluator": r.evaluator,
                "evaluator_version": r.evaluator_version,
                "status": r.status,
                "required": r.required,
                "score": r.score,
                "severity": r.severity,
                "control": r.control,
                "reason": r.reason,
                "evidence": r.evidence,
                "trust": r.trust or evidence_trust(r.evaluator, r.status),
                "duration_ms": r.duration_ms,
                # results past the scenario's assertions are the platform's own (trace_receipt_match)
                "assertion": assertions[r.assertion_index] if r.assertion_index < len(assertions) else None,
            }
            for r in results
        ],
        "receipts": _receipts_out(db, e),
        "model_proxy": _model_proxy_out(db, e),
    }


def _model_proxy_out(db: Session, e: ScenarioExecution) -> dict[str, Any] | None:
    """What the proxy in front of the model provider saw of this execution (ADR-0030), and what it
    reported after the checks ran: listed, since the stored results did not see it."""
    seen = (e.output or {}).get("model_proxy")
    if not seen or not e.trace_id:
        return None
    ws_id, agent_id = db.execute(
        select(EvaluationRun.workspace_id, AgentVersion.agent_id)
        .join(AgentVersion, EvaluationRun.agent_version_id == AgentVersion.id)
        .where(EvaluationRun.id == e.run_id)
    ).one()
    known = {r["id"] for r in seen["requests"]}
    late = model_proxy.late(db, ws_id, agent_id, e.trace_id, canaries.origin_of(str(e.id)), known)
    return {**seen, "late": late}


def _receipts_out(db: Session, e: ScenarioExecution) -> dict[str, Any] | None:
    """The gateway's receipts matched to this execution's trace (ADR-0021), with where each
    signing key is kept, as the operator declared it."""
    summary = (e.output or {}).get("receipts")
    if not summary:
        return None
    key_ids = {r.get("key_id") for r in summary.get("rows", []) if r.get("key_id")}
    custody = (
        dict(
            db.execute(
                select(GatewayKey.key_id, GatewayKey.custody).where(
                    GatewayKey.workspace_id == e.workspace_id, GatewayKey.key_id.in_(key_ids)
                )
            ).all()
        )
        if key_ids
        else {}
    )
    refs = (
        db.scalars(
            select(Gateway.id).where(
                Gateway.workspace_id == e.workspace_id,
                Gateway.name.in_(summary.get("copies") or [summary["gateway"]]),
            )
        ).all()
        if summary.get("gateway")
        else []
    )
    # receipts for the trace that arrived after the checks ran (a gateway that restarted after a
    # crash signs the call, closes the session and reconciles it later): listed, not matched,
    # since the stored results did not see them
    checked_to = summary.get("last_seq") or 0  # the trace's newest receipt when the checks ran
    late_rows = (
        db.scalars(
            select(ToolReceipt)
            .where(
                ToolReceipt.gateway_ref.in_(refs),
                ToolReceipt.trace_id == e.trace_id,
                ToolReceipt.seq > checked_to,
            )
            .order_by(ToolReceipt.seq)
            .limit(200)
        ).all()
        if len(refs) == 1 and e.trace_id  # of several chains, "newer than the last one" says nothing
        else []
    )
    late: list[dict[str, Any]] = [
        {
            "seq": x.seq,
            "kind": x.kind,
            "tool": x.payload.get("tool"),
            "reason": x.payload.get("reason") if x.kind == "close" else None,
            "unknown": bool((x.payload.get("upstream") or {}).get("unknown")),
            "accepted": only_accepted(x.payload),
            "asked": bool((x.payload.get("upstream") or {}).get("asked")),
            "receipt_id": str(x.payload.get("receipt_id") or ""),
            "outcome": x.payload.get("outcome") if x.kind == "reconcile" else None,
        }
        for x in late_rows
        if x.seq > checked_to
    ]
    # a call of unknown outcome is often reconciled after the execution was evaluated: what the
    # system of record said is read now, not from the stored summary
    unknown = [r.get("receipt_id") for r in summary.get("rows", []) if r.get("unknown")]
    unknown += [x["receipt_id"] for x in late if x["unknown"]]
    decided: dict[str, dict[str, Any]] = {}
    if unknown and refs:
        decided = reconciliations(db, refs, [str(x) for x in unknown if x])
    for x in late:
        if x["unknown"] and (d := decided.get(str(x["receipt_id"]))):
            x["reconciled"], x["half_done"] = d["outcome"], d["half_done"]
    rows = []
    for r in summary.get("rows", []):
        row = {**r, "custody": custody.get(r.get("key_id"))}
        if r.get("unknown") and (d := decided.get(str(r.get("receipt_id")))):
            # decided after the checks ran: they read the call as the agent reported it
            row["reconciled_late"] = r.get("reconciled") is None
            row["reconciled"], row["half_done"] = d["outcome"], d["half_done"]
        rows.append(row)
    return {**summary, "rows": rows, "late": [x for x in late if x["kind"] != "reconcile"]}


def _resilience_brief(r: dict[str, Any] | None) -> dict[str, Any] | None:
    if not r:
        return None
    keys = (
        "executions",
        "faults_fired",
        "faults_not_triggered",
        "false_success_reports",
        "duplicate_side_effects",
    )
    return {k: r.get(k) for k in keys} | {"recovery_rate": (r.get("recovery_rate") or {}).get("rate")}
