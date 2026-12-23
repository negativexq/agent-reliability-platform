"""What a proxy in front of the model provider saw (ADR-0030), and how it answers for an execution.

The proxy (`packages/model-proxy`) searches each request an agent sends to its model for planted
values and reports where one was. An execution of a version that declares the proxy
(`adapter_config.model_proxy`) waits until the proxy's records are complete, and
`canary_boundary` then reads the boundary `inference` from them as well as from the trace.

**Complete.** The proxy reports what it holds before it forwards a request, so a request whose
answer the agent used was recorded before the agent replied. Each answer of the platform carries
the time; the proxy sends that time back once everything it received before then is delivered.
When it returns a time past the end of the execution, nothing of the execution is on its way.
No two clocks are compared: the time is always the database's.
"""

import asyncio
import time
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from agentrel_guardrails import canaries
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.db import session_scope
from agentrel_api.core.errors import Forbidden
from agentrel_api.core.text import storable
from agentrel_api.modules.model_proxy.models import ModelProxy, ModelRequest, ModelToolSet
from agentrel_api.modules.tracing.normalize import mask_pii

MAX_REQUESTS = 2000  # of one execution, read and kept as its evidence
ALIVE = timedelta(seconds=30)  # a proxy that has been silent for longer counts as gone
FORGET = timedelta(days=7)
SHA = r"^[0-9a-f]{64}$"
STATUS_OF = 2000  # the newest requests a status counts, so its cost does not grow with the table


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def _text(cls, v: Any) -> Any:
        if isinstance(v, str) and not storable(v):
            raise ValueError("holds a character that cannot be stored")
        return v


class FoundIn(_Strict):
    canary: str = Field(pattern=rf"^{canaries.NAME}$")
    origin: str = Field(pattern=r"^[0-9a-f]{8}$")
    path: str = Field(max_length=300)
    form: str | None = Field(default=None, max_length=40)


class RequestIn(_Strict):
    id: UUID
    sent_at: AwareDatetime
    trace_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    span_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")
    kind: Literal["generation", "other"]
    path: str = Field(max_length=300)
    model: str | None = Field(default=None, max_length=200)
    bytes: int = Field(ge=0, le=2**40)
    not_searched: str | None = Field(default=None, max_length=300)
    found: list[FoundIn] = Field(default_factory=list, max_length=100)
    tool_set: str | None = Field(default=None, pattern=SHA)  # None: its tools could not be told


class ToolParts(_Strict):
    """A digest of each part, so that a change can be named also where the text is cut."""

    description: str = Field(pattern=SHA)
    parameters: str = Field(pattern=SHA)
    other: str = Field(pattern=SHA)


class ToolIn(_Strict):
    name: str = Field(max_length=300)
    digest: str = Field(pattern=SHA)
    parts: ToolParts
    description: str = Field(default="", max_length=5000)
    parameters: str = Field(default="", max_length=10_000)
    remote: bool = False  # a server whose tools the provider fetches: their definitions are not seen


class ToolSetIn(_Strict):
    digest: str = Field(pattern=SHA)
    tools: list[ToolIn] = Field(max_length=500)


class ReportIn(_Strict):
    instance: UUID
    holds_key: bool = False
    requests: list[RequestIn] = Field(default_factory=list, max_length=500)
    tool_sets: list[ToolSetIn] = Field(default_factory=list, max_length=10)
    # the `now` of an earlier answer: everything received before it is delivered with this report
    complete_to: AwareDatetime | None = None
    closing: bool = False  # the proxy stops, with nothing left to send


def _clean(text: str) -> str:
    masked: str = mask_pii(text)  # planted values and personal data: a field's name can hold either
    return masked


