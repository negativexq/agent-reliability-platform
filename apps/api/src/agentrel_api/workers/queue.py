"""Durable PostgreSQL job queue (ADR-0002).

Delivery is at-least-once. `attempts` is incremented on every claim and acts as a fencing
token: completion/failure updates only apply if the job is still held by the same worker at
the same attempt, so a worker whose lease expired cannot overwrite a newer attempt.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from agentrel_api.core.config import get_settings
from agentrel_api.core.db import utcnow
from agentrel_api.workers.models import Job


@dataclass(frozen=True)
class ClaimedJob:
    id: UUID
    kind: str
    payload: dict[str, Any]
    attempt: int
    max_attempts: int
    worker_id: str


def enqueue(
    db: Session,
    kind: str,
    payload: dict[str, Any],
    *,
    workspace_id: UUID | None = None,
    dedupe_key: str | None = None,
    max_attempts: int | None = None,
    priority: int = 100,
    delay_s: float = 0,
) -> None:
    """Adds a job inside the caller's transaction. Duplicate dedupe keys are ignored.
    `delay_s` keeps the job from being claimed until that many seconds have passed."""
    stmt = insert(Job).values(
        kind=kind,
        payload=payload,
        workspace_id=workspace_id,
        dedupe_key=dedupe_key,
        max_attempts=max_attempts or get_settings().job_max_attempts,
        priority=priority,
        status="queued",
        attempts=0,
        run_after=utcnow() + timedelta(seconds=delay_s),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    if dedupe_key:
        stmt = stmt.on_conflict_do_nothing(index_elements=["dedupe_key"])
    db.execute(stmt)


# How many workspaces to try, fairest first, before falling back to the global order (their
# jobs may all be locked by workers claiming at the same moment).
_FAIR_CANDIDATES = 4


def _lost(now):  # type: ignore[no-untyped-def]
    """Running jobs whose worker stopped renewing the lease and that have attempts left."""
    return (Job.status == "running") & (Job.lease_expires_at < now) & (Job.attempts < Job.max_attempts)


def _same_workspace(ws: UUID | None):  # type: ignore[no-untyped-def]
    return Job.workspace_id.is_(None) if ws is None else Job.workspace_id == ws


def _pick(db: Session, *where: Any) -> Job | None:
    return db.execute(
        select(Job)
        .where(Job.status == "queued", *where)
        .order_by(Job.priority, Job.run_after)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()


def claim(db: Session, worker_id: str, lease_seconds: int) -> ClaimedJob | None:
    """Claims one runnable job: queued & due, or running with an expired lease (crash recovery).
    A lost job that has used all its attempts is not claimed again: `reap_exhausted` ends it.

    A lost job goes first: it was already started, and there are few of them. Then queued jobs
    by priority. Among workspaces with due jobs at the best priority, the one with the fewest
    jobs running now goes next, and on a tie the one whose job has waited longest; inside a
    workspace, jobs keep their order. So one workspace's backlog shares the workers with
    another workspace's run instead of making it wait until the backlog drains. The queued
    lookups read the partial indexes on queued jobs, so a long backlog is not sorted per claim.
    """
    now = utcnow()
    job = db.execute(
        select(Job)
        .where(_lost(now))
        .order_by(Job.lease_expires_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if job is None:
        due = (Job.status == "queued") & (Job.run_after <= now)
        best = db.scalar(select(Job.priority).where(due).order_by(Job.priority).limit(1))
        if best is not None:
            running = (
                select(Job.workspace_id, func.count().label("n"))
                .where(Job.status == "running", Job.lease_expires_at >= now)
                .group_by(Job.workspace_id)
                .subquery()
            )
            waiting = (
                select(Job.workspace_id, func.min(Job.run_after).label("since"))
                .where(due, Job.priority == best)
                .group_by(Job.workspace_id)
                .subquery()
            )
            candidates = (
                db.execute(
                    select(waiting.c.workspace_id)
                    .outerjoin(running, running.c.workspace_id.is_not_distinct_from(waiting.c.workspace_id))
                    .order_by(func.coalesce(running.c.n, 0), waiting.c.since)
                    .limit(_FAIR_CANDIDATES)
                )
                .scalars()
                .all()
            )
            for ws in candidates:
                job = _pick(db, Job.run_after <= now, Job.priority == best, _same_workspace(ws))
                if job is not None:
                    break
        if job is None:
            job = _pick(db, Job.run_after <= now)
    if job is None:
        db.commit()
        return None
    job.status = "running"
    job.attempts += 1
    job.locked_by = worker_id
    job.lease_expires_at = now + timedelta(seconds=lease_seconds)
    job.heartbeat_at = now
    job.updated_at = now
    claimed = ClaimedJob(job.id, job.kind, dict(job.payload), job.attempts, job.max_attempts, worker_id)
    db.commit()
    return claimed


GIVE_UP_AFTER = timedelta(days=1)


def describe(exc: BaseException) -> str:
    """An error as it is kept and shown: of a database error only what PostgreSQL said, not the
    statement and its values."""
    if isinstance(exc, DBAPIError):
        return f"{type(exc.orig).__name__}: {str(exc.orig).splitlines()[0] if str(exc.orig) else ''}"
    return f"{type(exc).__name__}: {exc}"


def pending(db: Session, kind: str, payload_key: str, value: str) -> bool:
    """Whether a job of this kind for this payload waits or runs."""
    return bool(
        db.scalar(
            select(Job.id)
            .where(Job.kind == kind, Job.status.in_(("queued", "running")))
            .where(Job.payload[payload_key].astext == value)
            .limit(1)
        )
    )


def take_exhausted(db: Session, worker_id: str, lease_seconds: int, limit: int = 20) -> list[ClaimedJob]:
    """Takes over jobs whose worker was lost (lease expired) on their last attempt. A worker that
    dies never calls `fail`, so without this such a job would stay `running` forever.

    The caller runs their exhaustion handlers and then ends them with `fail`. They stay `running`
    until then: a handler that fails, or a worker that dies in it, leaves the job to the next one
    once this lease has run out, so what the job was about always hears of it."""
    now = utcnow()
    jobs = db.scalars(
        select(Job)
        .where(Job.status == "running", Job.lease_expires_at < now, Job.attempts >= Job.max_attempts)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    lost = []
    for job in jobs:
        job.locked_by, job.updated_at = worker_id, now
        job.lease_expires_at = now + timedelta(seconds=lease_seconds)
        lost.append(
            ClaimedJob(job.id, job.kind, dict(job.payload), job.attempts, job.max_attempts, worker_id)
        )
    db.commit()
    return lost


def too_old(db: Session, j: ClaimedJob) -> bool:
    """Whether an exhaustion handler has been failing for a day: then the job ends without it."""
    since = db.scalar(select(Job.run_after).where(Job.id == j.id))
    return since is None or since < utcnow() - GIVE_UP_AFTER


def holds(db: Session, j: ClaimedJob) -> bool:
    """Whether this worker still holds the job at this attempt, locking the job row until the
    caller's transaction ends. A handler checks it before recording the outcome of an external
    side effect, so a worker whose lease expired cannot overwrite the attempt that took over."""
    return (
        db.scalar(
            select(Job.id)
            .where(
                Job.id == j.id,
                Job.locked_by == j.worker_id,
                Job.attempts == j.attempt,
                Job.status == "running",
            )
            .with_for_update()
        )
        is not None
    )


def heartbeat(db: Session, jobs: list[ClaimedJob], lease_seconds: int) -> int:
    if not jobs:
        return 0
    now = utcnow()
    total = 0
    for j in jobs:
        res = db.execute(
            update(Job)
            .where(
                Job.id == j.id,
                Job.locked_by == j.worker_id,
                Job.attempts == j.attempt,
                Job.status == "running",
            )
            .values(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=lease_seconds))
        )
        total += res.rowcount  # type: ignore[attr-defined]
    db.commit()
    return total


def _fenced(j: ClaimedJob):  # type: ignore[no-untyped-def]
    return update(Job).where(
        Job.id == j.id,
        Job.locked_by == j.worker_id,
        Job.attempts == j.attempt,
        Job.status == "running",
    )


def complete(db: Session, j: ClaimedJob) -> bool:
    res = db.execute(
        _fenced(j).values(
            status="succeeded", finished_at=utcnow(), updated_at=utcnow(), lease_expires_at=None
        )
    )
    return bool(res.rowcount)  # type: ignore[attr-defined]


def fail(db: Session, j: ClaimedJob, error: str, *, retryable: bool = True) -> str:
    """Schedules a retry with exponential backoff, or marks the job failed. Returns new status."""
    final = (not retryable) or j.attempt >= j.max_attempts
    values: dict[str, Any] = {
        "last_error": error[:4000],
        "updated_at": utcnow(),
        "lease_expires_at": None,
        "locked_by": None,
    }
    if final:
        values |= {"status": "failed", "finished_at": utcnow()}
    else:
        values |= {"status": "queued", "run_after": utcnow() + timedelta(seconds=min(60, 2**j.attempt))}
    res = db.execute(_fenced(j).values(**values))
    if not res.rowcount:  # type: ignore[attr-defined]
        return "stale"
    return "failed" if final else "queued"


class Deferred(Exception):  # noqa: N818 - a signal to the worker, not an error
    """Raised by a handler that cannot start yet (e.g. no free execution slot for its agent).
    The worker puts the job back without using up an attempt."""

    def __init__(self, reason: str, delay_s: float = 2.0):
        super().__init__(reason)
        self.delay_s = delay_s


def defer(db: Session, j: ClaimedJob, reason: str, delay_s: float) -> bool:
    """Returns a claimed job to the queue as if it had not been claimed: the attempt is given
    back, so waiting for a slot never exhausts a job. Fenced like `complete` and `fail`."""
    res = db.execute(
        _fenced(j).values(
            status="queued",
            attempts=Job.attempts - 1,
            run_after=utcnow() + timedelta(seconds=delay_s),
            last_error=f"deferred: {reason}"[:4000],
            updated_at=utcnow(),
            lease_expires_at=None,
            locked_by=None,
        )
    )
    return bool(res.rowcount)  # type: ignore[attr-defined]


FINISHED = ("succeeded", "failed", "cancelled")


def prune_finished(db: Session, days: int, limit: int = 5000) -> int:
    """Deletes one batch of jobs that ended more than `days` ago. Their dedupe keys go with them,
    which is safe because delivery is at-least-once anyway: a handler that gets the same work
    again finds it done."""
    # in a WITH, so it runs once: PostgreSQL may run a subquery again for each row, and as the rows deleted
    # so far are skipped, each time finds others, past the limit
    old = (
        select(Job.id)
        .where(Job.status.in_(FINISHED), Job.finished_at < utcnow() - timedelta(days=days))
        .limit(limit)
        .with_for_update(skip_locked=True)
        .cte("old")
    )
    ended = delete(Job).where(Job.id.in_(select(old.c.id)))
    res = db.execute(ended.execution_options(synchronize_session=False))
    return res.rowcount or 0  # type: ignore[attr-defined]


def cancel_where(db: Session, payload_key: str, value: str, kinds: tuple[str, ...]) -> int:
    res = db.execute(
        text(
            "UPDATE jobs SET status='cancelled', finished_at=now(), updated_at=now() "
            "WHERE status='queued' AND payload->>:k = :v AND kind = ANY(:kinds)"
        ),
        {"k": payload_key, "v": value, "kinds": list(kinds)},
    )
    return res.rowcount  # type: ignore[attr-defined]
