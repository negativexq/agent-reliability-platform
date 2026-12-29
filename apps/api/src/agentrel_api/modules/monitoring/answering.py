"""Another model answers under the same agent version (ADR-0061).

A version is tested, approved and released with the models that answered then. Later a provider lets a
name point to a newer model, a router takes a cheaper one, or somebody changes a setting on the host. The
version stays the same and none of the evidence is about what runs now.

So each production trace is asked two things: which model did the agent ask for, and which one answered.
Both are compared with what the traces of the version's own tests say. Without tests nobody has said which
models are meant, and only one thing is told: the same name was answered by another model before.
"""

import hashlib
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.evaluations.models import EvaluationRun, ScenarioExecution
from agentrel_api.modules.monitoring import incidents
from agentrel_api.modules.monitoring.models import AnsweringModel
from agentrel_api.modules.monitoring.service import live_finding, open_finding
from agentrel_api.modules.tracing import genai
from agentrel_api.modules.tracing.models import Span, Trace
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

JOB_KIND = "answering_model.seen"
KIND = "model_changed"
Pair = tuple[str, str]  # asked, answered
SEEN_EVERY = timedelta(hours=1)  # how exact `last_seen_at` is: not a write for each trace
MOST = 100  # pairs kept of a version: whoever may send traces can also make names up
WAIT_S = 30.0  # for a test that is running and may own the trace
WAIT_AT_MOST = timedelta(hours=1)


def _by_version(
    db: Session, trace: Trace, spans: Iterable[dict[str, Any] | None], of: UUID | None
) -> dict[UUID, set[Pair]]:
    """The pairs of each version. A span belongs to the agent it names, for one batch or one trace can hold
    several agents (ADR-0050); one that names no registered agent belongs to `of`."""
    said = [(a or {}, pair) for a in spans if (pair := genai.asked_and_answered(a or {}))]
    names = {n for a, _ in said if isinstance(n := a.get("service.name"), str)}
    agents: dict[str, dict[str, UUID]] = {}
    if names:
        for slug, version, version_id in db.execute(
            select(Agent.slug, AgentVersion.version, AgentVersion.id)
            .join(AgentVersion, AgentVersion.agent_id == Agent.id)
            .where(Agent.workspace_id == trace.workspace_id, Agent.slug.in_(names))
        ):
            agents.setdefault(slug, {})[version] = version_id
    out: dict[UUID, set[Pair]] = {}
    for a, pair in said:
        versions = agents.get(str(a.get("service.name")))
        whose = (
            of if versions is None or of in versions.values() else versions.get(str(a.get("service.version")))
        )
        if whose is not None:
            out.setdefault(whose, set()).add(pair)
    return out


def on_ingest(
    db: Session, trace: Trace, items: list[dict[str, Any]], *, of: UUID | None, named_now: bool
) -> None:
    """Queues a look at each pair of models a version has not been seen with. `of`: the version of the
    spans that do not say whose they are. `named_now`: the first batch that says whose the trace is; the
    ones before are looked at too."""
    ws, now = trace.workspace_id, utcnow()
    spans = [s.get("attributes") for s in items]
    if named_now:
        spans += db.scalars(
            select(Span.attributes).where(
                Span.workspace_id == ws, Span.trace_id == trace.trace_id, Span.model.is_not(None)
            )
        )
    pairs = _by_version(db, trace, spans, of)
    if not pairs:
        return
    known: dict[UUID, dict[Pair, datetime]] = {v: {} for v in pairs}
    for r in db.execute(
        select(
            AnsweringModel.agent_version_id,
            AnsweringModel.asked,
            AnsweringModel.answered,
            AnsweringModel.last_seen_at,
        ).where(AnsweringModel.agent_version_id.in_(pairs))
    ):
        known[r.agent_version_id][(r.asked, r.answered)] = r.last_seen_at
    for version_id in sorted(pairs):
        _look(db, trace, version_id, pairs[version_id], known[version_id], now)


