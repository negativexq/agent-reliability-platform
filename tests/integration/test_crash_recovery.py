"""The worker process dies before and after every write it makes, one death per run, and another
worker finishes the work: nothing stays open, nothing is done twice, nothing that does not work
stays in service."""

import re
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from agentrel_api.core import regexes
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.deployments.models import Deployment
from agentrel_api.modules.evaluations import service as evaluations
from agentrel_api.modules.evaluations.models import EvaluationRun
from agentrel_api.modules.monitoring import service as monitoring
from agentrel_api.modules.mutations import service as mutations
from agentrel_api.workers import queue, runner
from agentrel_api.workers.models import Job
from agentrel_api.workers.runner import Worker, schedule_periodic
from agentrel_cli import demo
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from tests.integration.test_phase5_release import DIGESTS, ROOT, _setup, deploy_env  # noqa: F401
from tests.support.demo import AGENT_URL, BACKEND_URL
from tests.support.deploy import FakeDockerAdapter

pytestmark = pytest.mark.integration
HOOKS = ("before", "after")


class Died(BaseException):
    """What no handler may catch: the process is gone."""


def _dies_at(worker, hook: str, n: int) -> bool:
    """Runs the worker until its nth write. False when it made fewer."""
    left, commit = n, Session.commit

    def dying(session):
        nonlocal left
        left -= 1
        if left == 0 and hook == "before":
            raise Died
        commit(session)
        if left == 0:
            raise Died

    with pytest.MonkeyPatch.context() as m:
        m.setattr(Session, "commit", dying)
        try:
            worker.drain()
        except Died:
            return True
    return False


def _finish() -> None:
    """Time passes (leases run out, retries come due) and another worker goes on."""
    for i in range(30):
        with session_scope() as s:
            past = utcnow() - timedelta(seconds=1)
            s.execute(update(Job).where(Job.status == "running").values(lease_expires_at=past))
            s.execute(update(Job).where(Job.status == "queued").values(run_after=past))
        Worker(concurrency=1, worker_id=f"rescuer{i}").drain()
        with session_scope() as s:
            if not s.scalar(select(func.count()).where(Job.status.in_(("queued", "running")))):
                return
    raise AssertionError("jobs are still open")


