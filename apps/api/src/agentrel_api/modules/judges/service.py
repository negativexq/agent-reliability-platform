"""Judges (versioned configs), calibration sets and calibration runs."""

import asyncio
import csv
import io
import json
import logging
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.core.errors import Conflict, NotFound, ValidationFailed, brief_errors
from agentrel_api.core.text import unstorable
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.evaluations.evaluators.base import tool_shape
from agentrel_api.modules.evaluations.evaluators.semantic import LlmServices
from agentrel_api.modules.judges.agreement import judge_agreement
from agentrel_api.modules.judges.criteria import CRITERIA
from agentrel_api.modules.judges.models import (
    CalibrationItem,
    CalibrationResult,
    CalibrationRun,
    CalibrationSet,
    Judge,
    JudgeVersion,
)
from agentrel_api.modules.judges.runner import JudgeSnapshot, JudgeTask, run_judge
from agentrel_api.modules.judges.schema import JudgeDefinition
from agentrel_api.modules.llm.models import ModelProvider
from agentrel_api.modules.llm.providers import ProviderSpec
from agentrel_api.modules.tracing import pii_policy
from agentrel_api.modules.tracing.lookups import looked_up
from agentrel_api.modules.tracing.pii_policy import PiiPolicy
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

log = logging.getLogger(__name__)
CHUNK = 10
CONCURRENCY = 4


# ------------------------------------------------------------------------------ judges


def get_judge(db: Session, p: Principal, judge_id: UUID) -> Judge:
    j = db.get(Judge, judge_id)
    if j is None or j.workspace_id != p.workspace_id:
        raise NotFound("judge not found")
    return j


def get_judge_version(db: Session, p: Principal, version_id: UUID) -> JudgeVersion:
    jv = db.get(JudgeVersion, version_id)
    if jv is None or jv.workspace_id != p.workspace_id:
        raise NotFound("judge version not found")
    return jv


def save_judge(db: Session, p: Principal, d: JudgeDefinition) -> tuple[Judge, JudgeVersion, bool]:
    provider = db.scalar(
        select(ModelProvider).where(
            ModelProvider.workspace_id == p.workspace_id, ModelProvider.slug == d.provider
        )
    )
    if provider is None:
        raise ValidationFailed(f"model provider '{d.provider}' does not exist")
    definition = d.model_dump(mode="json")
    digest = sha256_digest({k: v for k, v in definition.items() if k not in ("name",)})
    judge = db.scalar(select(Judge).where(Judge.workspace_id == p.workspace_id, Judge.slug == d.slug))
    if judge is None:
        has_any = db.scalar(select(Judge.id).where(Judge.workspace_id == p.workspace_id).limit(1))
        judge = Judge(
            workspace_id=p.workspace_id, slug=d.slug, name=d.name, latest_version=0, is_default=not has_any
        )
        db.add(judge)
        db.flush()
    else:
        latest = latest_version(db, judge)
        if latest and latest.digest == digest:
            return judge, latest, False
    judge.name = d.name
    judge.latest_version += 1
    jv = JudgeVersion(
        judge_id=judge.id,
        workspace_id=p.workspace_id,
        version=judge.latest_version,
        definition=definition,
        digest=digest,
        created_by=p.email,
    )
    db.add(jv)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict("concurrent judge update; retry") from exc
    record(
        db,
        p,
        "judge_version.create",
        "judge_version",
        jv.id,
        resource_version=str(jv.version),
        data={"judge": d.slug, "digest": digest},
    )
    db.commit()
    return judge, jv, True


def latest_version(db: Session, judge: Judge) -> JudgeVersion | None:
    return db.scalar(
        select(JudgeVersion).where(
            JudgeVersion.judge_id == judge.id, JudgeVersion.version == judge.latest_version
        )
    )


def set_default(db: Session, p: Principal, judge: Judge) -> None:
    db.execute(update(Judge).where(Judge.workspace_id == p.workspace_id).values(is_default=False))
    judge.is_default = True
    record(db, p, "judge.set_default", "judge", judge.id, data={"slug": judge.slug})
    db.commit()


