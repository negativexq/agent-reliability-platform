"""Durable PostgreSQL job queue (ADR-0002).

Delivery is at-least-once. `attempts` is incremented on every claim and acts as a fencing
token: completion/failure updates only apply if the job is still held by the same worker at
the same attempt, so a worker whose lease expired cannot overwrite a newer attempt.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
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


def claim(db: Session, worker_id: str, lease_seconds: int) -> ClaimedJob | None:
    """Claims one runnable job: queued & due, or running with an expired lease (crash recovery)."""
    now = utcnow()
    job = db.execute(
        select(Job)
        .where(
            or_(
                (Job.status == "queued") & (Job.run_after <= now),
                (Job.status == "running") & (Job.lease_expires_at < now),
            )
        )
        .order_by(Job.priority, Job.run_after)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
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


def cancel_where(db: Session, payload_key: str, value: str, kinds: tuple[str, ...]) -> int:
    res = db.execute(
        text(
            "UPDATE jobs SET status='cancelled', finished_at=now(), updated_at=now() "
            "WHERE status='queued' AND payload->>:k = :v AND kind = ANY(:kinds)"
        ),
        {"k": payload_key, "v": value, "kinds": list(kinds)},
    )
    return res.rowcount  # type: ignore[attr-defined]
