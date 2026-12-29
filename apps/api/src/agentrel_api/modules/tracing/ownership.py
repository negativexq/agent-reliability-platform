"""Whose a trace is when several agents write to it (ADR-0050).

A trace is of the agent that was asked. One it calls runs in a program of its own, continues the trace
and exports its own part, under its own name, often before its caller does. So the first to write is not
always the one that was asked: the trace goes up to the caller once the caller's spans show the call."""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.tracing.models import Span


def same_agent(db: Session, one: UUID, other: UUID) -> bool:
    agents = db.scalars(select(AgentVersion.agent_id).where(AgentVersion.id.in_((one, other)))).all()
    return one == other or (len(agents) == 2 and agents[0] == agents[1])


def called_by_another(db: Session, workspace_id: UUID, trace_id: str, items: list[dict[str, Any]]) -> bool:
    """A span of this batch begins under one that names another program and is already there: an agent's own
    span ends, and is exported, after everything it did."""
    mine = {(s.get("attributes") or {}).get("service.name") for s in items}
    inside = {s["span_id"] for s in items}
    parents = {s["parent_span_id"] for s in items if s["parent_span_id"]} - inside
    if not parents or None in mine:
        return False
    return bool(
        db.scalar(
            select(Span.id)
            .where(
                Span.workspace_id == workspace_id,
                Span.trace_id == trace_id,
                Span.span_id.in_(parents),
                Span.attributes["service.name"].astext.not_in(mine),
            )
            .limit(1)
        )
    )


def asked(db: Session, workspace_id: UUID, trace_id: str, version: UUID) -> UUID:
    """The agent version the trace belongs to, starting from the one it was given to: its caller, that
    one's caller, and so on. An agent was called only if everything it did hangs under spans of other
    agents. Several may have called it: the trace moves when all ways up end at the same one. It knows no
    span id of a caller but the one it was given, so it cannot claim the caller's part by naming itself as
    the parent."""
    rows = db.execute(
        select(
            Span.span_id,
            Span.parent_span_id,
            Span.attributes["service.name"].astext,
            Span.attributes["service.version"].astext,
        ).where(Span.workspace_id == workspace_id, Span.trace_id == trace_id)
    ).all()
    author = {r[0]: (r[2], r[3]) for r in rows}
    # agent (name, version) -> who wrote the spans its own begin under; None: one begins under nothing seen
    above: dict[tuple[str | None, str | None], set[tuple[str | None, str | None] | None]] = {}
    for span_id, parent, *_ in rows:
        who = author[span_id]
        if author.get(parent) != who:
            above.setdefault(who, set()).add(author.get(parent))
    named = db.execute(
        select(AgentVersion.id, Agent.slug, AgentVersion.version)
        .join(Agent, Agent.id == AgentVersion.agent_id)
        .where(Agent.workspace_id == workspace_id, Agent.slug.in_({n for n, _ in above if n}))
    ).all()
    ids = {(slug, v): i for i, slug, v in named}
    names = {i: n for n, i in ids.items()}

    def callers(of: UUID) -> set[UUID]:
        who = above.get(names[of], set()) if of in names else set()
        up = {ids.get(w) for w in who if w is not None}  # type: ignore[arg-type]
        return set() if None in who or None in up else {u for u in up if u is not None}

    been, todo, tops = {version}, [version], []
    while todo:
        at = todo.pop()
        up = callers(at)
        if not up:
            tops.append(at)
        todo += up - been
        been |= up
    return tops[0] if len(tops) == 1 else version
