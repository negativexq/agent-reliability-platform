"""Durable job queue against real PostgreSQL: claiming, leases, fencing, retries."""

import threading
from datetime import timedelta
from uuid import uuid4

import pytest
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.workers import queue
from agentrel_api.workers.models import Job
from sqlalchemy import select, text, update

pytestmark = pytest.mark.integration


def _enqueue(n=1, **kw):
    with session_scope() as db:
        for i in range(n):
            queue.enqueue(db, "noop", {"i": i}, **kw)


def test_dedupe_key_is_idempotent(db):
    _enqueue(dedupe_key="same")
    _enqueue(dedupe_key="same")
    with session_scope() as s:
        assert len(s.scalars(select(Job)).all()) == 1


def test_skip_locked_concurrent_claims_never_double_deliver(db):
    _enqueue(40)
    claimed: list = []
    lock = threading.Lock()

    def worker(name):
        while True:
            with session_scope() as s:
                j = queue.claim(s, name, 60)
            if j is None:
                return
            with lock:
                claimed.append(j.id)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(claimed) == 40 and len(set(claimed)) == 40


def test_expired_lease_is_reclaimed_and_stale_worker_is_fenced(db):
    _enqueue()
    with session_scope() as s:
        first = queue.claim(s, "crashed", 60)
    assert first is not None
    with session_scope() as s:  # simulate a crash: lease expires without heartbeat
        s.execute(update(Job).values(lease_expires_at=utcnow() - timedelta(seconds=1)))
    with session_scope() as s:
        second = queue.claim(s, "rescuer", 60)
    assert second is not None and second.id == first.id and second.attempt == 2
    with session_scope() as s:
        assert queue.complete(s, first) is False  # stale attempt cannot complete
        assert queue.heartbeat(s, [first], 60) == 0
    with session_scope() as s:
        assert queue.complete(s, second) is True
        assert s.get(Job, first.id).status == "succeeded"


def test_retry_backoff_then_terminal_failure(db):
    _enqueue(max_attempts=2)
    with session_scope() as s:
        j1 = queue.claim(s, "w", 60)
    with session_scope() as s:
        assert queue.fail(s, j1, "boom") == "queued"
    with session_scope() as s:
        assert queue.claim(s, "w", 60) is None  # backoff: not yet due
        s.execute(update(Job).values(run_after=utcnow()))
    with session_scope() as s:
        j2 = queue.claim(s, "w", 60)
    with session_scope() as s:
        assert queue.fail(s, j2, "boom again") == "failed"
        job = s.get(Job, j2.id)
        assert job.status == "failed" and job.attempts == 2 and "boom again" in job.last_error


def test_default_attempts_come_from_settings(db, monkeypatch):
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "job_max_attempts", 5)
    _enqueue()
    _enqueue(dedupe_key="explicit", max_attempts=4)
    with session_scope() as s:
        assert sorted(j.max_attempts for j in s.scalars(select(Job))) == [4, 5]


def _expire():
    with session_scope() as s:
        s.execute(update(Job).values(lease_expires_at=utcnow() - timedelta(seconds=1)))


def test_a_job_whose_worker_keeps_dying_stops_at_max_attempts(db):
    """A worker killed mid-job never calls fail(); the attempt limit must still hold."""
    _enqueue(max_attempts=2)
    for n in (1, 2):
        with session_scope() as s:
            j = queue.claim(s, f"w{n}", 60)
        assert j is not None and j.attempt == n
        _expire()  # the process died: no fail(), no heartbeat
    with session_scope() as s:
        assert queue.claim(s, "w3", 60) is None
    with session_scope() as s:
        (lost,) = queue.take_exhausted(s, "reaper", 60)
        assert queue.take_exhausted(s, "reaper2", 60) == []  # one worker has it
    assert lost.id == j.id and lost.attempt == 2
    with session_scope() as s:
        queue.fail(s, lost, "the worker was lost (lease expired)")
    with session_scope() as s:
        job = s.get(Job, j.id)
        assert job.status == "failed" and job.attempts == 2 and job.locked_by is None
        assert "lease expired" in job.last_error
        assert queue.take_exhausted(s, "reaper", 60) == []  # reported once