def _look(
    db: Session, trace: Trace, of: UUID, pairs: set[Pair], known: dict[Pair, datetime], now: datetime
) -> None:
    for asked, answered in sorted(pairs):
        last = known.get((asked, answered))
        if last is None and len(known) >= MOST:
            continue
        if last is None:
            name = hashlib.sha256(f"{asked}\0{answered}".encode()).hexdigest()[:16]
            queue.enqueue(
                db,
                JOB_KIND,
                {"version_id": str(of), "trace_id": trace.trace_id, "asked": asked, "answered": answered},
                workspace_id=trace.workspace_id,
                # of each trace, not of the pair: this trace may turn out to be a test's, and the next not
                dedupe_key=f"answering:{of}:{name}:{trace.trace_id}",
                delay_s=get_settings().online_eval_settle_s,
                priority=150,
            )
        elif now - last > SEEN_EVERY:
            db.execute(
                update(AnsweringModel)
                .where(
                    AnsweringModel.agent_version_id == of,
                    AnsweringModel.asked == asked,
                    AnsweringModel.answered == answered,
                    AnsweringModel.last_seen_at < now - SEEN_EVERY,
                )
                .values(last_seen_at=now)
            )


def tested(db: Session, version: AgentVersion) -> set[Pair]:
    """What the version asked and what answered in its evaluation runs, also those with injected faults: a
    model that stands in for one that fails has been tried there. Other agents it called are left out."""
    attrs = Span.attributes
    asked = func.coalesce(*(func.nullif(attrs[k].astext, "") for k in genai._ASKED_KEYS), "")
    answered = func.coalesce(*(func.nullif(attrs[k].astext, "") for k in genai._ANSWERED_KEYS), "")
    others = select(Agent.slug).where(
        Agent.workspace_id == version.workspace_id, Agent.id != version.agent_id
    )
    rows = db.execute(
        select(func.left(asked, 200), func.left(answered, 200))
        .distinct()
        .select_from(EvaluationRun)
        .join(ScenarioExecution, ScenarioExecution.run_id == EvaluationRun.id)
        .join(
            Span,
            (Span.workspace_id == ScenarioExecution.workspace_id)
            & (Span.trace_id == ScenarioExecution.trace_id),
        )
        .where(
            EvaluationRun.agent_version_id == version.id,
            Span.model.is_not(None),
            func.coalesce(attrs["service.name"].astext, "").not_in(others),
        )
    )
    return {(a, b) for a, b in rows if a or b}


def news(pair: Pair, tests: set[Pair], before: set[Pair]) -> tuple[str, list[str]] | None:
    """What is new about the pair, if anything: ("asked", the names the tests asked for), or ("answered",
    what answered to this name in the tests, or before in production when no test says)."""
    asked, answered = pair
    names = {a for a, _ in tests if a}
    if asked and names and asked not in names:
        return "asked", sorted(names)
    if not answered:
        return None  # a call that failed, or a library that does not say
    for seen in (tests, before):
        # without the name that was asked for, any model of the version will do
        models = {b for a, b in seen if b and (a == asked or not asked)}
        if models:
            return None if answered in models else ("answered", sorted(models))
    return None


def _may_be_a_test(db: Session, trace: Trace) -> bool:
    """An agent under test that sends its own spans opens the trace before its execution takes it over, and
    so do the agents it calls. Only executions that began before the trace can."""
    return trace.created_at > utcnow() - WAIT_AT_MOST and bool(
        db.scalar(
            select(ScenarioExecution.id)
            .join(EvaluationRun, EvaluationRun.id == ScenarioExecution.run_id)
            .join(AgentVersion, AgentVersion.id == EvaluationRun.agent_version_id)
            .where(
                EvaluationRun.workspace_id == trace.workspace_id,
                EvaluationRun.status == "running",
                ScenarioExecution.status == "running",
                ScenarioExecution.started_at <= trace.created_at,
                AgentVersion.adapter_config["trace"]["source"].astext == "ingest",
            )
            .limit(1)
        )
    )


