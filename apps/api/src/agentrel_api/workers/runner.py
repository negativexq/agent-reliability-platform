"""Worker process: `python -m agentrel_api.workers.runner`.

N threads each claim and run one job at a time (bounded concurrency = backpressure). A
heartbeat thread extends leases of in-flight jobs; if this process dies, leases expire and
another worker reclaims the jobs (crash recovery).
"""

import logging
import os
import signal
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from agentrel_api.core.config import check_production, get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.core.logging import configure_logging
from agentrel_api.modules.alerts import service as alerts
from agentrel_api.modules.audit import chain as audit_chain
from agentrel_api.modules.deployments import service as deployments
from agentrel_api.modules.evaluations import service as evaluations
from agentrel_api.modules.gateways import health as gateway_health
from agentrel_api.modules.identity import ending as key_ending
from agentrel_api.modules.identity import throttle
from agentrel_api.modules.judges import service as judges
from agentrel_api.modules.monitoring import answering, honey
from agentrel_api.modules.monitoring import retention as check_retention
from agentrel_api.modules.monitoring import service as monitoring
from agentrel_api.modules.mutations import service as mutations
from agentrel_api.modules.tracing import retention
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

log = logging.getLogger("agentrel.worker")


@dataclass(frozen=True)
class Handler:
    run: Callable[[ClaimedJob], None]
    on_exhausted: Callable[[ClaimedJob, str], None] | None = None


def handle_job_sweep(_: ClaimedJob) -> None:
    """Deletes finished jobs past `job_retention_days`, one transaction per batch, and the counts of failed
    sign-ins whose window is over."""
    days, total = get_settings().job_retention_days, 0
    while True:
        with session_scope() as db:
            n = queue.prune_finished(db, days)
        total += n
        if not n:
            break
    if total:
        log.info("deleted %d finished jobs older than %d days", total, days)
    with session_scope() as db:
        throttle.prune(db)


def handle_resume(_: ClaimedJob) -> None:
    """Runs whose last step failed or never came get it again."""
    with session_scope() as db:
        n = evaluations.resume_stuck(db) + mutations.resume_stuck(db)
    if n:
        log.warning("resumed %d runs that nothing was finishing", n)


HANDLERS: dict[str, Handler] = {
    "evaluation_run.start": Handler(evaluations.handle_start, evaluations.on_start_exhausted),
    "scenario_execution.run": Handler(evaluations.handle_execute, evaluations.on_execute_exhausted),
    "evaluation_run.finalize": Handler(evaluations.handle_finalize, evaluations.on_finalize_exhausted),
    "calibration_run.execute": Handler(judges.handle_calibration_run, judges.on_calibration_exhausted),
    "mutation_run.trace": Handler(mutations.handle_trace, mutations.on_trace_exhausted),
    "mutation_run.collect": Handler(mutations.handle_collect, mutations.on_collect_exhausted),
    "deployment.execute": Handler(deployments.handle_execute, deployments.on_execute_exhausted),
    "deployment.health": Handler(deployments.handle_health, deployments.on_health_exhausted),
    "online_evaluation.trace": Handler(monitoring.handle_trace, monitoring.on_trace_exhausted),
    monitoring.COMPARE_KIND: Handler(monitoring.handle_compare),
    honey.JOB_KIND: Handler(honey.handle),
    answering.JOB_KIND: Handler(answering.handle),
    "alert.deliver": Handler(alerts.handle_deliver, alerts.on_deliver_exhausted),
    "retention.sweep": Handler(retention.handle_sweep),
    check_retention.JOB_KIND: Handler(check_retention.handle_sweep),
    "gateway.sweep": Handler(gateway_health.handle_sweep),
    key_ending.JOB_KIND: Handler(key_ending.handle_sweep),
    "jobs.sweep": Handler(handle_job_sweep),
    "runs.resume": Handler(handle_resume),
    "audit.checkpoint": Handler(lambda job: audit_chain.sweep()),
}
SCHEDULE_EVERY_S = 300


def schedule_periodic(now: datetime | None = None) -> None:
    """Queues the periodic jobs. Once per hour: the retention and finished-job sweeps, the audit
    log's checkpoint and the keys that end soon. Once per five minutes: the tool gateways' chain
    sweep, runs that nothing finishes, and the health of what is deployed. Every worker calls this;
    the dedupe keys make one job of each period however many workers there are."""
    at = now or utcnow()
    with session_scope() as db:
        queue.enqueue(db, "retention.sweep", {}, dedupe_key=f"retention.sweep:{at:%Y-%m-%dT%H}")
        queue.enqueue(
            db, check_retention.JOB_KIND, {}, dedupe_key=f"{check_retention.JOB_KIND}:{at:%Y-%m-%dT%H}"
        )
        queue.enqueue(db, key_ending.JOB_KIND, {}, dedupe_key=f"{key_ending.JOB_KIND}:{at:%Y-%m-%dT%H}")
        queue.enqueue(db, "jobs.sweep", {}, dedupe_key=f"jobs.sweep:{at:%Y-%m-%dT%H}")
        queue.enqueue(db, "audit.checkpoint", {}, dedupe_key=f"audit.checkpoint:{at:%Y-%m-%dT%H}")
        queue.enqueue(db, "runs.resume", {}, dedupe_key=f"runs.resume:{int(at.timestamp() // 300)}")
        gateway_health.schedule(db, at)
        deployments.schedule_health(db, at)


