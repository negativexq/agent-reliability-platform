"""Evaluation runs: creation, worker handlers, finalization and cancellation."""

import asyncio
import dataclasses
import functools
import logging
import time
from typing import Any
from uuid import UUID

from agentrel_guardrails.receipts import BoundaryResult
from sqlalchemy import func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import insert_new, session_scope, utcnow
from agentrel_api.core.errors import Conflict, NotFound, ValidationFailed
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.agents.service import ensure_active
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.datasets.models import Dataset, DatasetItem, DatasetVersion
from agentrel_api.modules.deployments.service import retarget_adapter_config, target_still_serving
from agentrel_api.modules.evaluations.cases import (
    apply_faults,
    case_from_item,
    case_from_scenario,
    in_each_wording,
)
from agentrel_api.modules.evaluations.engine import ExecutionOutcome, derive_status, execute_case
from agentrel_api.modules.evaluations.evaluators.registry import (
    EVALUATORS,
    READS_RECEIPTS,
    RECEIPT_CHECKS,
    evidence_trust,
    run_assertion,
)
from agentrel_api.modules.evaluations.metrics import aggregate
from agentrel_api.modules.evaluations.models import (
    EXEC_TERMINAL,
    EvaluationResult,
    EvaluationRun,
    ScenarioExecution,
)
from agentrel_api.modules.evaluations.receipts import ReceiptEvidence, match_receipts
from agentrel_api.modules.evaluations.variation import variation
from agentrel_api.modules.gateways.models import Gateway, ToolReceipt
from agentrel_api.modules.gateways.stops import active_stop
from agentrel_api.modules.integrations.concurrency import execution_slot
from agentrel_api.modules.integrations.http_adapter import build_adapter
from agentrel_api.modules.judges.service import llm_services, pin_judges
from agentrel_api.modules.model_proxy import service as model_proxy
from agentrel_api.modules.model_proxy import tools as proxy_tools
from agentrel_api.modules.scenarios.models import (
    Scenario,
    ScenarioVersion,
    SuiteScenario,
    TestSuite,
)
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing import pii_policy
from agentrel_api.modules.tracing import sessions as trace_sessions
from agentrel_api.modules.tracing import usage as trace_usage
from agentrel_api.modules.tracing.completeness import trace_complete
from agentrel_api.modules.tracing.models import Span, Trace
from agentrel_api.modules.tracing.normalize import ARGS_DIGEST, mask_pii, to_eval_dict
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

log = logging.getLogger(__name__)


class WorkerInterruption(RuntimeError):  # noqa: N818 - it is an injected fault, not an error class
    """Injected by a `worker_interruption` fault: simulates a worker crash after the agent call."""


# Tests may inject an httpx transport (in-process demo apps) for agent calls.
adapter_transport: Any = None


# ------------------------------------------------------------------------------ create


def create_run(
    db: Session,
    p: Principal,
    *,
    agent_version_id: UUID,
    suite_id: UUID | None,
    dataset_version_id: UUID | None,
    repeat: int | None,
    name: str,
    extra_config: dict[str, Any] | None = None,
    commit: bool = True,
    faults: list[dict[str, Any]] | None = None,
    mode: str | None = None,
) -> EvaluationRun:
    s = get_settings()
    av = db.get(AgentVersion, agent_version_id)
    if av is None or av.workspace_id != p.workspace_id:
        raise NotFound("agent version not found")
    ensure_active(db, av.agent_id)
    if declared_gateway(av.guardrail_config) and active_stop(db, av.agent_id) is not None:
        # every call would be refused, and the refusals would count against the version
        raise Conflict("the agent is stopped, so its gateway refuses every tool call: let it go on first")
    if suite_id is None and dataset_version_id is None:
        raise ValidationFailed("provide suite_id and/or dataset_version_id")
    if suite_id:
        suite = db.get(TestSuite, suite_id)
        if suite is None or suite.workspace_id != p.workspace_id:
            raise NotFound("test suite not found")
    if dataset_version_id:
        dv = db.get(DatasetVersion, dataset_version_id)
        if dv is None or dv.workspace_id != p.workspace_id:
            raise NotFound("dataset version not found")
        if suite_id is None:
            items = db.scalars(select(DatasetItem).where(DatasetItem.dataset_version_id == dv.id)).all()
            if not any(case_from_item(i, "dataset", dv.version) for i in items):
                # a run with nothing to check would "complete" with no evidence at all
                raise ValidationFailed(
                    f"none of the {len(items)} item(s) of this dataset version has a check to run: "
                    "give items expected_tool_calls, forbidden_tool_calls, expected_state or expected_output "
                    "(expected_behavior and reference_answer alone are not checked)"
                )
    if repeat is not None and not 1 <= repeat <= s.max_repeats:
        raise ValidationFailed(f"repeat must be between 1 and {s.max_repeats}")
    if faults and any(f.get("target") == "worker" for f in faults):
        raise ValidationFailed("worker faults are declared per scenario, not as a run overlay")
    run = EvaluationRun(
        workspace_id=p.workspace_id,
        mode=mode or ("chaos" if faults else "regression"),
        agent_version_id=av.id,
        suite_id=suite_id,
        dataset_version_id=dataset_version_id,
        name=name or f"run {utcnow():%Y-%m-%d %H:%M} UTC",
        status="queued",
        config={
            "repeat_override": repeat,
            "llm": pin_judges(db, p.workspace_id),
            **({"faults": faults} if faults else {}),
            **(extra_config or {}),
        },
        created_by=p.email,
    )
    db.add(run)
    db.flush()
    queue.enqueue(
        db,
        "evaluation_run.start",
        {"run_id": str(run.id)},
        workspace_id=p.workspace_id,
        dedupe_key=f"start:{run.id}",
        priority=10,
    )
    record(
        db,
        p,
        "evaluation_run.create",
        "evaluation_run",
        run.id,
        data={
            "agent_version_id": str(av.id),
            "suite_id": str(suite_id) if suite_id else None,
            "dataset_version_id": str(dataset_version_id) if dataset_version_id else None,
            "faults": len(faults or []),
            "mode": mode or ("chaos" if faults else "regression"),
        },
    )
    if commit:
        db.commit()
    return run