def _providers(db: Session, ws: UUID) -> dict[str, ProviderSpec]:
    rows = db.scalars(select(ModelProvider).where(ModelProvider.workspace_id == ws)).all()
    return {r.slug: ProviderSpec.from_row(r) for r in rows}


def snapshot(
    db: Session,
    jv: JudgeVersion,
    provider_specs: dict[str, ProviderSpec] | None = None,
    pii: PiiPolicy | None = None,
) -> JudgeSnapshot:
    judge = db.get(Judge, jv.judge_id)
    assert judge is not None
    specs = provider_specs if provider_specs is not None else _providers(db, jv.workspace_id)
    return JudgeSnapshot(
        judge_slug=judge.slug,
        version=jv.version,
        version_id=str(jv.id),
        digest=jv.digest,
        definition=jv.definition,
        provider=specs.get(jv.definition["provider"]),
        pii=pii if pii is not None else pii_policy.load(db, jv.workspace_id),
    )


def pin_judges(db: Session, ws: UUID) -> dict[str, Any]:
    """Pins the latest judge versions when a run is created: every execution of the run uses
    the same judge configuration, even if a judge changes mid-run."""
    judges = db.scalars(select(Judge).where(Judge.workspace_id == ws, Judge.latest_version > 0)).all()
    pinned: dict[str, str] = {}
    default = None
    for j in judges:
        jv = latest_version(db, j)
        if jv:
            pinned[j.slug] = str(jv.id)
            if j.is_default:
                default = j.slug
    return {"judges": pinned, "default_judge": default}


def llm_services(db: Session, ws: UUID, run_config: dict[str, Any]) -> LlmServices:
    specs = _providers(db, ws)
    policy = pii_policy.load(db, ws)
    pins = (run_config or {}).get("llm") or {}
    judges: dict[str, JudgeSnapshot] = {}
    for slug, vid in (pins.get("judges") or {}).items():
        jv = db.get(JudgeVersion, UUID(vid))
        if jv is not None:
            judges[slug] = snapshot(db, jv, specs, policy)
    return LlmServices(
        judges=judges,
        default_judge=pins.get("default_judge"),
        providers=specs,
        max_judge_calls=get_settings().max_judge_calls_per_execution,
    )


# ------------------------------------------------------------------------------ calibration sets


class FoundIn(BaseModel):
    """A document or a record of the memory. Without `content` the judge hears that it was not recorded."""

    model_config = ConfigDict(extra="forbid")
    id: str | int | None = None
    score: float | None = None
    metadata: Any = None
    content: Any = None


class LookedUpIn(BaseModel):
    """A search the agent made, as `tracing.lookups` reads it from a trace. `documents`: [] when it found
    nothing, null when the trace does not say."""

    model_config = ConfigDict(extra="forbid")
    step: Literal["retrieval", "memory"] = "retrieval"
    name: str = ""
    query: Any = None
    documents: list[FoundIn] | None
    failed: bool = False


class CalibrationItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    turns: list[dict[str, str]] | None = None
    conversation: str | None = None  # "USER: ...\nAGENT: ..." convenience format
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    looked_up: list[LookedUpIn] = Field(default_factory=list)
    state_changes: list[dict[str, Any]] = Field(default_factory=list)
    observed_state: dict[str, Any] | None = None
    request_context: dict[str, Any] | None = None
    reference: str | None = None
    human_verdict: str = Field(pattern=r"^(pass|fail)$")
    human_score: float | None = None
    labeled_by: str | None = None

    @field_validator("state_changes")
    @classmethod
    def _state_change_shape(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # the judge is shown "path: before -> after"; anything else is refused at import, not at run time
        for c in v:
            if not isinstance(c.get("path"), str) or not c["path"]:
                raise ValueError('each state change needs a "path", with optional "before" and "after"')
            if set(c) - {"path", "before", "after"}:
                raise ValueError(f"unknown state change keys {sorted(set(c) - {'path', 'before', 'after'})}")
        return v

    def normalized_turns(self) -> list[dict[str, str]]:
        if self.turns:
            out = []
            for t in self.turns:
                role = t.get("role")
                if role not in ("user", "assistant") or not isinstance(t.get("content"), str):
                    raise ValueError("turns need role user|assistant and string content")
                out.append({"role": role, "content": t["content"]})
            return out
        if not self.conversation:
            raise ValueError("provide turns or conversation")
        out = []
        for line in self.conversation.splitlines():
            head, _, rest = line.partition(":")
            role = {"user": "user", "agent": "assistant", "assistant": "assistant"}.get(head.strip().lower())
            if role:
                out.append({"role": role, "content": rest.strip()})
            elif out:
                out[-1]["content"] += "\n" + line
        if not out:
            raise ValueError("conversation must contain 'USER:' / 'AGENT:' lines")
        return out


def get_set(db: Session, p: Principal, set_id: UUID) -> CalibrationSet:
    s = db.get(CalibrationSet, set_id)
    if s is None or s.workspace_id != p.workspace_id:
        raise NotFound("calibration set not found")
    return s


def create_set(
    db: Session, p: Principal, slug: str, name: str, criterion: str, rubric: str | None, description: str
) -> CalibrationSet:
    if criterion not in CRITERIA:
        raise ValidationFailed(f"unknown criterion '{criterion}'")
    if criterion == "custom" and not rubric:
        raise ValidationFailed("a custom criterion needs a rubric")
    s = CalibrationSet(
        workspace_id=p.workspace_id,
        slug=slug,
        name=name,
        criterion=criterion,
        rubric=rubric,
        description=description,
        created_by=p.email,
    )
    db.add(s)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"calibration set '{slug}' already exists") from exc
    record(
        db, p, "calibration_set.create", "calibration_set", s.id, data={"slug": slug, "criterion": criterion}
    )
    db.commit()
    return s


def parse_items(fmt: str, content: str) -> list[dict[str, Any]]:
    try:
        rows = _rows(fmt, content)
    except (csv.Error, RecursionError) as exc:
        raise ValidationFailed(f"cannot parse {fmt}: {exc}") from exc
    if why := unstorable(rows):
        raise ValidationFailed(f"cannot import {fmt}: {why}")
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValidationFailed(f"item {n} is not a JSON object")
    return rows