class Worker:
    def __init__(self, concurrency: int | None = None, worker_id: str | None = None):
        s = get_settings()
        self.concurrency = concurrency or s.worker_concurrency
        self.lease = s.job_lease_seconds
        self.poll = s.worker_poll_interval_s
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
        self.stop_event = threading.Event()
        self._active: dict[str, ClaimedJob] = {}
        self._lock = threading.Lock()
        self.processed = 0

    def run_once(self, slot: str = "0") -> bool:
        """Claims and processes a single job. Returns False when the queue is empty."""
        self._reap()
        with session_scope() as db:
            job = queue.claim(db, f"{self.worker_id}/{slot}", self.lease)
        if job is None:
            return False
        with self._lock:
            self._active[str(job.id)] = job
        extra = {"job_id": str(job.id), "worker": job.worker_id}
        handler = HANDLERS.get(job.kind)
        try:
            if handler is None:
                raise RuntimeError(f"no handler for job kind '{job.kind}'")
            handler.run(job)
            with session_scope() as db:
                if not queue.complete(db, job):
                    log.warning("job completion fenced out (lease lost)", extra=extra)
        except queue.Deferred as wait:
            with session_scope() as db:
                queue.defer(db, job, str(wait), wait.delay_s)
            log.debug("job deferred: %s", wait, extra=extra)
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the job
            log.exception("job failed: %s", job.kind, extra=extra)
            error = queue.describe(exc)
            if handler and job.attempt < job.max_attempts:
                with session_scope() as db:
                    queue.fail(db, job, error)
            else:
                self._exhaust(job, error)
        finally:
            with self._lock:
                self._active.pop(str(job.id), None)
            self.processed += 1
        return True

    def _exhaust(self, job: ClaimedJob, error: str) -> None:
        """Tells what the job was about that it will not be done, then ends the job. In this order: if
        the first fails or the process dies between them, another worker finds the job and does both."""
        handler = HANDLERS.get(job.kind)
        with session_scope() as db:
            if not queue.holds(db, job):
                return
            last = queue.too_old(db, job)
        if handler and handler.on_exhausted:
            try:
                handler.on_exhausted(job, error)
            except Exception:  # noqa: BLE001 - one handler must not stop the worker
                log.exception("exhaustion handler failed: %s", job.kind, extra={"job_id": str(job.id)})
                if not last:
                    return
        with session_scope() as db:
            queue.fail(db, job, error, retryable=False)

    def _reap(self) -> None:
        """Ends jobs lost on their last attempt and runs their exhaustion handlers."""
        with session_scope() as db:
            lost = queue.take_exhausted(db, f"{self.worker_id}/reaper", self.lease)
        for job in lost:
            error = f"the worker was lost on attempt {job.attempt} of {job.max_attempts} (lease expired)"
            log.error("job exhausted: %s", job.kind, extra={"job_id": str(job.id)})
            self._exhaust(job, error)

    def drain(self, timeout_s: float = 60) -> None:
        """Processes jobs until the queue is idle (tests and `make demo`)."""
        deadline = time.monotonic() + timeout_s
        idle_rounds = 0
        while time.monotonic() < deadline:
            if self.run_once():
                idle_rounds = 0
            else:
                idle_rounds += 1
                if idle_rounds >= 3:
                    return
                time.sleep(0.05)
        raise TimeoutError("queue did not drain in time")

    def _loop(self, slot: str) -> None:
        while not self.stop_event.is_set():
            try:
                if not self.run_once(slot):
                    self.stop_event.wait(self.poll)
            except Exception:  # noqa: BLE001 - e.g. database temporarily unavailable
                log.exception("worker loop error; backing off")
                self.stop_event.wait(min(10, self.poll * 10))

    def _heartbeat(self) -> None:
        while not self.stop_event.wait(self.lease / 3):
            with self._lock:
                jobs = list(self._active.values())
            try:
                with session_scope() as db:
                    queue.heartbeat(db, jobs, self.lease)
            except Exception:  # noqa: BLE001
                log.exception("heartbeat failed")

    def _scheduler(self) -> None:
        while True:
            try:
                schedule_periodic()
            except Exception:  # noqa: BLE001 - e.g. database temporarily unavailable
                log.exception("scheduling periodic jobs failed")
            if self.stop_event.wait(SCHEDULE_EVERY_S):
                return

    def serve(self) -> None:
        threads = [
            threading.Thread(target=self._loop, args=(str(i),), daemon=True) for i in range(self.concurrency)
        ]
        threads.append(threading.Thread(target=self._heartbeat, daemon=True))
        threads.append(threading.Thread(target=self._scheduler, daemon=True))
        for t in threads:
            t.start()
        log.info("worker started", extra={"worker": self.worker_id})
        while not self.stop_event.is_set():
            self.stop_event.wait(1)
        for t in threads:
            t.join(timeout=30)
        log.info("worker stopped", extra={"worker": self.worker_id})


def main() -> None:
    check_production(get_settings())
    configure_logging(get_settings().log_level)
    worker = Worker()
    signal.signal(signal.SIGTERM, lambda *_: worker.stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: worker.stop_event.set())
    worker.serve()


if __name__ == "__main__":
    main()
