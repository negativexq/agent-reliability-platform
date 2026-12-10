"""Execution slots (ADR-0023): an agent whose sandbox cannot be split per session declares
`adapter_config.concurrency`, and no more than `limit` executions talk to it at once, across
worker threads, while waiting for a slot never uses up a job attempt."""

import threading
import time
import uuid

import httpx
import pytest
from fastapi import FastAPI

pytestmark = pytest.mark.integration


def test_a_slot_is_exclusive_per_group_and_freed_on_exit(db):
    from agentrel_api.modules.integrations.concurrency import execution_slot
    from agentrel_api.workers.queue import Deferred

    ws, agent_a, agent_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    one = {"concurrency": {"limit": 1}}
    with execution_slot(ws, agent_a, one) as slot:
        assert slot == 0
        with pytest.raises(Deferred, match="1 execution slot"), execution_slot(ws, agent_a, one):
            pass
        with execution_slot(ws, agent_b, one) as other:  # another agent: its own slots
            assert other == 0
        with execution_slot(uuid.uuid4(), agent_a, one) as other:  # another workspace
            assert other == 0
    with execution_slot(ws, agent_a, one) as slot:  # released on exit
        assert slot == 0

    shared = {"concurrency": {"limit": 1, "group": "one-database"}}
    # a named group spans agents
    with execution_slot(ws, agent_a, shared), pytest.raises(Deferred), execution_slot(ws, agent_b, shared):
        pass

    two = {"concurrency": {"limit": 2}}
    with execution_slot(ws, agent_a, two) as s0, execution_slot(ws, agent_a, two) as s1:
        assert {s0, s1} == {0, 1}
        with pytest.raises(Deferred), execution_slot(ws, agent_a, two):
            pass

    with execution_slot(ws, agent_a, {}) as slot:  # no limit declared
        assert slot is None


def test_a_slot_is_freed_when_the_block_fails(db):
    from agentrel_api.modules.integrations.concurrency import execution_slot

    ws, agent = uuid.uuid4(), uuid.uuid4()
    cfg = {"concurrency": {"limit": 1}}
    with pytest.raises(RuntimeError), execution_slot(ws, agent, cfg):
        raise RuntimeError("agent crashed")
    with execution_slot(ws, agent, cfg) as slot:
        assert slot == 0


def test_a_deferred_job_goes_back_without_using_an_attempt(db):
    from agentrel_api.core.db import session_scope
    from agentrel_api.workers import queue
    from agentrel_api.workers.models import Job

    with session_scope() as s:
        queue.enqueue(s, "noop", {}, max_attempts=1)
    with session_scope() as s:
        job = queue.claim(s, "w", 30)
    assert job is not None and job.attempt == 1
    with session_scope() as s:
        assert queue.defer(s, job, "no slot", 5)
        assert not queue.defer(s, job, "no slot", 5)  # fenced: no longer held
    with session_scope() as s:
        row = s.get(Job, job.id)
        assert row is not None
        assert (row.status, row.attempts, row.locked_by) == ("queued", 0, None)
        assert row.last_error == "deferred: no slot"
        assert queue.claim(s, "w", 30) is None  # not due for 5 seconds


SCENARIO = """
id: one-sandbox
name: Each execution answers
category: functional
steps:
  - user: "hello"
assertions:
  - {type: output_contains, text: done}
execution: {repeat: 4, timeout_seconds: 30}
"""


def _agent_app(state: dict) -> FastAPI:
    app = FastAPI()
    lock = threading.Lock()

    @app.post("/invoke")
    def invoke() -> dict:
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.15)
        with lock:
            state["now"] -= 1
        return {"output": "done"}

    return app