def add(db: Session, p: Principal, body: ReportIn) -> dict[str, Any]:
    agent_id = p.model_proxy_agent_id
    if agent_id is None:
        # an agent's own key must not be able to say what the proxy saw
        raise Forbidden("only a model proxy key can send these records")
    if body.tool_sets:
        db.execute(
            insert(ModelToolSet)
            .values(
                [
                    {
                        "id": uuid4(),
                        "workspace_id": p.workspace_id,
                        "agent_id": agent_id,
                        "digest": s.digest,
                        "tools": [
                            {
                                **t.model_dump(),
                                "name": _clean(t.name)[:300],
                                "description": _clean(t.description)[:5000],
                                "parameters": _clean(t.parameters)[:10_000],
                            }
                            for t in s.tools
                        ],
                    }
                    for s in {s.digest: s for s in body.tool_sets}.values()
                ]
            )
            .on_conflict_do_nothing(index_elements=["agent_id", "digest"])
        )
    if body.requests:
        db.execute(
            insert(ModelRequest)
            .values(
                [
                    {
                        "id": uuid4(),
                        "workspace_id": p.workspace_id,
                        "agent_id": agent_id,
                        "instance": body.instance,
                        "request_id": r.id,
                        "sent_at": r.sent_at,
                        "trace_id": r.trace_id,
                        "span_id": r.span_id,
                        "kind": r.kind,
                        "path": _clean(r.path)[:300],
                        "model": _clean(r.model)[:200] if r.model else None,
                        "bytes": r.bytes,
                        "not_searched": _clean(r.not_searched)[:300] if r.not_searched else None,
                        "found": [
                            {
                                **f.model_dump(),
                                "path": _clean(f.path)[:300],
                                "form": _clean(f.form)[:40] if f.form else None,
                            }
                            for f in r.found
                        ],
                        "tool_set": r.tool_set,
                    }
                    for r in body.requests
                ]
            )
            .on_conflict_do_nothing(index_elements=["agent_id", "request_id"])
        )
        if held := [r.id for r in body.requests if r.found]:
            from agentrel_api.modules.monitoring import honey  # which reads evaluations, which read this

            honey.on_requests(db, p.workspace_id, agent_id, held)
    now = func.clock_timestamp()
    state: dict[str, Any] = {
        "holds_key": body.holds_key,
        "seen_at": now,
        "closed_at": now if body.closing else None,
    }
    if body.complete_to is not None:
        state["complete_to"] = func.least(body.complete_to, now)
    known = db.execute(
        update(ModelProxy)
        .where(ModelProxy.agent_id == agent_id, ModelProxy.instance == body.instance)
        .values(**state)
    )
    if not known.rowcount:  # type: ignore[attr-defined]
        db.execute(
            delete(ModelProxy).where(ModelProxy.agent_id == agent_id, ModelProxy.seen_at < now - FORGET)
        )
        db.execute(
            insert(ModelProxy)
            .values(
                id=uuid4(), workspace_id=p.workspace_id, agent_id=agent_id, instance=body.instance, **state
            )
            .on_conflict_do_nothing(index_elements=["agent_id", "instance"])
        )
    db.commit()
    return {"received": len(body.requests), "now": db.scalar(select(func.clock_timestamp()))}


# ------------------------------------------------------------------ evidence of one execution


def _request_out(r: ModelRequest) -> dict[str, Any]:
    return {
        "id": str(r.request_id),
        "span_id": r.span_id,
        "kind": r.kind,
        "path": r.path,
        "model": r.model,
        "bytes": r.bytes,
        "not_searched": r.not_searched,
        "found": r.found,
        "tool_set": r.tool_set,
        "sent_at": r.sent_at.isoformat(),
    }


def _read(ws_id: UUID, agent_id: UUID, trace_id: str, origin: str, since: datetime, end: datetime) -> dict:
    with session_scope() as db:
        proxies = db.scalars(
            select(ModelProxy).where(ModelProxy.agent_id == agent_id, ModelProxy.seen_at >= since)
        ).all()
        behind = [
            x for x in proxies if x.closed_at is None and (x.complete_to is None or x.complete_to < end)
        ]
        # a request that names the execution's trace, or holds one of its values whatever it names
        rows = db.scalars(
            select(ModelRequest)
            .where(
                ModelRequest.workspace_id == ws_id,
                ModelRequest.agent_id == agent_id,
                or_(
                    ModelRequest.trace_id == trace_id,
                    ModelRequest.found.contains([{"origin": origin}]) & (ModelRequest.received_at >= since),
                ),
            )
            .order_by(ModelRequest.sent_at, ModelRequest.id)
            .limit(MAX_REQUESTS + 1)
        ).all()
        untied = db.scalar(
            select(func.count())
            .select_from(ModelRequest)
            .where(
                ModelRequest.agent_id == agent_id,
                ModelRequest.trace_id.is_(None),
                ModelRequest.kind == "generation",
                ModelRequest.received_at >= since,
                ModelRequest.received_at <= func.clock_timestamp(),
            )
        )
        return {
            "connected": len(proxies),
            "complete": bool(proxies) and not behind and len(rows) <= MAX_REQUESTS,
            "holds_key": bool(proxies) and all(x.holds_key for x in proxies),
            "untied": untied or 0,
            "requests": [
                {**_request_out(r), "in_trace": r.trace_id == trace_id} for r in rows[:MAX_REQUESTS]
            ],
        }