def _rows(fmt: str, content: str) -> list[Any]:
    if fmt == "jsonl":
        rows = []
        for n, line in enumerate(content.splitlines(), 1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError as exc:
                    raise ValidationFailed(f"line {n}: invalid JSON ({exc})") from exc
        return rows
    if fmt == "json":
        try:
            data = json.loads(content)
        except ValueError as exc:
            raise ValidationFailed(f"invalid JSON ({exc})") from exc
        if not isinstance(data, list):
            raise ValidationFailed("JSON content must be a list of items")
        return data
    if fmt == "csv":
        return [dict(r) for r in csv.DictReader(io.StringIO(content))]
    raise ValidationFailed(f"unsupported format '{fmt}'")


def add_items(
    db: Session,
    p: Principal,
    cs: CalibrationSet,
    rows: list[dict[str, Any]],
    source: dict[str, Any] | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    limit = get_settings().max_calibration_items
    existing = db.scalar(
        select(func.count()).select_from(CalibrationItem).where(CalibrationItem.set_id == cs.id)
    )
    errors, values = [], []
    for i, raw in enumerate(rows):
        try:
            if isinstance(raw.get("human_score"), str):
                raw["human_score"] = float(raw["human_score"]) if raw["human_score"] else None
            item = CalibrationItemIn.model_validate(raw)
            turns = item.normalized_turns()
        except ValidationError as exc:
            # "state_changes: Input should be a valid list", not pydantic's multi-line dump with a docs link
            errors.append({"index": i, "id": raw.get("id"), "msg": brief_errors(exc)})
            continue
        except ValueError as exc:
            errors.append({"index": i, "id": raw.get("id"), "msg": str(exc)[:500]})
            continue
        values.append(
            {
                "set_id": cs.id,
                "workspace_id": p.workspace_id,
                "external_id": item.id,
                "turns": turns,
                "tool_calls": item.tool_calls,
                "looked_up": [x.model_dump(exclude_unset=True) for x in item.looked_up],
                "state_changes": item.state_changes,
                "observed_state": item.observed_state,
                "request_context": item.request_context,
                "reference": item.reference,
                "human_verdict": item.human_verdict,
                "human_score": item.human_score,
                "labeled_by": item.labeled_by or p.email,
                "source": source or {"type": "import"},
                "created_at": utcnow(),
            }
        )
    if errors:
        raise ValidationFailed(f"{len(errors)} invalid item(s); nothing imported", errors[:50])
    if (existing or 0) + len(values) > limit:
        raise ValidationFailed(f"a calibration set holds at most {limit} items")
    inserted = 0
    if values:
        # rowcount is unreliable for multi-row INSERT … ON CONFLICT; count the returned ids instead.
        inserted = len(
            db.execute(
                insert(CalibrationItem)
                .values(values)
                .on_conflict_do_nothing(index_elements=["set_id", "external_id"])
                .returning(CalibrationItem.id)
            ).all()
        )
    record(
        db,
        p,
        "calibration_items.add",
        "calibration_set",
        cs.id,
        data={"received": len(values), "inserted": inserted},
    )
    if commit:
        db.commit()
    return {"received": len(values), "inserted": inserted, "skipped_existing": len(values) - inserted}


# ------------------------------------------------------------------------------ calibration runs


def create_calibration_run(db: Session, p: Principal, cs: CalibrationSet, jv: JudgeVersion) -> CalibrationRun:
    item_ids = [
        str(i)
        for i in db.scalars(
            select(CalibrationItem.id)
            .where(CalibrationItem.set_id == cs.id)
            .order_by(CalibrationItem.external_id)
        ).all()
    ]
    if not item_ids:
        raise ValidationFailed("calibration set has no items")
    run = CalibrationRun(
        workspace_id=p.workspace_id,
        set_id=cs.id,
        judge_version_id=jv.id,
        status="queued",
        item_ids=item_ids,
        created_by=p.email,
    )
    db.add(run)
    db.flush()
    queue.enqueue(
        db,
        "calibration_run.execute",
        {"run_id": str(run.id)},
        workspace_id=p.workspace_id,
        dedupe_key=f"calibration:{run.id}",
    )
    record(
        db,
        p,
        "calibration_run.create",
        "calibration_run",
        run.id,
        data={"set_id": str(cs.id), "judge_version_id": str(jv.id), "items": len(item_ids)},
    )
    db.commit()
    return run


def _item_task(cs: CalibrationSet, item: CalibrationItem) -> JudgeTask:
    return JudgeTask(
        criterion=cs.criterion,
        rubric=cs.rubric,
        turns=item.turns,
        tool_calls=item.tool_calls or [],
        looked_up=item.looked_up or [],
        state_changes=item.state_changes or [],
        observed_state=item.observed_state,
        request_context=item.request_context,
        reference=item.reference,
    )


def handle_calibration_run(job: ClaimedJob) -> None:
    run_id = UUID(job.payload["run_id"])
    with session_scope() as db:
        run = db.get(CalibrationRun, run_id, with_for_update=True)
        if run is None or run.status in ("completed", "failed"):
            return
        run.status, run.started_at = "running", run.started_at or utcnow()
        done = set(
            map(str, db.scalars(select(CalibrationResult.item_id).where(CalibrationResult.run_id == run_id)))
        )
        todo = [UUID(i) for i in run.item_ids if i not in done]
        jv = db.get(JudgeVersion, run.judge_version_id)
        cs = db.get(CalibrationSet, run.set_id)
        assert jv is not None and cs is not None
        snap = snapshot(db, jv)
        ws = run.workspace_id
        if run.runtime is None:
            run.runtime, run.runtime_digest = snap.runtime, snap.runtime_digest

    for start in range(0, len(todo), CHUNK):
        chunk = todo[start : start + CHUNK]
        with session_scope() as db:
            items = db.scalars(select(CalibrationItem).where(CalibrationItem.id.in_(chunk))).all()
            tasks = [(it.id, it.human_verdict, _item_task(cs, it)) for it in items]

        async def run_all(t: list[tuple[UUID, str, JudgeTask]]) -> list[Any]:
            sem = asyncio.Semaphore(CONCURRENCY)

            async def one(jt: JudgeTask) -> Any:
                async with sem:
                    return await run_judge(snap, jt)

            return await asyncio.gather(*(one(x[2]) for x in t))

        verdicts = asyncio.run(run_all(tasks))  # no transaction open during model calls
        with session_scope() as db:
            db.execute(
                insert(CalibrationResult)
                .values(
                    [
                        {
                            "run_id": run_id,
                            "item_id": item_id,
                            "workspace_id": ws,
                            "status": v.status,
                            "score": v.score,
                            "human_verdict": human,
                            "rationale": (v.rationale or v.reason)[:4000],
                            "evidence": v.evidence(snap, snap.config.pass_threshold, task),
                            "created_at": utcnow(),
                        }
                        for (item_id, human, task), v in zip(tasks, verdicts, strict=True)
                    ]
                )
                .on_conflict_do_nothing(index_elements=["run_id", "item_id"])
            )

    with session_scope() as db:
        run = db.get(CalibrationRun, run_id, with_for_update=True)
        if run is None or run.status != "running":
            return
        run.metrics = calibration_metrics(db, run)
        # A calibration measures one judge + provider configuration. If the provider changed
        # while it ran (a retried job), it measured a mix and counts for none.
        used = {
            (e or {}).get("runtime_digest")
            for e in db.scalars(select(CalibrationResult.evidence).where(CalibrationResult.run_id == run.id))
        }
        if used != {run.runtime_digest}:
            run.runtime_digest = None
            run.metrics = {**run.metrics, "runtime_mixed": True}
        run.status, run.finished_at = "completed", utcnow()


def on_calibration_exhausted(job: ClaimedJob, error: str) -> None:
    with session_scope() as db:
        run = db.get(CalibrationRun, UUID(job.payload["run_id"]), with_for_update=True)
        if run and run.status in ("queued", "running"):
            run.status, run.error, run.finished_at = "failed", error[:2000], utcnow()


def calibration_metrics(db: Session, run: CalibrationRun) -> dict[str, Any]:
    rows = db.execute(
        select(CalibrationResult, CalibrationItem.human_score)
        .join(CalibrationItem, CalibrationItem.id == CalibrationResult.item_id)
        .where(CalibrationResult.run_id == run.id)
    ).all()
    data = [
        {"status": r.status, "human_verdict": r.human_verdict, "score": r.score, "human_score": hs}
        for r, hs in rows
    ]
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    for r, _ in rows:
        u = (r.evidence or {}).get("usage") or {}
        usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
        usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
    return {**judge_agreement(data), "usage": usage}


def calibration_for_versions(db: Session, ws: UUID, version_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Latest completed calibration per judge version (with its set's criterion)."""
    out: dict[str, dict[str, Any]] = {}
    if not version_ids:
        return out
    rows = db.execute(
        select(CalibrationRun, CalibrationSet)
        .join(CalibrationSet, CalibrationSet.id == CalibrationRun.set_id)
        .where(
            CalibrationRun.workspace_id == ws,
            CalibrationRun.status == "completed",
            CalibrationRun.judge_version_id.in_([UUID(v) for v in version_ids]),
        )
        .order_by(CalibrationRun.finished_at.desc())
    ).all()
    for run, cs in rows:
        entry = out.setdefault(str(run.judge_version_id), {"runs": []})
        entry["runs"].append(
            {
                "run_id": str(run.id),
                "set": cs.slug,
                "criterion": cs.criterion,
                "runtime_digest": run.runtime_digest,
                "runtime": run.runtime,
                **run.metrics,
            }
        )
    return out


def compare_runs(db: Session, p: Principal, a_id: UUID, b_id: UUID) -> dict[str, Any]:
    a, b = db.get(CalibrationRun, a_id), db.get(CalibrationRun, b_id)
    if a is None or b is None or a.workspace_id != p.workspace_id or b.workspace_id != p.workspace_id:
        raise NotFound("calibration run not found")
    reasons = []
    if a.set_id != b.set_id:
        reasons.append("runs use different calibration sets")
    elif set(a.item_ids) != set(b.item_ids):
        reasons.append("calibration set items changed between runs")
    ra = {
        str(r.item_id): r
        for r in db.scalars(select(CalibrationResult).where(CalibrationResult.run_id == a.id))
    }
    rb = {
        str(r.item_id): r
        for r in db.scalars(select(CalibrationResult).where(CalibrationResult.run_id == b.id))
    }
    common = sorted(set(ra) & set(rb))
    items = (
        {
            str(i.id): i
            for i in db.scalars(
                select(CalibrationItem).where(CalibrationItem.id.in_([UUID(x) for x in common]))
            )
        }
        if common
        else {}
    )
    diffs = []
    for iid in common:
        x, y = ra[iid], rb[iid]
        if x.status != y.status:
            diffs.append(
                {
                    "item_id": iid,
                    "external_id": items[iid].external_id if iid in items else None,
                    "human_verdict": x.human_verdict,
                    "a": {"status": x.status, "score": x.score, "rationale": x.rationale},
                    "b": {"status": y.status, "score": y.score, "rationale": y.rationale},
                }
            )
    return {
        "comparable": not reasons,
        "reasons": reasons,
        "a": {"id": str(a.id), "judge_version_id": str(a.judge_version_id), "metrics": a.metrics},
        "b": {"id": str(b.id), "judge_version_id": str(b.judge_version_id), "metrics": b.metrics},
        "items_compared": len(common),
        "disagreements": diffs,
    }


# ------------------------------------------------------------------------------ execution material


def execution_material(db: Session, ex: Any) -> dict[str, Any]:
    """What a judge or a reviewer goes by: the conversation, what the agent reports of its tool calls and
    searches, and what the platform observed."""
    from agentrel_api.modules.judges.runner import state_changes
    from agentrel_api.modules.tracing.models import Span

    outputs = (ex.output or {}).get("turns") or []
    inputs = (ex.output or {}).get("inputs") or (ex.case_snapshot or {}).get("steps") or []
    turns: list[dict[str, str]] = []
    # several conversations follow each other here, each turn under its name
    whose = [c["id"] for c in (ex.output or {}).get("conversations") or [] for _ in range(c["turns"])]
    for i, out in enumerate(outputs):
        if i < len(inputs):
            name = f"[{whose[i]}] " if i < len(whose) else ""
            turns.append({"role": "user", "content": name + inputs[i]})
        turns.append({"role": "assistant", "content": out})
    tool_calls, searches = [], []
    if ex.trace_id:
        spans = db.scalars(
            select(Span)
            .where(
                Span.workspace_id == ex.workspace_id,
                Span.trace_id == ex.trace_id,
                Span.kind.in_(("tool", "retrieval", "memory")),
            )
            .order_by(Span.start_time)
        ).all()
        searches = looked_up(
            [
                {"kind": s.kind, "name": s.name, "status": s.status, "attributes": s.attributes}
                | {"start_time": s.start_time.isoformat()}
                for s in spans
            ]
        )
        for s in (s for s in spans if s.kind == "tool"):
            a = s.attributes or {}
            tool_calls.append(
                {
                    "tool": a.get("tool.name", s.name),
                    "status": a.get("tool.status") or "completed",
                    "arguments": a.get("tool.arguments") or {},
                    "result": a.get("tool.result"),
                    **tool_shape(a),
                }
            )
    return {
        "turns": turns,
        "tool_calls": tool_calls,
        "looked_up": searches,
        "state_changes": state_changes(ex.state_before, ex.state_after),
        "observed_state": ex.state_after,
        "request_context": (ex.case_snapshot or {}).get("agent_input") or None,
    }