@pytest.mark.parametrize("limit", [1, 2])
def test_a_run_never_exceeds_the_agents_limit(api, limit):
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.evaluations import service
    from agentrel_api.workers.models import Job
    from agentrel_api.workers.runner import Worker

    state = {"now": 0, "peak": 0}
    service.adapter_transport = httpx.ASGITransport(app=_agent_app(state))
    try:
        agent = api.post(
            "/agents",
            {
                "slug": "one-sandbox",
                "name": "One sandbox",
                "risk_level": "low",
                "agent_type": "conversational",
            },
        )
        av = api.post(
            f"/agents/{agent['id']}/versions",
            {
                "version": "1.0.0",
                "adapter_config": {
                    "type": "http",
                    "endpoint": "http://localhost:9/invoke",
                    "response_mapping": {"output": "output"},
                    "concurrency": {"limit": limit},
                },
            },
        )
        api.put("/scenarios", {"yaml": SCENARIO})
        suite = api.post("/test-suites", {"slug": "slots", "name": "s", "scenario_slugs": ["one-sandbox"]})
        run = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite["id"]})

        w = Worker(concurrency=4, worker_id="slots")
        w.poll = 0.02
        threads = [threading.Thread(target=w._loop, args=(str(i),), daemon=True) for i in range(4)]
        for t in threads:
            t.start()
        deadline = time.monotonic() + 30
        while api.get(f"/evaluation-runs/{run['id']}")["status"] not in ("completed", "failed"):
            assert time.monotonic() < deadline, "run did not finish"
            time.sleep(0.05)
        w.stop_event.set()
        for t in threads:
            t.join(5)
    finally:
        service.adapter_transport = None

    executions = api.get(f"/evaluation-runs/{run['id']}/executions")
    assert [e["status"] for e in executions] == ["passed"] * 4
    assert 1 <= state["peak"] <= limit
    with session_scope() as s:
        attempts = [j.attempts for j in s.query(Job).filter(Job.kind == "scenario_execution.run")]
    assert attempts == [1] * 4  # waiting for a slot used no attempt


def _version(api, agent_id: str, version: str, limit: int, group: str | None = None):
    concurrency = {"limit": limit} | ({"group": group} if group else {})
    return api.post(
        f"/agents/{agent_id}/versions",
        {
            "version": version,
            "adapter_config": {
                "type": "http",
                "endpoint": "http://localhost:9/invoke",
                "response_mapping": {"output": "output"},
                "concurrency": concurrency,
            },
        },
    )


def test_a_group_has_one_limit(api):
    """Versions in a group share one sandbox: a version that declares a larger limit would take
    a slot the versions with the smaller one count on being free."""
    from agentrel_cli.client import ApiError

    agent = api.post(
        "/agents", {"slug": "one-db", "name": "One DB", "risk_level": "low", "agent_type": "conversational"}
    )
    _version(api, agent["id"], "1.0.0", 1)
    with pytest.raises(ApiError) as exc:
        _version(api, agent["id"], "1.1.0", 2)
    assert exc.value.status == 422 and "already has limit 1 (1.0.0)" in str(exc.value.body)
    _version(api, agent["id"], "1.1.0", 1)  # the same limit is fine
    _version(api, agent["id"], "2.0.0", 2, group="new-database")  # a new sandbox, a new group


def test_a_slot_honours_the_strictest_limit_of_its_group(api):
    """A version registered before the check (a larger limit than its group's) still gets no more
    slots than the strictest version allows."""
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.integrations.concurrency import execution_slot
    from agentrel_api.workers.queue import Deferred
    from sqlalchemy import text

    agent = api.post(
        "/agents",
        {"slug": "legacy-db", "name": "Legacy", "risk_level": "low", "agent_type": "conversational"},
    )
    _version(api, agent["id"], "1.0.0", 1)
    with session_scope() as db:
        ws = db.execute(text("SELECT workspace_id FROM agents WHERE id = :a"), {"a": agent["id"]}).scalar()
    legacy = {"concurrency": {"limit": 3}}  # as an older version of the same agent declared it
    with execution_slot(ws, agent["id"], legacy) as slot:
        assert slot == 0
        with pytest.raises(Deferred, match="all 1 execution slot"), execution_slot(ws, agent["id"], legacy):
            pass