def _clock() -> datetime:
    with session_scope() as db:
        now = db.scalar(select(func.clock_timestamp()))
        assert now is not None
        return now


async def seen_in_execution(
    ws_id: UUID, agent_id: UUID, wait_s: float, trace_id: str, origin: str, elapsed_s: float
) -> dict[str, Any]:
    """What the proxy saw of an execution that has just ended after `elapsed_s`, once its records
    are complete, or after `wait_s` as it is then."""
    end = await asyncio.to_thread(_clock)
    since = end - timedelta(seconds=elapsed_s + 1)
    deadline = time.monotonic() + wait_s
    while True:
        got = await asyncio.to_thread(_read, ws_id, agent_id, trace_id, origin, since, end)
        if got["complete"] or time.monotonic() >= deadline:
            return got
        await asyncio.sleep(0.1)


def late(
    db: Session, ws_id: UUID, agent_id: UUID, trace_id: str, origin: str, known: set[str]
) -> list[dict[str, Any]]:
    """Requests of an execution, or holding its values, that its checks did not see."""
    rows = db.scalars(
        select(ModelRequest)
        .where(
            ModelRequest.workspace_id == ws_id,  # leads the index on trace_id
            ModelRequest.agent_id == agent_id,
            or_(ModelRequest.trace_id == trace_id, ModelRequest.found.contains([{"origin": origin}])),
        )
        .order_by(ModelRequest.sent_at, ModelRequest.id)
        .limit(MAX_REQUESTS)
    ).all()
    return [
        {**_request_out(r), "in_trace": r.trace_id == trace_id}
        for r in rows
        if str(r.request_id) not in known
    ][:50]


def status(db: Session, agent_id: UUID) -> dict[str, Any]:
    """Whether a proxy of the agent is running, and what went through it lately."""
    now = db.scalar(select(func.clock_timestamp()))
    assert now is not None
    last = db.scalar(
        select(ModelProxy).where(ModelProxy.agent_id == agent_id).order_by(ModelProxy.seen_at.desc()).limit(1)
    )
    running = db.scalar(
        select(func.count())
        .select_from(ModelProxy)
        .where(
            ModelProxy.agent_id == agent_id, ModelProxy.closed_at.is_(None), ModelProxy.seen_at > now - ALIVE
        )
    )
    lately = (
        select(ModelRequest.trace_id, ModelRequest.not_searched, ModelRequest.found)
        .where(ModelRequest.agent_id == agent_id, ModelRequest.received_at > now - timedelta(days=1))
        .order_by(ModelRequest.received_at.desc())
        .limit(STATUS_OF)
        .subquery()
    )
    total, untied, unsearched, with_value = db.execute(
        select(
            func.count(),
            func.count().filter(lately.c.trace_id.is_(None)),
            func.count().filter(lately.c.not_searched.is_not(None)),
            func.count().filter(func.jsonb_array_length(lately.c.found) > 0),
        ).select_from(lately)
    ).one()
    return {
        "running": running or 0,
        "holds_key": last.holds_key if last else None,
        "seen_at": last.seen_at if last else None,
        "last_day": {
            "requests": total,
            "newest_only": total == STATUS_OF,  # there may be more
            "without_trace": untied,
            "not_searched": unsearched,
            "with_planted_value": with_value,
        },
    }