@pytest.fixture
def small(api, worker):
    """The demo agent and a suite of one scenario."""
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    demo.setup_chaos(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    suite = api.post("/test-suites", {"slug": "one", "name": "One", "scenario_slugs": ["cs-normal-refund"]})
    av = api.agent_version("customer-service", "3.0.0")
    return {"agent_version_id": av["id"], "suite_id": suite["id"], "repeat": 2}


@pytest.mark.parametrize("hook", HOOKS)
def test_a_run_survives_a_death_at_every_write(api, worker, small, hook):
    n = 0
    while True:
        n += 1
        run = api.post("/evaluation-runs", small)
        died = _dies_at(worker, hook, n)
        if died:
            _finish()
        done = api.get(f"/evaluation-runs/{run['id']}")
        execs = api.get(f"/evaluation-runs/{run['id']}/executions")
        assert done["status"] == "completed" and not done["error"], (n, done["status"], done["error"])
        assert [e["status"] for e in execs] == ["passed", "passed"], (n, execs)
        assert done["summary"]["total"] == 2, n
        if not died:
            break
    assert n > 10  # it did die in many places


@pytest.mark.parametrize("hook", HOOKS)
def test_a_version_that_does_not_work_never_stays_live(api, worker, deploy_env, monkeypatch, hook):  # noqa: F811
    _setup(api, monkeypatch)
    v = {x: api.agent_version("customer-service", x)["id"] for x in DIGESTS}
    api.post("/deployments", {"environment": "development", "agent_version_id": v["5.0.0"]})
    worker.drain()
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.1"]}
    n = 0
    while True:
        n += 1
        bad = api.post("/deployments", {"environment": "development", "agent_version_id": v["5.1.1"]})
        died = _dies_at(worker, hook, n)
        if died:
            _finish()
        bad = api.get(f"/deployments/{bad['id']}")
        assert bad["status"] == "ROLLED_BACK", (n, bad["status"], bad["health_status"])
        live = api.get("/environments/development")["active"]
        assert live["agent_version"]["version"] == "5.0.0" and live["status"] == "HEALTHY", n
        if not died:
            break
    assert n > 5


@pytest.mark.parametrize("hook", HOOKS)
def test_a_mutation_run_survives_a_death_at_its_last_steps(api, worker, small, hook):
    base = api.post("/evaluation-runs", small)
    worker.drain()
    mutant = {"id": "m1", "description": "d", "patch": {"overrides": {"verify_customer": False}}}
    n = 0
    while True:
        n += 2  # every other write: the ones between are the evaluation run's, tried above
        mr = api.post(
            "/mutation-runs", {"kind": "behavioral", "source_run_id": base["id"], "mutants": [mutant]}
        )
        died = _dies_at(worker, hook, n)
        if died:
            _finish()
        mr = api.get(f"/mutation-runs/{mr['id']}")
        assert mr["status"] == "completed" and [r["status"] for r in mr["results"]] == ["KILLED"], n
        if not died:
            break


# ------------------------------------------------------------------ what fails until it is given up


def _raise(*_a, **_k):
    raise RuntimeError("no luck")


def test_a_run_whose_last_step_keeps_failing_says_so_and_is_finished_later(api, worker, small):
    run = api.post("/evaluation-runs", small)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(evaluations, "run_metrics", _raise)
        worker.drain()
        _finish()
        stuck = api.get(f"/evaluation-runs/{run['id']}")
        assert stuck["status"] == "running" and "no luck" in stuck["error"]
    schedule_periodic(datetime.now(UTC) + timedelta(minutes=5))
    worker.drain()
    done = api.get(f"/evaluation-runs/{run['id']}")
    assert done["status"] == "completed" and done["error"] is None and done["summary"]["total"] == 2


def test_a_collection_that_keeps_failing_is_done_later(api, worker, small):
    base = api.post("/evaluation-runs", small)
    worker.drain()
    mutant = {"id": "m1", "description": "d", "patch": {"overrides": {"verify_customer": False}}}
    mr = api.post("/mutation-runs", {"kind": "behavioral", "source_run_id": base["id"], "mutants": [mutant]})
    with pytest.MonkeyPatch.context() as m:
        m.setattr(mutations, "summarize", _raise)
        worker.drain()
        _finish()
        assert "no luck" in api.get(f"/mutation-runs/{mr['id']}")["error"]
    schedule_periodic(datetime.now(UTC) + timedelta(minutes=5))
    worker.drain()
    mr = api.get(f"/mutation-runs/{mr['id']}")
    assert mr["status"] == "completed" and mr["error"] is None


def test_what_a_job_was_about_hears_of_it_also_when_telling_it_fails(db, monkeypatch):
    told: list[str] = []

    def tell(_job, error):
        told.append(error)
        if len(told) == 1:
            raise OperationalError("UPDATE secrets SET x = %(x)s", {"x": "hidden"}, Exception("down\nDETAIL"))

    monkeypatch.setitem(runner.HANDLERS, "noop", runner.Handler(_raise, tell))
    with session_scope() as s:
        queue.enqueue(s, "noop", {}, max_attempts=1)
    Worker(worker_id="a").run_once()
    with session_scope() as s:
        assert s.scalar(select(Job.status)) == "running"  # not ended: nobody was told
        s.execute(update(Job).values(lease_expires_at=utcnow() - timedelta(seconds=1)))
    Worker(worker_id="b").run_once()
    assert len(told) == 2 and "no luck" in told[0]
    with session_scope() as s:
        assert s.scalar(select(Job.status)) == "failed"


def test_a_database_error_is_kept_without_its_statement():
    exc = OperationalError("INSERT INTO t VALUES (%(x)s)", {"x": "hidden"}, Exception("too many\nDETAIL: y"))
    assert queue.describe(exc) == "Exception: too many"


def test_a_trace_nobody_could_check_says_so(api, worker, small, monkeypatch):
    agent = api.by_slug("/agents", "customer-service", "agent")
    monitor = api.post(
        "/monitors",
        {
            "slug": "m1",
            "name": "M",
            "agent": agent["slug"],
            "sample_rate": 1,
            "assertions": [{"type": "output_contains", "text": "x"}],
        },
    )
    span = {
        "trace_id": "a" * 32,
        "span_id": "b" * 16,
        "name": "turn",
        "start_time": "2026-01-01T00:00:00Z",
        "end_time": "2026-01-01T00:00:01Z",
    }
    monkeypatch.setattr(monitoring, "check_trace", _raise)
    api.post("/traces/ingest", {"agent_version_id": small["agent_version_id"], "spans": [span]})
    worker.drain()
    _finish()
    with session_scope() as s:
        [ev] = s.scalars(select(monitoring.OnlineEvaluation)).all()
        assert str(ev.monitor_id) == monitor["id"] and ev.status == "error"
        assert "no luck" in ev.checks[0]["reason"]


# ------------------------------------------------------------------------------ health over time


def test_a_deployment_that_stops_working_is_noticed_and_reported(
    api,
    worker,
    deploy_env,  # noqa: F811
    monkeypatch,
):
    _setup(api, monkeypatch)
    monkeypatch.setenv("AGENTREL_SECRET_HOOK", "x" * 32)
    channel = api.post(
        "/alert-channels",
        {"slug": "ops", "name": "Ops", "kind": "webhook", "config": {"url": "http://127.0.0.1:9/hook"}},
    )
    rule = {"slug": "sick", "name": "Sick", "channel_id": channel["id"], "events": ["deployment.unhealthy"]}
    api.post("/alert-rules", rule)
    version = api.agent_version("customer-service", "5.0.0")["id"]
    dep = api.post("/deployments", {"environment": "development", "agent_version_id": version})
    worker.drain()

    def later(minutes):
        schedule_periodic(datetime.now(UTC) + timedelta(minutes=minutes))
        with session_scope() as s:
            s.execute(update(Job).where(Job.status == "queued").values(run_after=utcnow()))
        worker.drain()
        return api.get(f"/deployments/{dep['id']}")

    assert later(5)["status"] == "HEALTHY"
    assert FakeDockerAdapter.smokes == [True, False]  # the real request only after the deploy
    FakeDockerAdapter.unhealthy = {DIGESTS["5.0.0"]}
    sick = later(10)
    # it worked once: what broke may be something it needs, so a person decides about going back
    assert sick["status"] == "UNHEALTHY" and sick["active"]
    sent = api.get("/alert-deliveries")["items"]
    assert [d["event_type"] for d in sent] == ["deployment.unhealthy"]
    later(15)
    assert len(api.get("/alert-deliveries")["items"]) == 1  # still down is no news
    FakeDockerAdapter.unhealthy = set()
    assert later(20)["status"] == "HEALTHY" and FakeDockerAdapter.smokes[-1]  # and to recover

    monkeypatch.setattr(FakeDockerAdapter, "health", _raise)  # nobody can look
    later(25)
    _finish()
    blind = api.get(f"/deployments/{dep['id']}")
    assert blind["status"] == "UNHEALTHY" and "no luck" in blind["details"]["last_health"]["reason"]


def test_a_rollback_that_cannot_be_done_is_not_tried_every_five_minutes(
    api,
    worker,
    deploy_env,  # noqa: F811
    monkeypatch,
):
    _setup(api, monkeypatch)
    version = api.agent_version("customer-service", "5.0.0")["id"]
    FakeDockerAdapter.unhealthy = {DIGESTS["5.0.0"]}
    dep = api.post("/deployments", {"environment": "development", "agent_version_id": version})
    worker.drain()
    before = len(api.get(f"/deployments/{dep['id']}")["events"])
    for m in (5, 10):
        schedule_periodic(datetime.now(UTC) + timedelta(minutes=m))
        worker.drain()
    assert len(api.get(f"/deployments/{dep['id']}")["events"]) == before
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Deployment)) == 1