def test_the_worker_runs_the_exhaustion_handler_of_a_lost_job(db, monkeypatch):
    from agentrel_api.workers import runner

    seen: list = []
    monkeypatch.setitem(
        runner.HANDLERS, "noop", runner.Handler(lambda j: None, lambda j, e: seen.append((j.id, e)))
    )
    _enqueue(max_attempts=1)
    with session_scope() as s:
        j = queue.claim(s, "dead", 60)
    _expire()
    assert runner.Worker(worker_id="rescuer").run_once() is False  # nothing left to run
    assert [x[0] for x in seen] == [j.id] and "lease expired" in seen[0][1]


def _claims(n: int) -> list:
    out = []
    for i in range(n):
        with session_scope() as s:
            j = queue.claim(s, f"slot{i}", 60)  # held: each claim keeps a slot busy
        assert j is not None
        out.append(j)
    return out


def _ws_of(jobs) -> list:
    with session_scope() as s:
        ws = dict(s.execute(select(Job.id, Job.workspace_id).where(Job.id.in_([j.id for j in jobs]))).all())
    return [ws[j.id] for j in jobs]


def test_a_backlog_in_one_workspace_does_not_hold_up_another(db):
    a, b = uuid4(), uuid4()
    _enqueue(50, workspace_id=a)  # queued first
    _enqueue(3, workspace_id=b)
    order = _ws_of(_claims(6))
    # the workspace with fewer running jobs goes next; on a tie, the one waiting longer
    assert order == [a, b, a, b, a, b]


def test_priority_still_comes_before_fairness(db):
    a, b = uuid4(), uuid4()
    _enqueue(3, workspace_id=a, priority=10)
    _enqueue(2, workspace_id=b, priority=100)
    assert _ws_of(_claims(5)) == [a, a, a, b, b]


def test_jobs_of_one_workspace_keep_their_order(db):
    a = uuid4()
    with session_scope() as s:
        for i in range(5):
            queue.enqueue(s, "noop", {"i": i}, workspace_id=a, delay_s=-10 + i)
    assert [j.payload["i"] for j in _claims(5)] == [0, 1, 2, 3, 4]


def test_finished_jobs_are_deleted_after_the_retention_period(db, worker):
    from agentrel_api.workers.runner import schedule_periodic

    ended = {"succeeded": 31, "failed": 31, "cancelled": 31, "recent": 29}
    for name, days in ended.items():
        _enqueue(dedupe_key=name)
        with session_scope() as s:
            s.execute(
                update(Job)
                .where(Job.dedupe_key == name)
                .values(
                    status="succeeded" if name == "recent" else name,
                    finished_at=utcnow() - timedelta(days=days),
                )
            )
    with session_scope() as s:  # an old job that has not ended is work, not bookkeeping
        queue.enqueue(s, "noop", {}, dedupe_key="waiting", delay_s=3600)
        s.execute(
            update(Job).where(Job.dedupe_key == "waiting").values(created_at=utcnow() - timedelta(days=90))
        )
    schedule_periodic()
    worker.drain()
    with session_scope() as s:
        left = set(s.scalars(select(Job.dedupe_key).where(Job.kind == "noop")))
    assert left == {"recent", "waiting"}


@pytest.mark.parametrize("plan", ["as planned", "nested loop"])
def test_pruning_stops_at_the_batch_size(db, plan):
    """Also with the plan PostgreSQL takes now and then, which runs a subquery again for each row."""
    _enqueue(5)
    with session_scope() as s:
        s.execute(update(Job).values(status="succeeded", finished_at=utcnow() - timedelta(days=40)))
    with session_scope() as s:
        for way in ("hashjoin", "mergejoin", "material", "hashagg", "sort") if plan == "nested loop" else ():
            s.execute(text(f"SET LOCAL enable_{way} = off"))
        assert [queue.prune_finished(s, 30, limit=3) for _ in range(3)] == [3, 2, 0]