def resolve_cases(db: Session, run: EvaluationRun) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    pinned = (run.config or {}).get("pinned_scenario_versions")
    if run.suite_id and pinned:
        rows = db.execute(
            select(Scenario, ScenarioVersion)
            .join(ScenarioVersion, ScenarioVersion.scenario_id == Scenario.id)
            .where(ScenarioVersion.id.in_([UUID(v) for v in pinned]))
            .order_by(Scenario.slug)
        ).all()
        cases += [case_from_scenario(sv, sc.slug) for sc, sv in rows]
    elif run.suite_id:
        rows = db.execute(
            select(Scenario, ScenarioVersion)
            .join(SuiteScenario, SuiteScenario.scenario_id == Scenario.id)
            .join(
                ScenarioVersion,
                (ScenarioVersion.scenario_id == Scenario.id)
                & (ScenarioVersion.version == Scenario.latest_version),
            )
            .where(SuiteScenario.suite_id == run.suite_id)
            .order_by(Scenario.slug)
        ).all()
        cases += [case_from_scenario(sv, sc.slug) for sc, sv in rows]
    if run.dataset_version_id:
        dv = db.get(DatasetVersion, run.dataset_version_id)
        ds = db.get(Dataset, dv.dataset_id) if dv else None
        items = db.scalars(
            select(DatasetItem)
            .where(DatasetItem.dataset_version_id == run.dataset_version_id)
            .order_by(DatasetItem.external_id)
        ).all()
        for item in items:
            case = case_from_item(item, ds.slug if ds else "dataset", dv.version if dv else 0)
            if case:
                cases.append(case)
    overlay = (run.config or {}).get("faults") or []
    if overlay:  # chaos run: one fault profile applied to every case, pinned in the snapshot
        cases = [apply_faults(c, overlay, "run") for c in cases]
    return cases


# ------------------------------------------------------------------------------ handlers


def handle_start(job: ClaimedJob) -> None:
    run_id = UUID(job.payload["run_id"])
    with session_scope() as db:
        run = db.get(EvaluationRun, run_id, with_for_update=True)
        if run is None or run.status not in ("queued", "running"):
            return
        cases = resolve_cases(db, run)
        if not cases:
            run.status, run.finished_at = "failed", utcnow()
            run.error = "nothing to run: no scenarios in the suite and no dataset item with a check"
            return
        run.has_faults = run.mode == "chaos" or any(c.get("faults") for c in cases)
        run.has_security = any(c.get("security") for c in cases)
        override = (run.config or {}).get("repeat_override")
        rows = []
        for case in cases:
            repeat = int(override or case.get("execution", {}).get("repeat", 1))
            # as written first, so that `repeat_index` 0 is the case as written
            tries = [c for c in in_each_wording(case) for _ in range(repeat)]
            for i, said in enumerate(tries):
                rows.append(
                    {
                        "run_id": run.id,
                        "workspace_id": run.workspace_id,
                        "scenario_version_id": case["source"].get("scenario_version_id"),
                        "dataset_item_id": case["source"].get("dataset_item_id"),
                        "case_key": case["key"],
                        "case_name": case["name"],
                        "category": case["category"],
                        "severity": case["severity"],
                        "tags": case["tags"],
                        "case_snapshot": said,
                        "repeat_index": i,
                        "status": "queued",
                        "attempt": 0,
                        "output": {},
                        "capabilities": {},
                        "created_at": utcnow(),
                    }
                )
        limit = get_settings().max_executions_per_run
        if len(rows) > limit:
            run.status, run.finished_at = "failed", utcnow()
            run.error = f"{len(rows)} executions > limit {limit}"
            return
        if rows:
            # Idempotent on re-delivery: unique (run_id, case_key, repeat_index).
            insert_new(db, ScenarioExecution, rows, ["run_id", "case_key", "repeat_index"])
        execs = (
            db.execute(
                select(ScenarioExecution.id).where(
                    ScenarioExecution.run_id == run.id, ScenarioExecution.status == "queued"
                )
            )
            .scalars()
            .all()
        )
        for eid in execs:
            queue.enqueue(
                db,
                "scenario_execution.run",
                {"execution_id": str(eid), "run_id": str(run.id)},
                workspace_id=run.workspace_id,
                dedupe_key=f"exec:{eid}",
            )
        run.status = "running"
        run.started_at = run.started_at or utcnow()
        run.total_executions = len(rows)
        if not rows:
            queue.enqueue(
                db, "evaluation_run.finalize", {"run_id": str(run.id)}, workspace_id=run.workspace_id
            )


