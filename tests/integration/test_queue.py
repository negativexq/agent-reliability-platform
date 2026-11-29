"""Durable job queue against real PostgreSQL: claiming, leases, fencing, retries."""

import threading
from datetime import timedelta

import pytest
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.workers import queue
from agentrel_api.workers.models import Job
from sqlalchemy import select, update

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
