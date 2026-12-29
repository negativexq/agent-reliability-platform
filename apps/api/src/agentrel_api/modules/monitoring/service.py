"""Online evaluation: sample production traces, check them, open findings (Phase 6).

Flow: the trace ingest calls `schedule` for every trace that names an agent version; each
enabled monitor of that agent samples the trace by a hash of its id and queues a check after a
short settle delay (later span batches belong to the same trace). The worker runs the
monitor's checks on the stored spans (`handle_trace`), stores the result as immutable evidence
and runs both detectors.

A trace is checked once it is complete: every span's parent arrived and the root span ended.
An incomplete trace is waited for up to `online_eval_max_wait_s`, then checked anyway. A
tool-path check keeps only an outcome no missing span could change (a forbidden call that was
seen); the rest are INCONCLUSIVE, since a partial trace shows neither that something did not
happen nor that it did not happen in time. Spans that arrive after a check add a new revision
of it; the older revision stays as evidence and only the newest counts (`current_only`). The detectors:

- a required check with severity `critical` that fails opens (or updates) a critical finding:
  one occurrence is enough (§4.3);
- failure rates are compared per agent version (`detect_regression`), in a job of its own at most
  once per `online_eval_compare_s`: the newest
  `window_size` decided results of a version against the version it replaces (`version`) and
  against its own `baseline_size` before them (`drift`). A rate at least `min_increase`
  higher, with non-overlapping 95% Wilson intervals, opens a regression finding.
  Inconclusive results are left out of both rates;
- in the same job, a monitor that says how many traces may fail is held to it (`budget.check`).

Findings stay until a person resolves them, typically by saving a regression test made from
one of the failed traces (`regression_draft`), so the failure is checked before every release.
"""

import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
from typing import Annotated, Any
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import ColumnElement, Select, and_, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from agentrel_api.core.auth import Principal
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.core.errors import Conflict, NotFound, ValidationFailed, said
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.alerts import service as alerts
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.evaluations.engine import derive_status
from agentrel_api.modules.evaluations.evaluators.base import EvaluationResult
from agentrel_api.modules.evaluations.evaluators.registry import (
    EVALUATORS,
    ONLINE_EVALUATORS,
    RECEIPT_MATCH,
    evidence_trust,
    run_assertion,
)
from agentrel_api.modules.evaluations.receipts import ReceiptEvidence, match_receipts
from agentrel_api.modules.evaluations.regression import _Dumper
from agentrel_api.modules.evaluations.stats import wilson_interval
from agentrel_api.modules.monitoring import evidence, incidents
from agentrel_api.modules.monitoring.models import Finding, Monitor, OnlineEvaluation
from agentrel_api.modules.scenarios.schema import Assertion, Severity, parse_scenario_yaml
from agentrel_api.modules.tracing.completeness import trace_complete
from agentrel_api.modules.tracing.models import Span, Trace
from agentrel_api.modules.tracing.normalize import ARGS_DIGEST, to_eval_dict
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

log = logging.getLogger("agentrel.monitoring")

JOB_KIND = "online_evaluation.trace"
COMPARE_KIND = "online_evaluation.compare"
# Checks on the agent's reply: without a reported reply they cannot say anything.
_OUTPUT_CHECKS = {"output_contains", "output_not_contains", "output_regex", "exact_match", "json_schema"}
_SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
_TRACE_SAMPLES = 20


# ----------------------------------------------------------------------------- definitions


# Probe routes a load balancer or orchestrator calls every few seconds: checking them only
# dilutes a monitor's failure rate. New monitors skip them unless told otherwise.
DEFAULT_IGNORE_ROOTS = [
    "* /health",
    "* /health/*",
    "* /healthz",
    "* /ready",
    "* /readyz",
    "* /livez",
    "* /ping",
    "* /metrics",
]
IgnoreRoots = Annotated[list[Annotated[str, Field(min_length=1, max_length=200)]], Field(max_length=50)]


def ignored(m: Monitor, root_name: str | None) -> bool:
    return bool(root_name) and any(fnmatchcase(root_name or "", pat) for pat in (m.ignore_roots or []))


def should_check(m: Monitor, trace: Trace) -> bool:
    """Production traffic only. An evaluation run's trace also receives the agent's own spans
    through ingest, and a chaos or attack run fails on purpose: counted here it would raise the
    production failure rate and open findings. Probe routes say nothing about the agent."""
    return trace.source == "ingest" and not ignored(m, trace.root_name)


class MonitorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9\-_.]{0,63}$")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    agent: str = Field(min_length=1, description="agent slug or id")
    enabled: bool = True
    sample_rate: float = Field(default=1.0, gt=0, le=1)
    ignore_roots: IgnoreRoots = Field(default_factory=lambda: list(DEFAULT_IGNORE_ROOTS))
    assertions: list[dict[str, Any]] = Field(min_length=1, max_length=50)
    severity: Severity = "high"
    window_size: int = Field(default=50, ge=10, le=1000)
    baseline_size: int = Field(default=200, ge=10, le=10000)
    min_increase: float = Field(default=0.1, gt=0, le=1)
    max_failure_rate: float | None = Field(
        default=None, ge=0.001, le=0.5, description="the share of checked traces that may fail (error budget)"
    )

    @field_validator("assertions")
    @classmethod
    def _online_checks(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return validate_assertions(v)


class MonitorPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    enabled: bool | None = None
    sample_rate: float | None = Field(default=None, gt=0, le=1)
    ignore_roots: IgnoreRoots | None = None
    assertions: list[dict[str, Any]] | None = Field(default=None, min_length=1, max_length=50)
    severity: Severity | None = None
    window_size: int | None = Field(default=None, ge=10, le=1000)
    baseline_size: int | None = Field(default=None, ge=10, le=10000)
    min_increase: float | None = Field(default=None, gt=0, le=1)
    max_failure_rate: float | None = Field(default=None, ge=0.001, le=0.5)  # null: no budget

    @field_validator("assertions")
    @classmethod
    def _online_checks(cls, v: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
        return None if v is None else validate_assertions(v)


def validate_assertions(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each check must be one a trace can answer, with valid parameters."""
    out = []
    for i, item in enumerate(raw):
        try:
            a = Assertion.model_validate(item)
        except ValidationError as exc:
            raise ValueError(f"check {i + 1}: {said(exc.errors()[0])}") from exc
        if a.type not in ONLINE_EVALUATORS:
            why = (
                "unknown check"
                if a.type not in EVALUATORS
                else "needs evidence a production trace does not have"
            )
            raise ValueError(
                f"check {i + 1} ({a.type}): {why}; use one of {', '.join(sorted(ONLINE_EVALUATORS))}"
            )
        try:
            EVALUATORS[a.type].Params.model_validate(a.params())
        except ValidationError as exc:
            err = exc.errors()[0]
            where = ".".join(str(x) for x in err["loc"])
            raise ValueError(f"check {i + 1} ({a.type}): {where + ': ' if where else ''}{said(err)}") from exc
        if known := sorted(EVALUATORS[a.type].scenario_only & a.params().keys()):
            raise ValueError(
                f"check {i + 1} ({a.type}): {', '.join(known)}: only in a scenario, where you know what "
                "is asked for"
            )
        out.append(a.model_dump(exclude_none=True, exclude_defaults=False))
    return out


def _agent(db: Session, p: Principal, ref: str) -> Agent:
    q = select(Agent).where(Agent.workspace_id == p.workspace_id)
    try:
        q = q.where(Agent.id == UUID(ref))
    except ValueError:
        q = q.where(Agent.slug == ref)
    agent = db.scalar(q)
    if agent is None:
        raise NotFound(f"agent '{ref}' not found")
    return agent


def _check_sizes(window: int, baseline: int) -> None:
    if baseline < window:
        raise ValidationFailed("baseline_size must be at least window_size")


def create_monitor(db: Session, p: Principal, body: MonitorIn) -> Monitor:
    agent = _agent(db, p, body.agent)
    _check_sizes(body.window_size, body.baseline_size)
    if db.scalar(select(Monitor.id).where(Monitor.workspace_id == p.workspace_id, Monitor.slug == body.slug)):
        raise Conflict(f"a monitor '{body.slug}' already exists")
    m = Monitor(
        workspace_id=p.workspace_id,
        agent_id=agent.id,
        created_by=p.email,
        updated_at=utcnow(),
        **body.model_dump(exclude={"agent"}),
    )
    db.add(m)
    db.flush()
    record(
        db,
        p,
        "monitor.created",
        "monitor",
        m.id,
        resource_version="1",
        data={"slug": m.slug, "agent": agent.slug},
    )
    return m


def get_monitor(db: Session, p: Principal, ref: str) -> Monitor:
    q = select(Monitor).where(Monitor.workspace_id == p.workspace_id)
    try:
        q = q.where(Monitor.id == UUID(ref))
    except ValueError:
        q = q.where(Monitor.slug == ref)
    m = db.scalar(q)
    if m is None:
        raise NotFound(f"monitor '{ref}' not found")
    return m


def update_monitor(db: Session, p: Principal, m: Monitor, body: MonitorPatch) -> Monitor:
    changes = body.model_dump(exclude_unset=True)
    _check_sizes(changes.get("window_size", m.window_size), changes.get("baseline_size", m.baseline_size))
    # A new version whenever what a result means changes: old results keep their version, and
    # regression detection only compares results of the current one.
    rescoped = any(k in changes and changes[k] != getattr(m, k) for k in ("assertions", "severity"))
    for k, v in changes.items():
        setattr(m, k, v)
    if rescoped:
        m.version += 1
    m.updated_at = utcnow()
    record(
        db,
        p,
        "monitor.updated",
        "monitor",
        m.id,
        resource_version=str(m.version),
        data={"changed": sorted(changes)},
    )
    return m


# ----------------------------------------------------------------------------- sampling


def sampled(monitor_id: UUID, trace_id: str, rate: float) -> bool:
    """Deterministic: the same trace is always in or out of a monitor's sample."""
    if rate >= 1:
        return True
    h = int.from_bytes(hashlib.sha256(f"{monitor_id}:{trace_id}".encode()).digest()[:8], "big")
    return h / 2**64 < rate


def schedule(
    db: Session,
    workspace_id: UUID,
    traces: list[tuple[str, UUID | None]],
    receipts: dict[str, int] | None = None,
    chain: int = 0,
    source: str = "",
) -> int:
    """Queues a check of each trace for every enabled monitor of its agent that samples it.
    Runs inside the ingest transaction; a trace re-sent later is not queued twice. With
    `receipts` (trace id: newest receipt seq) the check is for receipts that just arrived, or
    that the verified chain head (`chain`) of gateway `source` just reached."""
    versions = {v for _, v in traces if v}
    if not versions:
        return 0
    agent_of = dict(
        db.execute(
            select(AgentVersion.id, AgentVersion.agent_id).where(
                AgentVersion.id.in_(versions), AgentVersion.workspace_id == workspace_id
            )
        ).all()
    )
    monitors = db.scalars(
        select(Monitor).where(
            Monitor.workspace_id == workspace_id,
            Monitor.enabled.is_(True),
            Monitor.agent_id.in_(set(agent_of.values())),
        )
    ).all()
    settle = get_settings().online_eval_settle_s
    span_counts = dict(
        db.execute(
            select(Trace.trace_id, Trace.span_count).where(
                Trace.workspace_id == workspace_id, Trace.trace_id.in_([t for t, _ in traces])
            )
        ).all()
    )
    queued = 0
    for trace_id, version in traces:
        for m in monitors:
            if version and agent_of.get(version) == m.agent_id and sampled(m.id, trace_id, m.sample_rate):
                # one job per state of the trace: a batch with new spans queues a fresh check
                # (a new revision if the trace was already checked); a re-sent batch does not
                state = (
                    f"r{receipts[trace_id]}v{chain}{source}"
                    if receipts
                    else f"n{span_counts.get(trace_id, 0)}"
                )
                queue.enqueue(
                    db,
                    JOB_KIND,
                    {"monitor_id": str(m.id), "trace_id": trace_id},
                    workspace_id=workspace_id,
                    dedupe_key=f"online:{m.id}:{trace_id}:{state}",
                    delay_s=settle,
                    priority=150,  # behind evaluation runs, which a person is waiting for
                )
                queued += 1
    return queued


def recheck_after_receipts(
    db: Session, workspace_id: UUID, traces: dict[str, int], chain: int = 0, source: str = ""
) -> int:
    """A gateway ships its receipts in batches, so a trace is often checked before they arrive
    and its receipt match is undecided. Queues another check of each stored trace the receipts
    name (trace id: newest seq, so a batch counts once); `_check_once` stores a revision only
    if the receipts now decide the match, or decide it differently. Runs inside the receipt
    ingest transaction."""
    if not traces:
        return 0
    rows = db.execute(
        select(Trace.trace_id, Trace.agent_version_id).where(
            Trace.workspace_id == workspace_id, Trace.trace_id.in_(list(traces))
        )
    ).all()
    named = [(t, v) for t, v in rows]
    return schedule(db, workspace_id, named, receipts=traces, chain=chain, source=source) if rows else 0


def _receipts_changed(latest: OnlineEvaluation, receipts: ReceiptEvidence | None) -> bool:
    """The receipts say something else about the match than at the last check: they decide it
    now (it was undecided), decide it differently (its verdict or the receipts it counted
    changed), or no longer support a decision (a closing receipt names a call whose receipt is
    still on its way, or new receipts wait behind a gap in the chain). An undecided match that
    stays undecided stores nothing new, so a session's batches do not each add a revision. A
    call of unknown outcome the system of record decided since is news too, decided or not."""
    if receipts is None:
        return False
    before = next((c for c in latest.checks or [] if c.get("evaluator") == RECEIPT_MATCH), None)
    if before is None:
        return False
    now = _receipt_result(receipts)
    for part in ("reconciled", "accepted"):
        if (before.get("evidence") or {}).get(part) != (now.evidence or {}).get(part):
            return True  # a call was decided, or turned out to be only accepted: the tool checks read it
    decided = ("PASS", "FAIL")
    if before.get("status") not in decided:
        return now.status in decided
    if now.status != before["status"]:
        return True
    was, ev = before.get("evidence") or {}, now.evidence or {}
    keys = ("call_receipts", "closed_calls", "chain_verified_seq", "problems")
    return any(was.get(k) != ev.get(k) for k in keys)


def current_only() -> ColumnElement[bool]:
    """Filter: only the newest revision of each monitor's check of a trace. What replaces a row is
    never a first revision; said here, PostgreSQL looks through the few rechecks and not through all."""
    later = aliased(OnlineEvaluation)
    return ~exists().where(
        later.revision > 1,
        later.monitor_id == OnlineEvaluation.monitor_id,
        later.trace_id == OnlineEvaluation.trace_id,
        later.revision > OnlineEvaluation.revision,
    )


# ----------------------------------------------------------------------------- checking


def _check_out(
    raw: dict[str, Any] | None, r: EvaluationResult, receipts: ReceiptEvidence | None = None
) -> dict[str, Any]:
    ev = r.evidence or {}
    small = ev if len(repr(ev)) < 4000 else {}
    return {
        "evaluator": r.evaluator,
        "evaluator_version": r.evaluator_version,
        "control": r.control,
        "severity": r.severity,
        "required": r.required,
        "status": r.status,
        "trust": evidence_trust(
            r.evaluator,
            r.status,
            source="trace",
            receipts=receipts,
            span_id=ev.get("span_id"),
            tool=ev.get("tool"),
        ),
        "reason": (r.reason or "")[:500],
        "evidence": small,
        "assertion": raw,  # None for the receipt match: the platform adds it, no monitor asks
    }


def receipt_evidence(db: Session, trace: Trace, spans: list[Span]) -> ReceiptEvidence | None:
    """The trace matched to its tool gateway's receipts, when its agent version declares one
    (ADR-0021 §6). Digests come from ingest, taken before masking. None without a gateway."""
    from agentrel_api.modules.evaluations.service import _receipts_for, declared_gateway

    version = db.get(AgentVersion, trace.agent_version_id) if trace.agent_version_id else None
    gateway = declared_gateway(version.guardrail_config) if version else None
    if gateway is None:
        return None
    got = _receipts_for(trace.workspace_id, gateway, trace.trace_id)
    as_dicts = [to_eval_dict(evidence.span_dict(s)) for s in spans]
    digests = {d["span_id"]: (d.get("attributes") or {}).get(ARGS_DIGEST) for d in as_dicts}
    ev = match_receipts(
        trace.trace_id,
        as_dicts,
        digests,
        **(got[0] if got is not None else {"receipts": [], "gateway": gateway}),
    )
    ev.registered = got is not None
    return ev


def _receipt_result(ev: ReceiptEvidence) -> EvaluationResult:
    r = ev.result()
    if not ev.registered:
        r.status, r.score = "INCONCLUSIVE", None
        r.reason = (
            f"the version declares tool gateway '{ev.gateway}', which is not registered in this workspace"
        )
    # only a decided match counts toward the trace's status: receipts of a session close late,
    # and a trace left inconclusive would drop out of the failure rates
    r.required = r.status in ("PASS", "FAIL")
    return r


def check_trace(
    m: Monitor,
    trace: Trace,
    spans: list[Span],
    incomplete: str = "",
    receipts: ReceiptEvidence | None = None,
) -> tuple[str, list[dict[str, Any]], list[EvaluationResult]]:
    """Runs the monitor's checks. On an incomplete trace (`incomplete` says why) a tool-path
    check keeps only an outcome no missing span could change: a forbidden call that was seen
    happened, but a required one not seen yet may still arrive (`Evaluator.on_partial`).
    With `receipts` the match to the gateway's receipts is one more check, and the tool checks
    are `authenticated` when it holds."""
    ctx = evidence.context(trace, spans)
    if receipts is not None:  # calls of unknown outcome, as the system of record decided them
        ctx.reconciled, ctx.accepted = receipts.reconciled, receipts.accepted
        ctx.tool_receipts = receipts.calls_seen() if receipts.registered else None
    results: list[EvaluationResult] = []
    checks: list[dict[str, Any]] = []
    for raw in m.assertions:
        a = Assertion.model_validate(raw)
        if a.type in _OUTPUT_CHECKS and not ctx.outputs:
            r = EvaluationResult(
                a.type,
                EVALUATORS[a.type].version,
                "INCONCLUSIVE",
                "the trace reports no agent reply (output.message, output.value or gen_ai.output.messages)",
            )
            r.severity, r.control, r.required = a.severity or m.severity, a.control, a.required
        else:
            r = run_assertion(a, ctx, m.severity, incomplete)
        results.append(r)
        checks.append(_check_out(raw, r, receipts))
    if receipts is not None:
        r = _receipt_result(receipts)
        results.append(r)
        checks.append(_check_out(None, r, receipts))
    return derive_status(results), checks, results


def _check_key(c: dict[str, Any]) -> str:
    """A check across revisions: what it asserts, or the platform's check by its evaluator."""
    return assertion_key(c["assertion"]) if c.get("assertion") else f"platform:{c.get('evaluator')}"


def assertion_key(raw: dict[str, Any]) -> str:
    """A check's identity across monitor edits: a digest of what it asserts, not its position."""
    return hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()[:32]


def handle_trace(job: ClaimedJob) -> None:
    monitor_id, trace_id = UUID(job.payload["monitor_id"]), job.payload["trace_id"]
    with session_scope() as db:
        m = db.get(Monitor, monitor_id)
        if m is None or not m.enabled:
            return
        trace = db.scalar(
            select(Trace).where(Trace.workspace_id == m.workspace_id, Trace.trace_id == trace_id)
        )
        if trace is None or not should_check(m, trace) or not _is_of(db, m, trace):
            return
        # Two workers can check one trace at once, each on the spans it read. The one that loses
        # the race for a revision reads again and goes on if it saw more spans than the winner
        # stored: else the newest spans would go unchecked until another batch arrived.
        for _ in range(_REVISION_ATTEMPTS):
            if _check_once(db, m, trace, trace_id):
                return
        raise RuntimeError(f"could not store a revision of the check of trace {trace_id}")


def _is_of(db: Session, m: Monitor, trace: Trace) -> bool:
    """False for a trace that was another agent's by the time of the check: this one had only been called
    in it, and wrote its part first (ADR-0050)."""
    version = db.get(AgentVersion, trace.agent_version_id) if trace.agent_version_id else None
    return version is None or version.agent_id == m.agent_id


def on_trace_exhausted(job: ClaimedJob, error: str) -> None:
    """A trace nobody could check says so; it would otherwise look like one that was not sampled."""
    trace_id = job.payload["trace_id"]
    with session_scope() as db:
        m = db.get(Monitor, UUID(job.payload["monitor_id"]))
        if m is None:
            return
        trace = db.scalar(
            select(Trace).where(Trace.workspace_id == m.workspace_id, Trace.trace_id == trace_id)
        )
        if trace is None:
            return
        last = db.scalar(
            select(func.max(OnlineEvaluation.revision)).where(
                OnlineEvaluation.monitor_id == m.id, OnlineEvaluation.trace_id == trace_id
            )
        )
        failed = EvaluationResult("check", "1", "ERROR", f"the check could not be run: {error}")
        db.execute(
            insert(OnlineEvaluation)
            .values(
                workspace_id=m.workspace_id,
                monitor_id=m.id,
                monitor_version=m.version,
                trace_id=trace_id,
                agent_version_id=trace.agent_version_id,
                trace_started_at=trace.started_at,
                status="error",
                checks=[_check_out(None, failed)],
                revision=(last or 0) + 1,
                span_count=0,  # the next batch of the trace is checked as if this had not happened
                trace_complete=False,
                created_at=utcnow(),
            )
            .on_conflict_do_nothing(index_elements=["monitor_id", "trace_id", "revision"])
        )


_REVISION_ATTEMPTS = 5


def _check_once(db: Session, m: Monitor, trace: Trace, trace_id: str) -> bool:
    """One attempt; False when another worker stored the same revision first."""
    spans = list(
        db.scalars(
            select(Span)
            .where(Span.workspace_id == m.workspace_id, Span.trace_id == trace_id)
            .order_by(Span.start_time)
        )
    )
    latest = db.scalar(
        select(OnlineEvaluation)
        .where(OnlineEvaluation.monitor_id == m.id, OnlineEvaluation.trace_id == trace_id)
        .order_by(OnlineEvaluation.revision.desc())
        .limit(1)
    )
    receipts = receipt_evidence(db, trace, spans)
    if latest is not None and latest.span_count >= len(spans) and not _receipts_changed(latest, receipts):
        return True  # nothing new since the last check (or a duplicate delivery)
    complete, why = trace_complete(spans)
    if not complete:
        waited = (utcnow() - trace.created_at).total_seconds()
        wait = get_settings().online_eval_max_wait_s
        if waited < wait:
            # look again later; a batch with the missing spans queues its own check anyway
            queue.enqueue(
                db,
                JOB_KIND,
                {"monitor_id": str(m.id), "trace_id": trace_id},
                workspace_id=m.workspace_id,
                dedupe_key=f"online:{m.id}:{trace_id}:n{len(spans)}:w{int(waited)}",
                delay_s=max(get_settings().online_eval_settle_s, min(30.0, wait - waited)),
                priority=150,
            )
            return True
    status, checks, results = check_trace(m, trace, spans, "" if complete else why, receipts)
    inserted = db.execute(
        insert(OnlineEvaluation)
        .values(
            workspace_id=m.workspace_id,
            monitor_id=m.id,
            monitor_version=m.version,
            trace_id=trace_id,
            agent_version_id=trace.agent_version_id,
            trace_started_at=trace.started_at,
            status=status,
            checks=checks,
            revision=(latest.revision + 1) if latest else 1,
            span_count=len(spans),
            trace_complete=complete,
            created_at=utcnow(),
        )
        .on_conflict_do_nothing(index_elements=["monitor_id", "trace_id", "revision"])
        .returning(OnlineEvaluation.id)
    ).scalar()
    if inserted is None:
        return False  # another worker stored this revision first: read again
    # a critical failure counts once per trace: not again when any earlier revision failed the
    # same check, also with an inconclusive one in between. Checks are matched by what they
    # assert, since a monitor edit can reorder them.
    earlier = (
        db.scalars(
            select(OnlineEvaluation.checks).where(
                OnlineEvaluation.monitor_id == m.id,
                OnlineEvaluation.trace_id == trace_id,
                OnlineEvaluation.id != inserted,
            )
        ).all()
        if latest
        else []
    )
    already = {
        _check_key(c)
        for checks_ in earlier
        for c in checks_ or []
        if c.get("status") == "FAIL" and c.get("severity") == "critical" and c.get("required")
    }
    for r, c in zip(results, checks, strict=True):
        if r.required and r.status == "FAIL" and r.severity == "critical" and _check_key(c) not in already:
            _critical(db, m, trace, r, (c.get("assertion") or {}).get("description"))
    if status in ("passed", "failed") and trace.agent_version_id:
        _queue_comparison(db, m, trace.agent_version_id)
    return True


def _queue_comparison(db: Session, m: Monitor, version_id: UUID) -> None:
    """One comparison of the version's failure rates per `online_eval_compare_s`, at the end of the
    period the check falls in, however many checks there are. A job of its own, so a comparison
    that fails takes no check with it. Last in the check's transaction: another check of the same
    period waits for this row, and must not wait for long."""
    every = get_settings().online_eval_compare_s
    key, delay = None, 0.0
    if every:
        now = utcnow().timestamp()
        period = int(now // every)
        key = f"compare:{m.id}:{version_id}:{every:g}:{period}"
        # a second later than the period: a check that began in it has been committed by then
        delay = (period + 1) * every - now + 1
    queue.enqueue(
        db,
        COMPARE_KIND,
        {"monitor_id": str(m.id), "agent_version_id": str(version_id)},
        workspace_id=m.workspace_id,
        dedupe_key=key,
        delay_s=delay,
        priority=150,
    )


def handle_compare(job: ClaimedJob) -> None:
    from agentrel_api.modules.monitoring import budget  # it opens findings with this module

    with session_scope() as db:
        m = db.get(Monitor, UUID(job.payload["monitor_id"]))
        if m is not None:
            detect_regression(db, m, UUID(job.payload["agent_version_id"]))
            budget.check(db, m)


# ----------------------------------------------------------------------------- findings


def _source_filter(source: Monitor | Any) -> ColumnElement[bool]:
    if isinstance(source, Agent):
        return and_(Finding.agent_id == source.id, Finding.monitor_id.is_(None), Finding.gateway_id.is_(None))
    return Finding.monitor_id == source.id if isinstance(source, Monitor) else Finding.gateway_id == source.id


def live_finding(db: Session, source: Monitor | Any, kind: str, key: str) -> Finding | None:
    """The finding not yet resolved for (source, kind, key), locked."""
    return db.scalar(
        select(Finding)
        .where(_source_filter(source), Finding.kind == kind, Finding.key == key, Finding.status != "resolved")
        .with_for_update()
    )


def open_finding(
    db: Session,
    source: Monitor | Any,
    kind: str,
    key: str,
    title: str,
    severity: str,
    ev: dict[str, Any],
    traces: list[str],
    occurrences: int | None = None,
) -> Finding:
    """Updates the live finding for (source, kind, key) or opens one. `source` is a monitor, a
    tool gateway (`gateways.models.Gateway`) or the agent itself; `occurrences`, when given,
    replaces the count."""
    # the workspace's incident lock before any finding row: opening one may lock the agent's
    # live incident, and a person resolving that incident locks it, then its findings
    incidents.lock_workspace(db, source.workspace_id)
    of = "monitor" if isinstance(source, Monitor) else "agent" if isinstance(source, Agent) else "gateway"
    source_name = source.name if of == "gateway" else source.slug
    now = utcnow()
    for _ in range(2):
        f = live_finding(db, source, kind, key)
        if f is not None:
            f.last_seen_at, f.updated_at, f.evidence = now, now, ev
            f.title = title[:300]  # a rate in the title follows the evidence
            f.trace_ids = list(dict.fromkeys([*traces, *(f.trace_ids or [])]))[:_TRACE_SAMPLES]
            f.occurrences = (
                occurrences
                if occurrences is not None
                else f.occurrences + 1
                if kind == "critical_violation"
                else ev.get("current", {}).get("failed", f.occurrences)
            )
            return f
        try:
            with db.begin_nested():
                f = Finding(
                    workspace_id=source.workspace_id,
                    monitor_id=source.id if of == "monitor" else None,
                    gateway_id=source.id if of == "gateway" else None,
                    agent_id=source.id if of == "agent" else source.agent_id,
                    kind=kind,
                    key=key,
                    title=title[:300],
                    severity=severity,
                    status="open",
                    first_seen_at=now,
                    last_seen_at=now,
                    occurrences=occurrences
                    if occurrences is not None
                    else 1
                    if kind == "critical_violation"
                    else ev.get("current", {}).get("failed", 1),
                    trace_ids=traces[:_TRACE_SAMPLES],
                    evidence=ev,
                    updated_at=now,
                )
                db.add(f)
                db.flush()
        except IntegrityError:
            continue  # another worker opened it meanwhile: update that one
        record(
            db,
            None,
            "finding.opened",
            "finding",
            f.id,
            workspace_id=source.workspace_id,
            data={
                of: source_name,
                "kind": kind,
                "key": key,
                "severity": severity,
            },
        )
        log.warning(
            "finding opened",
            extra={"source": source_name, "kind": kind, "key": key},
        )
        alerts.emit_finding(db, f, "finding.opened")  # outbox: sent only if this commits
        incidents.finding_opened(db, f)  # joins the agent's live incident or opens one (ADR-0020)
        return f
    raise RuntimeError("could not open or update the finding")


def _version_labels(db: Session, ids: set[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    return dict(
        db.execute(select(AgentVersion.id, AgentVersion.version).where(AgentVersion.id.in_(ids))).all()
    )


def _critical(
    db: Session, m: Monitor, trace: Trace, r: EvaluationResult, description: str | None = None
) -> None:
    key = r.control or r.evaluator
    version = _version_labels(db, {trace.agent_version_id} if trace.agent_version_id else set())
    open_finding(
        db,
        m,
        "critical_violation",
        key,
        f"Critical check failed in production: {key.replace('_', ' ').capitalize()}",
        "critical",
        {
            "check": {
                "evaluator": r.evaluator,
                "control": r.control,
                "description": description or None,
                "reason": (r.reason or "")[:500],
            },
            "trace_id": trace.trace_id,
            "agent_version": version.get(trace.agent_version_id) if trace.agent_version_id else None,
            "monitor_version": m.version,
        },
        [trace.trace_id],
    )


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


def _window(rows: Sequence[Any], labels: dict[UUID, str]) -> dict[str, Any]:
    n, failed = len(rows), sum(r.status == "failed" for r in rows)
    lo_hi = wilson_interval(failed, n)
    versions = Counter(labels.get(r.agent_version_id, "unknown") for r in rows)
    return {
        "n": n,
        "failed": failed,
        "rate": failed / n if n else None,
        "ci95": list(lo_hi) if lo_hi else None,
        "from": _iso(min((r.trace_started_at for r in rows if r.trace_started_at), default=None)),
        "to": _iso(max((r.trace_started_at for r in rows if r.trace_started_at), default=None)),
        "agent_versions": dict(versions.most_common()),
    }


_LOOKBACK = 5000  # newest decided results scanned to find the version a new one replaces


def _decided_filter(m: Monitor) -> ColumnElement[bool]:
    return and_(
        OnlineEvaluation.monitor_id == m.id,
        OnlineEvaluation.monitor_version == m.version,
        OnlineEvaluation.status.in_(("passed", "failed")),
        current_only(),
    )


def decided_query(m: Monitor, version_id: UUID, limit: int) -> Select[Any]:
    """The newest decided results of one agent version, newest first. There can be a million,
    so this must not read them all: `ix_online_evaluations_decided` has exactly this order."""
    return (
        select(
            OnlineEvaluation.trace_id,
            OnlineEvaluation.status,
            OnlineEvaluation.agent_version_id,
            OnlineEvaluation.trace_started_at,
            OnlineEvaluation.checks,
        )
        .where(_decided_filter(m), OnlineEvaluation.agent_version_id == version_id)
        .order_by(OnlineEvaluation.trace_started_at.desc().nulls_last(), OnlineEvaluation.created_at.desc())
        .limit(limit)
    )


def _decided(db: Session, m: Monitor, version_id: UUID, limit: int) -> Sequence[Any]:
    return db.execute(decided_query(m, version_id, limit)).all()


def _reference_version(db: Session, m: Monitor, version_id: UUID) -> UUID | None:
    """The version a newer one is compared with: among the versions seen before it, the one
    that served last (during a canary, the one it runs next to)."""
    recent = (
        select(OnlineEvaluation.agent_version_id, OnlineEvaluation.trace_started_at)
        .where(_decided_filter(m), OnlineEvaluation.trace_started_at.is_not(None))
        .order_by(OnlineEvaluation.trace_started_at.desc())
        .limit(max(_LOOKBACK, 2 * (m.window_size + m.baseline_size)))
        .subquery()
    )
    seen = db.execute(
        select(
            recent.c.agent_version_id,
            func.min(recent.c.trace_started_at).label("first"),
            func.max(recent.c.trace_started_at).label("last"),
            func.count().label("n"),
        )
        .where(recent.c.agent_version_id.is_not(None))
        .group_by(recent.c.agent_version_id)
    ).all()
    mine = next((r for r in seen if r.agent_version_id == version_id), None)
    if mine is None:
        return None
    older = [r for r in seen if r.agent_version_id != version_id and r.first < mine.first]
    if not older:
        return None
    return max(older, key=lambda r: (r.last, r.n)).agent_version_id


def _worse(cur: dict[str, Any], base: dict[str, Any], min_increase: float) -> bool:
    if cur["ci95"] is None or base["ci95"] is None:
        return False
    return bool(cur["rate"] - base["rate"] >= min_increase and cur["ci95"][0] > base["ci95"][1])


def detect_regression(db: Session, m: Monitor, version_id: UUID | None) -> list[dict[str, Any]]:
    """Compares failure rates version by version, so a rollout that mixes two versions in
    every window cannot hide a worse one. For an agent version with new results:

    - `version`: its newest `window_size` decided results against the newest `baseline_size`
      of the version it replaces (`_reference_version`), while both still serve;
    - `drift`: the same newest results against the `baseline_size` before them of the same
      version (it got worse with nothing deployed: a dependency, a model behind an alias).

    Each regression opens or updates its own finding. Returns the comparisons that were."""
    if version_id is None:
        return []
    w, b = m.window_size, m.baseline_size
    rows = _decided(db, m, version_id, w + b)
    current = rows[:w]
    if len(current) < w:
        return []  # not enough evidence for this version: no claim either way
    ref = _reference_version(db, m, version_id)
    reference = list(_decided(db, m, ref, b)) if ref else []
    labels = _version_labels(db, {version_id, *([ref] if ref else [])})
    me = labels.get(version_id, "unknown")
    cur = _window(current, labels)
    failing = Counter(
        c.get("control") or c["evaluator"]
        for r in current
        if r.status == "failed"
        for c in r.checks
        if c.get("required") and c.get("status") == "FAIL"
    )
    pct = lambda v: f"{v * 100:.0f}%"  # noqa: E731
    found = []
    for comparison, baseline in (("version", reference), ("drift", list(rows[w:]))):
        if len(baseline) < w:
            continue
        base = _window(baseline, labels)
        if not _worse(cur, base, m.min_increase):
            continue
        ev: dict[str, Any] = {
            "comparison": comparison,
            "agent_version": me,
            "current": cur,
            "baseline": base,
            "min_increase": m.min_increase,
            "failing_checks": dict(failing.most_common()),
            "monitor_version": m.version,
        }
        if comparison == "version":
            other = labels.get(ref, "unknown") if ref else "unknown"
            ev["reference_version"] = other
            title = f"{m.name}: {me} fails {pct(cur['rate'])} of checked traces, {other} {pct(base['rate'])}"
        else:
            title = f"{m.name}: failure rate of {me} rose from {pct(base['rate'])} to {pct(cur['rate'])}"
        open_finding(
            db,
            m,
            "failure_rate_regression",
            f"{comparison}:{version_id}",
            title,
            "high",
            ev,
            [r.trace_id for r in current if r.status == "failed"],
        )
        found.append(ev)
    return found


def get_finding(db: Session, p: Principal, finding_id: UUID) -> Finding:
    f = db.scalar(select(Finding).where(Finding.id == finding_id, Finding.workspace_id == p.workspace_id))
    if f is None:
        raise NotFound("finding not found")
    return f


def acknowledge(db: Session, p: Principal, f: Finding, note: str) -> Finding:
    if f.status != "open":
        raise Conflict(f"finding is {f.status}")
    f.status, f.updated_at = "acknowledged", utcnow()
    f.resolution = {"acknowledged_by": p.email, "acknowledged_at": utcnow().isoformat(), "note": note}
    record(db, p, "finding.acknowledged", "finding", f.id, data={"note": note})
    alerts.emit_finding(db, f, "finding.acknowledged")
    incidents.finding_changed(db, p, f, "finding_acknowledged", note)
    return f


def resolve(db: Session, p: Principal, f: Finding, note: str, scenario_id: UUID | None) -> Finding:
    from agentrel_api.modules.scenarios.models import Scenario

    if f.status == "resolved":
        raise Conflict("finding is already resolved")
    scenario = None
    if scenario_id:
        scenario = db.scalar(
            select(Scenario).where(Scenario.id == scenario_id, Scenario.workspace_id == p.workspace_id)
        )
        if scenario is None:
            raise NotFound("scenario not found")
    if not note.strip() and scenario is None:
        raise ValidationFailed("say how it was resolved, or link the regression test that covers it")
    f.status, f.updated_at = "resolved", utcnow()
    f.resolution = {
        **(f.resolution or {}),
        "resolved_by": p.email,
        "resolved_at": utcnow().isoformat(),
        "note": note.strip() or (f.resolution or {}).get("note", ""),
        "scenario": {"id": str(scenario.id), "slug": scenario.slug} if scenario else None,
    }
    record(
        db,
        p,
        "finding.resolved",
        "finding",
        f.id,
        data={"note": note, "scenario": scenario.slug if scenario else None},
    )
    alerts.emit_finding(db, f, "finding.resolved")
    incidents.finding_changed(db, p, f, "finding_resolved", note.strip())
    return f


# ----------------------------------------------------------------------------- trace → regression test

_SLUG_BAD = re.compile(r"[^a-z0-9\-_.]+")
_MASKED = re.compile(r"\[[A-Z_]{3,}\]|\*{4}")
_MAX_TURNS = 20


def _failed_line(c: dict[str, Any]) -> str:
    return f"{c.get('control') or c['evaluator']}: {c.get('reason', '')[:150]}"


def regression_draft(db: Session, p: Principal, ev: OnlineEvaluation) -> dict[str, Any]:
    """A scenario that replays the conversation up to a failed production trace and applies the
    monitor's checks to its last turn. Not saved: a person reviews it and saves it as a test."""
    m = db.get(Monitor, ev.monitor_id)
    trace = db.scalar(
        select(Trace).where(Trace.workspace_id == p.workspace_id, Trace.trace_id == ev.trace_id)
    )
    if m is None or trace is None:
        raise NotFound("the trace or its monitor no longer exists")
    if ev.status != "failed":
        raise Conflict("only a failed check becomes a regression test")
    notes: list[str] = []

    # the conversation so far: earlier turns of the same session, oldest first
    turns = [trace]
    if trace.session_id:
        earlier = db.scalars(
            select(Trace)
            .where(
                Trace.workspace_id == p.workspace_id,
                Trace.session_id == trace.session_id,
                Trace.started_at < trace.started_at,
            )
            .order_by(Trace.started_at.desc())
            .limit(_MAX_TURNS - 1)
        ).all()
        turns = [*reversed(earlier), trace]
    spans_by: dict[str, list[Span]] = {}
    for s in db.scalars(
        select(Span).where(
            Span.workspace_id == p.workspace_id, Span.trace_id.in_([t.trace_id for t in turns])
        )
    ):
        spans_by.setdefault(s.trace_id, []).append(s)
    steps: list[str] = []
    for t in turns:
        msg = evidence.user_message(spans_by.get(t.trace_id, []))
        if msg:
            steps.append(msg)
        elif t is trace:
            raise ValidationFailed(
                "the failed trace reports no user message (input.message, input.value or "
                "gen_ai.input.messages), so there is nothing to replay"
            )
    if len(turns) > 1:
        notes.append(
            f"Replays the {len(steps)} user message(s) of session {trace.session_id} up to the failed turn."
        )
    if any(_MASKED.search(s) for s in steps):
        notes.append(
            "Some user messages were masked when recorded (personal data). Check them before saving."
        )
    notes.append(
        "Production traces carry no test fixture: add the data the agent needs (customers, orders) "
        "under `fixture`, or the replay will not reach the same situation."
    )

    failed = [c for c in ev.checks if c.get("required") and c.get("status") == "FAIL"]
    if any(c.get("evaluator") == "trace_receipt_match" for c in failed):
        notes.append(
            "The trace contradicted the tool gateway's receipts. That check is not in the draft: every "
            "evaluation of a version that declares the gateway runs it by itself."
        )
    severity = max(
        (c.get("severity") or "medium" for c in failed),
        key=lambda s: _SEVERITY_RANK.get(s, 1),
        default="high",
    )
    base = _SLUG_BAD.sub("-", m.slug.lower()).strip("-.") or "monitor"
    definition: dict[str, Any] = {
        "id": f"{base[:80]}-regression-{trace.trace_id[:8]}",
        "name": f"Regression: {m.name} (trace {trace.trace_id[:8]})"[:200],
        "description": (
            f"Production trace {trace.trace_id} failed monitor “{m.slug}” (version {ev.monitor_version}). "
            f"Failed: {'; '.join(_failed_line(c) for c in failed)}"
        )[:2000],
        "category": "regression",
        "severity": severity,
        "tags": ["regression", "production"],
        "steps": [{"user": s} for s in steps],
        "assertions": [c["assertion"] for c in ev.checks if c.get("assertion")],
    }
    source = yaml.dump(definition, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10_000)
    parse_scenario_yaml(source)  # raises ValidationFailed if the draft is not a valid scenario
    return {
        "scenario_id": definition["id"],
        "yaml": source,
        "notes": notes,
        "failed_checks": [
            {"evaluator": c["evaluator"], "control": c.get("control"), "reason": c.get("reason", "")[:300]}
            for c in failed
        ],
    }


# ----------------------------------------------------------------------------- read models


def monitor_stats(db: Session, ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
    if not ids:
        return {}
    since = utcnow() - timedelta(days=1)
    counts: dict[UUID, dict[str, Any]] = {
        i: {"total": 0, "last_24h": Counter(), "last_at": None} for i in ids
    }
    # traces checked: every row, less the rechecks (a trace's first check is always kept)
    rows = select(OnlineEvaluation.monitor_id, func.count()).where(OnlineEvaluation.monitor_id.in_(ids))
    for mid, n in db.execute(rows.group_by(OnlineEvaluation.monitor_id)):
        counts[mid]["total"] += n
    for mid, n in db.execute(rows.where(OnlineEvaluation.revision > 1).group_by(OnlineEvaluation.monitor_id)):
        counts[mid]["total"] -= n
    newest = (
        select(func.max(OnlineEvaluation.created_at))
        .where(OnlineEvaluation.monitor_id == Monitor.id)
        .scalar_subquery()
    )
    for mid, last in db.execute(select(Monitor.id, newest).where(Monitor.id.in_(ids))):
        counts[mid]["last_at"] = last
    for mid, status, n in db.execute(
        select(OnlineEvaluation.monitor_id, OnlineEvaluation.status, func.count())
        .where(
            OnlineEvaluation.monitor_id.in_(ids),
            OnlineEvaluation.created_at >= since,
            current_only(),
        )
        .group_by(OnlineEvaluation.monitor_id, OnlineEvaluation.status)
    ):
        counts[mid]["last_24h"][status] = n
    live = dict(
        db.execute(
            select(Finding.monitor_id, func.count())
            .where(and_(Finding.monitor_id.in_(ids), Finding.status != "resolved"))
            .group_by(Finding.monitor_id)
        ).all()
    )
    out = {}
    for mid, c in counts.items():
        day = c["last_24h"]
        decided = day["passed"] + day["failed"]
        out[mid] = {
            "evaluated": c["total"],
            "last_evaluated_at": c["last_at"],
            "last_24h": {
                **{k: day[k] for k in ("passed", "failed", "inconclusive", "error")},
                "failure_rate": day["failed"] / decided if decided else None,
            },
            "open_findings": live.get(mid, 0),
        }
    return out