def _seen(db: Session, version_id: UUID) -> set[Pair]:
    rows = db.execute(
        select(AnsweringModel.asked, AnsweringModel.answered).where(
            AnsweringModel.agent_version_id == version_id
        )
    )
    return {(asked, answered) for asked, answered in rows}


def handle(job: ClaimedJob) -> None:
    version_id, trace_id = UUID(job.payload["version_id"]), job.payload["trace_id"]
    pair: Pair = (job.payload["asked"], job.payload["answered"])
    with session_scope() as db:
        version = db.get(AgentVersion, version_id)
        agent = db.get(Agent, version.agent_id) if version else None
        if version is None or agent is None:
            return
        trace = db.scalar(
            select(Trace).where(Trace.workspace_id == version.workspace_id, Trace.trace_id == trace_id)
        )
        if trace is None or trace.source != "ingest":
            return
        if pair in _seen(db, version_id):
            return  # an earlier trace of the same moment
        if _may_be_a_test(db, trace):
            queue.enqueue(
                db,
                JOB_KIND,
                job.payload,
                workspace_id=version.workspace_id,
                dedupe_key=f"{JOB_KIND}:{job.id}",
                delay_s=WAIT_S,
                priority=150,
            )
            return
        tests = tested(db, version)  # before the lock: it reads every trace of the tests
        incidents.lock_workspace(db, agent.workspace_id)  # two new models at once see each other
        before = _seen(db, version_id)
        if pair in before or len(before) >= MOST:
            return
        now = utcnow()
        db.execute(
            insert(AnsweringModel).values(
                id=uuid4(),
                workspace_id=version.workspace_id,
                agent_version_id=version_id,
                asked=pair[0],
                answered=pair[1],
                first_seen_at=now,
                last_seen_at=now,
                trace_id=trace_id,
            )
        )
        what = news(pair, tests, before)
        if what is not None:
            _report(db, agent, version, pair, what, bool(tests), trace_id, now)


def _report(
    db: Session,
    agent: Agent,
    version: AgentVersion,
    pair: Pair,
    what: tuple[str, list[str]],
    has_tests: bool,
    trace_id: str,
    now: datetime,
) -> None:
    key = f"version:{version.id}"
    live = live_finding(db, agent, KIND, key)
    models = [
        {
            "asked": pair[0],
            "answered": pair[1],
            "new": what[0],
            "known": what[1][:20],
            "trace_id": trace_id,
            "at": now.isoformat(),
        },
        *(live.evidence.get("models", []) if live else []),
    ]
    name = pair[1] or pair[0]
    if len(models) > 1:
        title = f"{len(models)} other models under version {version.version}, the latest {name}"
    elif what[0] == "asked":
        title = f"Version {version.version} asks {pair[0]}, a model it was not tested with"
    else:
        title = f"{name} answers under version {version.version}, not {' or '.join(what[1][:2])}"
    open_finding(
        db,
        agent,
        KIND,
        key,
        title,
        # what was tested and released is not what runs; without tests nothing was promised
        "high" if has_tests else "medium",
        {
            "agent_version": version.version,
            "agent_version_id": str(version.id),
            "tested": has_tests,
            "models": models[:20],
        },
        [trace_id],
        occurrences=len(models),
    )


def of_version(db: Session, version: AgentVersion) -> list[dict[str, Any]]:
    """Every pair of the version: what its tests saw and what production did."""
    tests = tested(db, version)
    seen = {
        (r.asked, r.answered): r
        for r in db.scalars(select(AnsweringModel).where(AnsweringModel.agent_version_id == version.id))
    }
    return [
        {
            "asked": pair[0] or None,
            "answered": pair[1] or None,
            "tested": pair in tests,
            "first_seen_at": r.first_seen_at if (r := seen.get(pair)) else None,
            "last_seen_at": r.last_seen_at if r else None,
            "trace_id": r.trace_id if r else None,
        }
        for pair in sorted(tests | set(seen))
    ]
