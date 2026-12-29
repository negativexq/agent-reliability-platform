"""Whether the people who approve can have read what they approve (ADR-0060).

Nobody is watched while they read. What is known is how long a person had for a decision at most: since
their decision before it, or since the request came in, whichever was later. That is compared with how long
it takes to read what is new in the request, against the one they decided just before. When the time was too
short, the request was approved unread, or read ahead with others. A long time says nothing: it is a limit,
not a measurement of attention.
"""

from collections import Counter
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from agentrel_api.modules.agents.models import Agent
from agentrel_api.modules.approvals.models import ApprovalRequest as A
from agentrel_api.modules.monitoring.service import open_finding

# 300 words a minute. Adults read 238 on average (Brysbaert 2019), so a fast reader is not called careless.
MS_PER_WORD = 200
KIND = "approved_unread"
# A finding needs this many approvals of an agent within a day that nobody can have read, and most of them.
FEWEST = 10
WITHIN = timedelta(days=1)


def _words(value: Any) -> Counter[str]:
    """The words in what is asked for; the names of the parameters are the same each time."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return sum((_words(v) for v in value), Counter())
    return Counter() if value is None else Counter(str(value).split())


def _asked(a: A) -> Counter[str]:
    return _words([a.action, a.actor, a.params, a.reason])


def note(db: Session, a: A, person: str, at: datetime) -> None:
    """Writes down, with the decision, how long the person had for it at most and how much was new to them.
    The caller holds the person's lock, so two decisions at once are one after the other here too."""
    before = db.scalar(
        select(A)
        .where(A.workspace_id == a.workspace_id, A.decided_by == person, A.decided_at.is_not(None))
        .order_by(A.decided_at.desc())
        .limit(1)
    )
    since = max(a.created_at, before.decided_at) if before and before.decided_at else a.created_at
    a.had_ms = max(0, int((at - since) / timedelta(milliseconds=1)))
    a.new_words = (_asked(a) - (_asked(before) if before else Counter())).total()


def lock_person(db: Session, workspace_id: UUID, person: str) -> None:
    db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"approvals:{workspace_id}:{person}", 0)))
    )


def unread(a: A) -> bool:
    return a.had_ms is not None and a.new_words is not None and a.had_ms < a.new_words * MS_PER_WORD


def out(a: A) -> dict[str, Any] | None:
    if a.had_ms is None or a.new_words is None:
        return None
    return {
        "had_s": round(a.had_ms / 1000, 1),
        "reading_s": round(a.new_words * MS_PER_WORD / 1000, 1),
        "unread": unread(a),
    }


_UNREAD = A.had_ms < A.new_words * MS_PER_WORD
_APPROVED = A.state != "REJECTED"  # what was approved can be used, expired or cancelled since


def tell(db: Session, a: A) -> None:
    """Opens the agent's finding once most of what was approved for it in a day cannot have been read. It
    names no person: that is for an admin, on the approvals page."""
    if a.agent_id is None or a.state != "APPROVED" or not unread(a) or a.decided_at is None:
        return
    row = db.execute(
        select(
            func.count(),
            func.count().filter(_UNREAD),
            func.count(A.decided_by.distinct()),
            func.percentile_cont(0.5).within_group(A.had_ms),
        ).where(
            A.workspace_id == a.workspace_id,
            A.agent_id == a.agent_id,
            A.decided_at > a.decided_at - WITHIN,
            A.had_ms.is_not(None),
            _APPROVED,
        )
    ).one()
    approved, fast, people, median = row
    agent = db.get(Agent, a.agent_id)
    if agent is None or fast < FEWEST or fast * 2 < approved:
        return
    open_finding(
        db,
        agent,
        KIND,
        "approvals",
        f"{fast} of {approved} approvals within a day came faster than the request can be read",
        "medium",
        {
            "approved": approved,
            "unread": fast,
            "people": people,
            "median_s": round(float(median) / 1000, 1),
            "until": a.decided_at.isoformat(),
        },
        [],
        occurrences=fast,
    )


def _numbers() -> list[Any]:
    return [
        func.count(A.decided_by).label("decided"),
        func.count(A.decided_by).filter(_APPROVED).label("approved"),
        func.count(A.had_ms).label("timed"),
        func.count().filter(_UNREAD).label("unread"),
        func.percentile_cont(0.5).within_group(A.had_ms).label("median"),
    ]


def _row(r: Any) -> dict[str, Any]:
    return {
        "decided": r.decided,
        "approved": r.approved,
        "timed": r.timed,  # decided since the time is written down; the next two are about these
        "unread": r.unread,
        "median_s": None if r.median is None else round(float(r.median) / 1000, 1),
    }


def summary(db: Session, workspace_id: UUID, now: datetime, days: int, person: str | None) -> dict[str, Any]:
    """Per action and per person, over the last `days`. `person`: only this one's row (None: everybody's)."""
    since = now - timedelta(days=days)
    # left without an answer: nobody decided before it ended
    late = and_(A.decided_by.is_(None), A.expires_at <= now, A.state.in_(("REQUESTED", "EXPIRED")))
    when = or_(A.decided_at > since, and_(A.decided_at.is_(None), A.created_at > since))
    actions = db.execute(
        select(A.action, Agent.slug.label("agent"), func.count().filter(late).label("expired"), *_numbers())
        .outerjoin(Agent, Agent.id == A.agent_id)
        .where(A.workspace_id == workspace_id, when)
        .group_by(A.action, Agent.slug)
        .having(func.count(A.decided_by) + func.count().filter(late) > 0)
        .order_by(func.count(A.decided_by).desc(), A.action, Agent.slug)
        .limit(50)
    ).all()
    decided = [A.workspace_id == workspace_id, A.decided_at > since]
    mine = [A.decided_by == person] if person else []
    hour = (
        select(
            A.decided_by.label("person"),
            func.count()
            .over(
                partition_by=A.decided_by,
                order_by=func.extract("epoch", A.decided_at),
                range_=(-3600, 0),
            )
            .label("n"),
        )
        .where(*decided, *mine)
        .subquery()
    )
    busiest = dict(db.execute(select(hour.c.person, func.max(hour.c.n)).group_by(hour.c.person)).all())
    people = db.execute(
        select(A.decided_by.label("person"), *_numbers())
        .where(*decided, *mine)
        .group_by(A.decided_by)
        .order_by(func.count().desc(), A.decided_by)
        .limit(50)
    ).all()
    return {
        "days": days,
        "actions": [{"action": r.action, "agent": r.agent, "expired": r.expired, **_row(r)} for r in actions],
        "people": [{"person": r.person, "busiest_hour": busiest.get(r.person, 0), **_row(r)} for r in people],
        "only_yours": person is not None,
    }