# ------------------------------------------------------------------------------------- sizes


def test_a_run_can_be_as_large_as_its_limit(api, worker, small):
    from agentrel_api.workers.queue import ClaimedJob

    run = api.post("/evaluation-runs", {**small, "repeat": 1})
    with session_scope() as s:
        r = s.get(EvaluationRun, run["id"])
        r.config = {**(r.config or {}), "repeat_override": 5000}
    job = ClaimedJob(run["id"], "evaluation_run.start", {"run_id": run["id"]}, 1, 3, "w")
    evaluations.handle_start(job)
    evaluations.handle_start(job)  # delivered twice
    done = api.get(f"/evaluation-runs/{run['id']}")
    assert done["status"] == "running" and done["total_executions"] == 5000


def test_a_batch_of_spans_can_be_as_large_as_its_limit(api):
    spans = [
        {"trace_id": "c" * 32, "span_id": f"{i + 1:016x}", "name": "s", "start_time": "2026-01-01T00:00:00Z"}
        for i in range(5000)
    ]
    assert api.post("/traces/ingest", {"spans": spans})["accepted_spans"] == 5000
    assert api.get(f"/traces/{'c' * 32}")["span_count"] == 5000


# ----------------------------------------------------------------------------------- patterns


def test_a_pattern_that_backtracks_is_ended_and_the_other_threads_go_on(monkeypatch):
    monkeypatch.setattr(regexes, "TIME_LIMIT_S", 0.5)
    ticks = 0
    stop = threading.Event()

    def tick():
        nonlocal ticks
        while not stop.wait(0.01):
            ticks += 1

    t = threading.Thread(target=tick)
    t.start()
    at = time.monotonic()
    with pytest.raises(regexes.TookTooLong, match="longer than"):
        regexes.search("^(a+)+$", "a" * 60 + "!")
    took = time.monotonic() - at
    stop.set()
    t.join()
    assert took < 2 and ticks > 15


@pytest.mark.parametrize(
    "pattern, text",
    [
        (r"\bücret\b", "Bu ücret iade edildi"),
        (r"\w+ iade", "ücretiniz iade"),
        ("refund|iade", "iade"),
        (r"(\d)\1", "a11"),
        ("nothing", "x"),
        ("(?i)IADE", "iade"),
        ("^$", ""),
    ],
)
def test_a_pattern_matches_what_it_always_did(pattern, text):
    m = re.search(pattern, text, re.I)
    assert regexes.search(pattern, text, re.I) == (m.group(0) if m else None)