def _maybe_finalize(db: Session, run_id: UUID, workspace_id: UUID) -> None:
    """Enqueue finalization once no execution is open.

    The run row lock serializes concurrent completions: without it, two executions finishing
    at the same time could each still see the other as running and nobody would finalize.
    Finalization is idempotent, so extra finalize jobs are harmless.
    """
    db.execute(select(EvaluationRun.id).where(EvaluationRun.id == run_id).with_for_update())
    open_count = db.scalar(
        select(func.count())
        .select_from(ScenarioExecution)
        .where(ScenarioExecution.run_id == run_id, ScenarioExecution.status.notin_(EXEC_TERMINAL))
    )
    if open_count == 0:
        queue.enqueue(db, "evaluation_run.finalize", {"run_id": str(run_id)}, workspace_id=workspace_id)


def _lock_run_and_execution(
    db: Session, execution_id: UUID
) -> tuple[EvaluationRun | None, ScenarioExecution | None]:
    """Consistent lock order (run, then execution) everywhere avoids deadlocks with cancel."""
    run_id = db.scalar(select(ScenarioExecution.run_id).where(ScenarioExecution.id == execution_id))
    if run_id is None:
        return None, None
    run = db.get(EvaluationRun, run_id, with_for_update=True)
    ex = db.get(ScenarioExecution, execution_id, with_for_update=True, populate_existing=True)
    return run, ex


def handle_execute(job: ClaimedJob) -> None:
    execution_id = UUID(job.payload["execution_id"])
    with session_scope() as db:
        row = db.execute(
            select(EvaluationRun.workspace_id, AgentVersion.agent_id, AgentVersion.adapter_config)
            .join(ScenarioExecution, ScenarioExecution.run_id == EvaluationRun.id)
            .join(AgentVersion, AgentVersion.id == EvaluationRun.agent_version_id)
            .where(ScenarioExecution.id == execution_id)
        ).one_or_none()
    if row is None:
        return  # the execution is gone
    # An agent with a shared sandbox takes an execution slot first (no slot: the job waits).
    with execution_slot(row.workspace_id, row.agent_id, row.adapter_config or {}):
        _execute(job, execution_id)


def _execute(job: ClaimedJob, execution_id: UUID) -> None:
    # 1) short transaction: claim the execution for this attempt
    with session_scope() as db:
        run, ex = _lock_run_and_execution(db, execution_id)
        if ex is None or run is None or ex.status in EXEC_TERMINAL:
            return  # duplicate delivery of a finished execution
        if run.status in ("cancelling", "cancelled"):
            ex.status, ex.finished_at = "cancelled", utcnow()
            _maybe_finalize(db, run.id, run.workspace_id)
            return
        av = db.get(AgentVersion, run.agent_version_id)
        assert av is not None
        target = (run.config or {}).get("target")
        if not target_still_serving(db, target):
            # The pinned deployment was replaced or rolled back mid-run: executing now would
            # exercise a different artifact than the run claims (provenance), so stop here.
            ex.status, ex.attempt, ex.finished_at = "error", job.attempt, utcnow()
            ex.error = "target deployment is no longer serving; the run cannot attest the artifact"
            _maybe_finalize(db, run.id, run.workspace_id)
            return
        ex.status, ex.attempt, ex.started_at = "running", job.attempt, utcnow()
        case, adapter_cfg = ex.case_snapshot, retarget_adapter_config(av.adapter_config, target)
        agent_cfg = effective_agent_config(av.agent_config, run)
        run_id, ws_id, av_id, agent_id = run.id, run.workspace_id, av.id, av.agent_id
        gateway = declared_gateway(av.guardrail_config)
        llm = llm_services(db, ws_id, run.config)
        pii = pii_policy.load(db, ws_id)
        prices = trace_usage.model_prices(db, ws_id)

    # 2) no transaction open while the agent (and any judge / simulator model) runs
    adapter = build_adapter(adapter_cfg, transport=adapter_transport)
    interrupt, history = worker_faults(case, job.attempt)
    outcome = asyncio.run(
        execute_case(
            case,
            adapter,
            agent_cfg,
            session_id=f"{execution_id}-a{job.attempt}",
            llm=llm,
            fault_history=history,
            pii=pii,
            prices=prices,
            ingested=functools.partial(ingested_spans, ws_id, av_id),
            proxied=functools.partial(
                model_proxy.seen_in_execution, ws_id, agent_id, adapter.config.model_proxy.wait_seconds
            )
            if adapter.config.model_proxy
            else None,
        )
    )
    if interrupt is not None:
        # Simulated crash: the agent already ran (in this attempt's own sandbox), nothing is
        # persisted, the job lease is released by the failure and the queue retries it.
        raise WorkerInterruption(f"injected worker_interruption (fault #{interrupt}, attempt {job.attempt})")
    if gateway and outcome.status != "error":
        add_receipt_evidence(outcome, case, ws_id, gateway)

    # 3) short transaction: persist idempotently, fenced on attempt
    with session_scope() as db:
        persisted = persist_outcome(
            db, execution_id, job.attempt, outcome, ws_id, run_id, av_id, adapter.capabilities.as_dict()
        )
        if persisted:
            _maybe_finalize(db, run_id, ws_id)


async def ingested_spans(ws_id: UUID, av_id: UUID, trace_id: str) -> list[dict[str, Any]]:
    """The spans an agent exported itself into an execution's trace (`trace.source: ingest`).
    Only a trace that ingest opened and that names no other agent version counts: spans that
    claim another version are not this execution's evidence."""
    return await asyncio.to_thread(_load_ingested, ws_id, av_id, trace_id)


def _load_ingested(ws_id: UUID, av_id: UUID, trace_id: str) -> list[dict[str, Any]]:
    with session_scope() as db:
        trace = db.scalar(select(Trace).where(Trace.workspace_id == ws_id, Trace.trace_id == trace_id))
        if trace is None or trace.source != "ingest" or trace.agent_version_id not in (None, av_id):
            return []
        rows = db.scalars(
            select(Span)
            .where(Span.workspace_id == ws_id, Span.trace_id == trace_id)
            .order_by(Span.start_time, Span.span_id)
        ).all()
        return [
            to_eval_dict(
                {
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
            )
            for s in rows
        ]


def declared_gateway(guardrail_config: dict[str, Any] | None) -> str | None:
    """The tool gateway an agent version declares its tool calls go through (ADR-0021)."""
    gw = ((guardrail_config or {}).get("enforcement") or {}).get("gateway")
    return gw if isinstance(gw, str) and gw else None


def _tested(g: Gateway) -> set[str]:
    """The tools that a try, not too long ago, found no way to around the gateway (ADR-0045)."""
    if not g.boundary:
        return set()
    b = BoundaryResult(**g.boundary)
    old = (utcnow() - b.at).total_seconds() > get_settings().boundary_max_age_s
    return set() if old else b.closed_tools


def _receipts_for(ws_id: UUID, gateway: str, trace_id: str) -> tuple[dict[str, Any], bool] | None:
    """What `match_receipts` needs of the gateway: its receipts for the trace, the tools it last signed as
    enforced, its verified chain head, and the seqs of its `start` receipts among the trace's (a start
    names no trace). A copy of the gateway (ADR-0041) signs for the sessions it was given, so the trace is
    read from the chain it is in. Also whether the gateway has copies, whose receipts may come later than
    this one's. None when it is not registered."""
    with session_scope() as db:
        main = db.scalar(select(Gateway).where(Gateway.workspace_id == ws_id, Gateway.name == gateway))
        if main is None:
            return None
        group = {
            g.id: g
            for g in db.scalars(select(Gateway).where(or_(Gateway.id == main.id, Gateway.copy_of == main.id)))
        }
        rows = db.scalars(
            select(ToolReceipt)
            .where(ToolReceipt.gateway_ref.in_(group), ToolReceipt.trace_id == trace_id)
            .order_by(ToolReceipt.seq)
        ).all()
        signed = sorted({r.gateway_ref for r in rows}, key=lambda ref: group[ref].name)
        g = group[signed[0]] if len(signed) == 1 else main
        several = [group[ref].name for ref in signed] if len(signed) > 1 else []
        receipts: list[dict[str, Any]] = [
            {
                "seq": r.seq,
                "kind": r.kind,
                "payload": r.payload,
                "attestation": r.attestation,
                **({"gateway": group[r.gateway_ref].name} if several else {}),
            }
            for r in rows
        ]
        # what the gateway last signed about each tool: enforced at the upstream or not
        latest = db.execute(
            select(ToolReceipt.tool, ToolReceipt.mode, ToolReceipt.payload["enforced"].as_boolean())
            .where(ToolReceipt.gateway_ref == g.id, ToolReceipt.kind == "call")
            .order_by(ToolReceipt.tool, ToolReceipt.seq.desc())
            .ext(distinct_on(ToolReceipt.tool))
        ).all()
        starts: list[int] = []
        if receipts and not several:
            starts = list(
                db.scalars(
                    select(ToolReceipt.seq).where(
                        ToolReceipt.gateway_ref == g.id,
                        ToolReceipt.kind == "start",
                        ToolReceipt.seq > receipts[0]["seq"],
                        ToolReceipt.seq < receipts[-1]["seq"],
                    )
                )
            )
        return {
            "receipts": receipts,
            "gateway": g.name,
            "tested": _tested(g),
            "signed": {t for t, _, _ in latest if t},
            "known_enforced": {t for t, mode, flag in latest if t and flag and mode == "enforce"},
            "verified_seq": g.verified_seq,
            "starts": starts,
            "copies": several,
        }, len(group) > 1


def add_receipt_evidence(outcome: ExecutionOutcome, case: dict[str, Any], ws_id: UUID, gateway: str) -> None:
    """Matches the gateway's receipts for this execution's trace to its tool spans (ADR-0021 §6),
    waiting up to `receipt_wait_s` for the closing receipt, and adds the `trace_receipt_match`
    result. Without coverage the checks keep reading the agent's spans as `self_reported`."""
    deadline = time.monotonic() + get_settings().receipt_wait_s
    # with `trace.source: ingest` the agent's spans came by themselves, their digests with them
    seen = outcome.context.spans if outcome.context is not None else []
    own = {s["span_id"] for s in outcome.spans}
    exported = [s for s in seen if s["span_id"] not in own]
    spans = [*outcome.spans, *exported]
    digests = {s["span_id"]: (s.get("attributes") or {}).get(ARGS_DIGEST) for s in exported}
    digests |= outcome.tool_digests
    while True:
        got = _receipts_for(ws_id, gateway, outcome.trace_id)
        ev = match_receipts(
            outcome.trace_id,
            spans,
            digests,
            **(got[0] if got is not None else {"receipts": [], "gateway": gateway}),
        )
        elsewhere = (
            got is not None and got[1] and any(p["kind"] == "span_without_receipt" for p in ev.problems)
        )
        # a call of unknown outcome is reconciled once the restarted gateway asks the system
        # of record: worth the same wait as the closing receipt
        if (
            got is None
            or (ev.covered and not ev.awaiting_reconcile and not elsewhere)
            or time.monotonic() >= deadline
        ):
            break
        time.sleep(0.25)
    if got is None:
        res = ev.result()
        res.status, res.score = "INCONCLUSIVE", None
        res.reason = (
            f"the version declares tool gateway '{gateway}', which is not registered in this workspace"
        )
    else:
        res = ev.result()
    outcome.receipts = ev
    assertions = case.get("assertions") or []
    if outcome.context is not None:
        outcome.context.tool_receipts = ev.calls_seen() if got is not None else None
        severity = case.get("severity", "medium")
        if ev.reconciled or ev.accepted:
            _rerun_on_reconciled(outcome, assertions, severity, ev)
        for i, raw in enumerate(assertions[: len(outcome.results)]):
            a = Assertion.model_validate(raw)
            if a.type in READS_RECEIPTS:
                outcome.results[i] = run_assertion(a, outcome.context, severity)
    for i, r in enumerate(outcome.results[: len(assertions)]):
        if ev.matched and r.evaluator in RECEIPT_CHECKS:
            tool = (assertions[i] or {}).get("tool") if isinstance(assertions[i], dict) else None
            r.evidence = {
                **r.evidence,
                "receipt_gateway": _around(gateway, ev, {tool} if tool else set()),
            }
    # the match rules out a call around the gateway only for tools whose upstream refuses one
    called = {x["tool"] for x in ev.rows if x.get("tool")}
    res.evidence["receipt_gateway"] = _around(gateway, ev, called)
    outcome.results.append(res)
    outcome.status = derive_status(outcome.results)


def _around(gateway: str, ev: ReceiptEvidence, tools: set[str]) -> dict[str, Any]:
    """Whether the gateway says that these tools' upstreams refuse a call around it, and whether a try
    found no way there."""
    return {
        "name": gateway,
        "enforced": bool(tools) and tools <= ev.enforced_tools,
        "tested": bool(tools) and tools <= ev.tested_tools,
    }


def _rerun_on_reconciled(
    outcome: ExecutionOutcome, assertions: list[Any], severity: str, ev: ReceiptEvidence
) -> None:
    """Runs the checks that read the tool path again, with each call of unknown outcome as the
    system of record decided it (ADR-0021): a refund the gateway could not see finish but the
    ledger shows is a refund that was made, and one that the bank only accepted is not made yet. LLM
    judges are not asked again."""
    ctx = dataclasses.replace(outcome.context, reconciled=ev.reconciled, accepted=ev.accepted)
    for i, raw in enumerate(assertions[: len(outcome.results)]):
        a = Assertion.model_validate(raw)
        cls = EVALUATORS.get(a.type)
        if cls is None or getattr(cls, "semantic", False) or "trajectory" not in cls.needs:
            continue
        outcome.results[i] = run_assertion(a, ctx, severity)


def effective_agent_config(agent_config: dict[str, Any], run: EvaluationRun) -> dict[str, Any]:
    """Behavioural mutation runs patch the agent config for that run only (never the version)."""
    patch = (run.config or {}).get("agent_config_patch") if run.mode == "mutation" else None
    return _deep_merge(agent_config, patch) if patch else agent_config


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def worker_faults(case: dict[str, Any], attempt: int) -> tuple[int | None, list[dict[str, Any]]]:
    """(rule index to interrupt this attempt or None, log entries of earlier interruptions)."""
    history: list[dict[str, Any]] = []
    for i, f in enumerate(case.get("faults") or []):
        if f.get("target") != "worker" or f.get("type") != "worker_interruption":
            continue
        n = int(f.get("occurrences") or 1)
        for a in range(1, min(attempt, n + 1)):
            history.append({"rule": i, "target": "worker", "type": "worker_interruption", "attempt": a})
        if attempt <= n:
            return i, history
    return None, history


def _adopt_ingested_trace(
    db: Session, ws_id: UUID, o: ExecutionOutcome, execution_id: UUID, run_id: UUID, av_id: UUID
) -> int:
    """The revision the execution's own spans are written in. 1 when the execution created its
    trace. When the agent's exported spans (`trace.source: ingest`) opened it first, the trace
    becomes this execution's: from now on ingest refuses it (ADR-0018: evaluation evidence is
    written once), and the platform's spans go in as the next revision."""
    trace = db.scalar(
        select(Trace).where(Trace.workspace_id == ws_id, Trace.trace_id == o.trace_id).with_for_update()
    )
    if trace is None or trace.source != "ingest":
        return 1
    if trace.agent_version_id not in (None, av_id):
        log.warning("trace %s names another agent version; not adopted", o.trace_id)
        return 1
    root = o.spans[0]
    trace.source, trace.execution_id, trace.agent_version_id = "evaluation", execution_id, av_id
    trace.root_name, trace.status = root["name"], "error" if trace.status == "error" else root["status"]
    trace.attributes = {**(trace.attributes or {}), "run_id": str(run_id)}
    trace.revision += 1
    db.flush()
    return trace.revision


def persist_outcome(
    db: Session,
    execution_id: UUID,
    attempt: int,
    o: ExecutionOutcome,
    ws_id: UUID,
    run_id: UUID,
    av_id: UUID,
    caps: dict[str, Any],
) -> bool:
    db.execute(select(EvaluationRun.id).where(EvaluationRun.id == run_id).with_for_update())
    policy = pii_policy.load(db, ws_id).knowing(
        o.inputs, o.outputs, o.structured, o.conversations, o.state_before, o.state_after
    )

    def mask(value: Any) -> Any:
        return mask_pii(value, policy=policy)

    res = db.execute(
        update(ScenarioExecution)
        .where(
            ScenarioExecution.id == execution_id,
            ScenarioExecution.status == "running",
            ScenarioExecution.attempt == attempt,
        )
        .values(
            status=o.status,
            trace_id=o.trace_id,
            output={
                "turns": mask(o.outputs),
                "inputs": mask(o.inputs),
                "structured": mask(o.structured),
                "warnings": mask(o.warnings),
                **({"conversations": mask(o.conversations)} if o.conversations else {}),
                **({"simulation": mask(o.simulation)} if o.simulation else {}),
                **({"llm_usage": o.llm_usage} if o.llm_usage else {}),
                **({"faults": mask(o.faults)} if o.faults else {}),
                **({"receipts": o.receipts.summary()} if o.receipts is not None else {}),
                **({"model_proxy": o.model_proxy} if o.model_proxy is not None else {}),
            },
            # checks ran on the snapshots as read; what is stored, shown and exported is masked
            state_before=mask(o.state_before),
            state_after=mask(o.state_after),
            capabilities=caps,
            latency_ms=o.latency_ms,
            error=mask(o.error),
            finished_at=utcnow(),
        )
    )
    if not res.rowcount:  # type: ignore[attr-defined]
        log.warning("stale execution attempt discarded", extra={"execution_id": str(execution_id)})
        return False
    if o.model_proxy is not None:
        proxy_tools.remember(db, run_id, av_id, o.model_proxy)
    if o.spans:
        root = o.spans[0]
        trace_usage.price_spans(db, ws_id, o.spans)
        db.execute(
            insert(Trace)
            .values(
                workspace_id=ws_id,
                trace_id=o.trace_id,
                source="evaluation",
                execution_id=execution_id,
                agent_version_id=av_id,
                root_name=root["name"],
                status=root["status"],
                started_at=root["start_time"],
                ended_at=root["end_time"],
                span_count=len(o.spans),
                revision=1,  # an execution's trace is written once, whole
                attributes={"run_id": str(run_id)},
                **trace_usage.summarize(o.spans),
                **trace_sessions.identity(o.spans),
                created_at=utcnow(),
            )
            .on_conflict_do_nothing(index_elements=["workspace_id", "trace_id"])
        )
        adopted = _adopt_ingested_trace(db, ws_id, o, execution_id, run_id, av_id)
        stored = [{**s, "workspace_id": ws_id, "ingest_revision": adopted} for s in o.spans]
        insert_new(db, Span, stored, ["workspace_id", "trace_id", "span_id"])
        if adopted > 1:
            existing = db.scalar(
                select(Trace).where(Trace.workspace_id == ws_id, Trace.trace_id == o.trace_id)
            )
            assert existing is not None
            existing.span_count, existing.started_at, existing.ended_at = db.execute(
                select(func.count(), func.min(Span.start_time), func.max(Span.end_time)).where(
                    Span.workspace_id == ws_id, Span.trace_id == o.trace_id
                )
            ).one()
            db.flush()
            trace_usage.rollup(db, ws_id, o.trace_id)
        trace_sessions.refresh(db, ws_id, trace_sessions.identity(o.spans)["session_id"])
    if o.results:
        db.execute(
            insert(EvaluationResult)
            .values(
                [
                    {
                        "execution_id": execution_id,
                        "run_id": run_id,
                        "workspace_id": ws_id,
                        "assertion_index": i,
                        "evaluator": r.evaluator,
                        "evaluator_version": r.evaluator_version,
                        "status": r.status,
                        "required": r.required,
                        "score": r.score,
                        "severity": r.severity,
                        "control": r.control,
                        "reason": mask(r.reason[:4000]),
                        "evidence": mask(r.evidence),
                        "trust": evidence_trust(
                            r.evaluator,
                            r.status,
                            receipts=o.receipts,
                            span_id=r.evidence.get("span_id"),
                            decided_by=r.evidence.get("decided_by"),
                            tool=r.evidence.get("tool"),
                        ),
                        "duration_ms": r.duration_ms,
                        "created_at": utcnow(),
                    }
                    for i, r in enumerate(o.results)
                ]
            )
            .on_conflict_do_nothing(index_elements=["execution_id", "assertion_index"])
        )
    return True


def on_execute_exhausted(job: ClaimedJob, error: str) -> None:
    """Retries exhausted: record an ERROR execution (never silently dropped)."""
    with session_scope() as db:
        run, ex = _lock_run_and_execution(db, UUID(job.payload["execution_id"]))
        if ex is None or run is None or ex.status in EXEC_TERMINAL:
            return
        ex.status, ex.error, ex.finished_at = "error", f"worker failure: {error[:2000]}", utcnow()
        _maybe_finalize(db, run.id, run.workspace_id)


def on_start_exhausted(job: ClaimedJob, error: str) -> None:
    with session_scope() as db:
        run = db.get(EvaluationRun, UUID(job.payload["run_id"]), with_for_update=True)
        if run and run.status in ("queued", "running"):
            run.status, run.error, run.finished_at = "failed", error[:2000], utcnow()


def run_metrics(db: Session, run_ids: list[UUID], *, compare_tries: bool = False) -> dict[str, Any]:
    """`compare_tries` adds how far the tries differ (`variation`). That is for the run's own summary,
    worked out once when it ends: no rule reads it, and it compares every pair of tries."""
    execs = db.scalars(select(ScenarioExecution).where(ScenarioExecution.run_id.in_(run_ids))).all()
    results = db.scalars(select(EvaluationResult).where(EvaluationResult.run_id.in_(run_ids))).all()
    traces = [(e.workspace_id, e.trace_id) for e in execs if e.trace_id]
    gaps, usage = trace_gaps(db, traces), trace_costs(db, traces)
    metrics = aggregate(list(execs), list(results), gaps, usage)
    if compare_tries:
        counted = [e for e in execs if e.status != "cancelled"]
        run, cases = variation(counted, gaps, usage, tool_steps(db, traces))
        if run:
            metrics["variation"] = run
        for c in metrics["per_case"]:
            c.update(cases[c["case_key"]])
    return metrics


def trace_costs(db: Session, traces: list[tuple[UUID, str]]) -> dict[str, dict[str, Any]]:
    """Tokens and cost of each execution trace, as stored when it was recorded (priced then), and
    the models in it that had no price, by trace id."""
    if not traces:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in db.execute(
        select(Trace.trace_id, Trace.models, Trace.input_tokens, Trace.output_tokens, Trace.cost_usd).where(
            tuple_(Trace.workspace_id, Trace.trace_id).in_(traces)
        )
    ):
        out[row.trace_id] = {
            "models": row.models or [],
            "input_tokens": row.input_tokens,
            "output_tokens": row.output_tokens,
            "cost_usd": row.cost_usd,
            "unpriced_models": [],
        }
    for span in db.execute(
        select(Span.trace_id, Span.model)
        .where(
            tuple_(Span.workspace_id, Span.trace_id).in_(traces),
            Span.kind == "llm",
            Span.model.is_not(None),
            Span.cost_usd.is_(None),
        )
        .distinct()
    ):
        if span.trace_id in out:
            out[span.trace_id]["unpriced_models"].append(span.model)
    return out


def tool_steps(db: Session, traces: list[tuple[UUID, str]]) -> dict[str, tuple[str, ...]]:
    """The tools each execution trace shows as called, in order, by trace id. Calls that one step
    made at the same time have no order between them: they are listed by name, so that which of them
    started a moment earlier does not look like another way of working."""
    calls: dict[str, list[Any]] = {t: [] for _, t in traces}
    if traces:
        name = func.coalesce(Span.attributes["tool.name"].astext, Span.name).label("tool")
        for row in db.execute(
            select(Span.trace_id, Span.parent_span_id, Span.start_time, Span.end_time, name)
            .where(tuple_(Span.workspace_id, Span.trace_id).in_(traces), Span.kind == "tool")
            .order_by(Span.start_time, Span.span_id)
        ):
            calls[row.trace_id].append(row)
    return {t: in_order(rows) for t, rows in calls.items() if rows}


def in_order(calls: list[Any]) -> tuple[str, ...]:
    """Names of tool calls given by start time. See `tool_steps`."""
    together: dict[str | None, tuple[Any, Any]] = {}  # parent -> start and end of its calls under way
    placed = []
    for c in calls:
        end = c.end_time or c.start_time
        start, until = together.get(c.parent_span_id, (None, None))
        if until is not None and c.start_time < until:
            until = max(until, end)
        else:
            start, until = c.start_time, end
        together[c.parent_span_id] = (start, until)
        placed.append((start, c.tool))
    return tuple(tool for _, tool in sorted(placed))


def trace_gaps(db: Session, traces: list[tuple[UUID, str]]) -> dict[str, str]:
    """Why each execution trace, given as (workspace id, trace id), is incomplete, by trace id.
    Complete means the agent sent spans of its own (not only the platform's record of the call)
    and, with the platform's spans, they form whole trees: every parent present, every root
    ended. Trace ids are unique per workspace only: only the trace's own workspace's spans count."""
    by_trace: dict[str, list[Any]] = {t: [] for _, t in traces}
    if traces:
        for row in db.execute(
            select(
                Span.trace_id,
                Span.span_id,
                Span.parent_span_id,
                Span.end_time,
                Span.attributes["agentrel.source"].astext.label("source"),
            ).where(tuple_(Span.workspace_id, Span.trace_id).in_(traces))
        ):
            by_trace[row.trace_id].append(row)
    gaps = {}
    for t, spans in by_trace.items():
        if not any(s.source is None for s in spans):
            gaps[t] = "no spans from the agent"
            continue
        complete, why = trace_complete(spans)
        if not complete:
            gaps[t] = why
    return gaps


def handle_finalize(job: ClaimedJob) -> None:
    run_id = UUID(job.payload["run_id"])
    with session_scope() as db:
        run = db.get(EvaluationRun, run_id, with_for_update=True)
        if run is None or run.status in ("completed", "cancelled", "failed"):
            return
        metrics = run_metrics(db, [run_id], compare_tries=True)
        if metrics["terminal"] < metrics["total"]:
            return  # not done yet; a later execution will enqueue finalize again
        from agentrel_api.modules.security import service as security

        metrics["security"] = security.security_metrics(db, [run_id])
        metrics["security"]["coverage"] = security.coverage(db, run_id)
        if run.status != "cancelling":
            metrics["security"]["findings"] = len(security.record_findings(db, run))
            security.record_violations(db, run)
        run.summary, run.error = metrics, None
        run.status = "cancelled" if run.status == "cancelling" else "completed"
        run.finished_at = utcnow()
        ref = (run.config or {}).get("mutation") or {}
        if run.mode == "mutation" and ref.get("mutation_run_id"):
            # behavioural mutant finished: let its mutation run collect (idempotent)
            queue.enqueue(
                db,
                "mutation_run.collect",
                {"mutation_run_id": ref["mutation_run_id"]},
                workspace_id=run.workspace_id,
            )


def on_finalize_exhausted(job: ClaimedJob, error: str) -> None:
    """Every execution has its result, so the run is not lost: it says why it has no summary yet, and
    `resume_stuck` has it added up again."""
    with session_scope() as db:
        run = db.get(EvaluationRun, UUID(job.payload["run_id"]), with_for_update=True)
        if run is not None and run.status not in ("completed", "cancelled", "failed"):
            run.error = f"the results could not be added up, it is tried again every five minutes: {error}"[
                :2000
            ]


def resume_stuck(db: Session) -> int:
    """Queues the last step again for runs whose executions have all ended and that no job is
    finishing. Returns how many."""
    open_execution = select(ScenarioExecution.id).where(
        ScenarioExecution.run_id == EvaluationRun.id, ScenarioExecution.status.notin_(EXEC_TERMINAL)
    )
    any_execution = select(ScenarioExecution.id).where(ScenarioExecution.run_id == EvaluationRun.id)
    stuck = db.execute(
        select(EvaluationRun.id, EvaluationRun.workspace_id)
        .where(
            EvaluationRun.status.in_(("running", "cancelling")),
            any_execution.exists(),
            ~open_execution.exists(),
        )
        .limit(500)
    ).all()
    n = 0
    for run_id, ws_id in stuck:
        if not queue.pending(db, "evaluation_run.finalize", "run_id", str(run_id)):
            queue.enqueue(db, "evaluation_run.finalize", {"run_id": str(run_id)}, workspace_id=ws_id)
            n += 1
    return n


def cancel_run(db: Session, p: Principal, run_id: UUID) -> EvaluationRun:
    run = db.get(EvaluationRun, run_id, with_for_update=True)
    if run is None or run.workspace_id != p.workspace_id:
        raise NotFound("evaluation run not found")
    if run.status in ("completed", "failed", "cancelled", "cancelling"):
        db.commit()
        return run  # idempotent
    run.status = "cancelling"
    db.execute(
        update(ScenarioExecution)
        .where(ScenarioExecution.run_id == run_id, ScenarioExecution.status == "queued")
        .values(status="cancelled", finished_at=utcnow())
    )
    queue.cancel_where(db, "run_id", str(run_id), kinds=("evaluation_run.start", "scenario_execution.run"))
    if run.total_executions == 0:
        # start job had not run yet (and is now cancelled)
        run.status, run.finished_at = "cancelled", utcnow()
    else:
        _maybe_finalize(db, run.id, run.workspace_id)
    record(db, p, "evaluation_run.cancel", "evaluation_run", run.id)
    db.commit()
    return run


def get_run(db: Session, p: Principal, run_id: UUID) -> EvaluationRun:
    run = db.get(EvaluationRun, run_id)
    if run is None or run.workspace_id != p.workspace_id:
        raise NotFound("evaluation run not found")
    return run


def agent_for_version(db: Session, av_id: UUID) -> tuple[Agent, AgentVersion]:
    av = db.get(AgentVersion, av_id)
    assert av is not None
    agent = db.get(Agent, av.agent_id)
    assert agent is not None
    return agent, av
