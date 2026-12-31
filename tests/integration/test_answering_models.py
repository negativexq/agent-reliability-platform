"""ADR-0061: the version is the same and another model answers. What answered in a version's tests comes from
runs of an agent that exports its own spans, as in production."""

import secrets
import threading
import uuid
from datetime import timedelta

import httpx
import pytest
from agentrel_api.seed import create_key
from agentrel_cli.client import ApiError
from fastapi import FastAPI, Request
from sqlalchemy import func, select, update

from tests.conftest import api_for
from tests.integration.test_agents_share_a_trace import CALL, REFUND, ROOT, register, send, span
from tests.support.waits import WAIT_S

pytestmark = pytest.mark.integration

ALIAS, OLD, NEW = "house-model", "house-model-0501", "house-model-1120"
HTTP = {
    "type": "http",
    "response_mapping": {"output": "message"},
    "trace": {"source": "ingest", "wait_seconds": 6, "quiet_seconds": 0.3},
}
SCENARIO = """
id: ask-once
name: Ask once
steps: [{user: "Which rooms are free on Monday?"}]
assertions: [{type: output_contains, text: room}]
"""


@pytest.fixture(autouse=True)
def soon(api, monkeypatch):
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "online_eval_settle_s", 0)


def call(trace, asked=None, answered=None, by="rooms", version="1.0.0", parent=None, **more):
    """One call of a model, as OpenTelemetry writes it."""
    names = {"gen_ai.request.model": asked, "gen_ai.response.model": answered, "service.name": by}
    names |= {"service.version": version, "gen_ai.operation.name": "chat", **more}
    s = span(trace, secrets.token_hex(8), parent, "chat", "llm")
    return s | {"attributes": {k: v for k, v in names.items() if v is not None}}


def seen(client, worker, *pairs, **more):
    trace = secrets.token_hex(16)
    r = send(client, [call(trace, *p, **more) for p in pairs])
    assert r.status_code == 202, r.text
    worker.drain()
    return trace


def found(api):
    return [f for f in api.get("/findings")["items"] if f["kind"] == "model_changed"]


def models(api, version):
    items = api.get(f"/agent-versions/{version}/models")["items"]
    return {(m["asked"], m["answered"]): m for m in items}


def run_tests(api, client, worker, version, *pairs, others=()):
    """Runs the version's tests: it answers, and exports these calls into the trace it was given."""
    from agentrel_api.modules.evaluations import service

    app = FastAPI()

    @app.post("/chat")
    async def chat(request: Request) -> dict:
        _, trace, parent, _ = request.headers["traceparent"].split("-")
        spans = [call(trace, *p, parent=parent) for p in pairs]
        spans += [call(trace, *p, parent=parent, by=by) for by, p in others]
        threading.Timer(0.1, send, (client, spans)).start()
        return {"message": "room 4 is free"}

    api.put("/scenarios", {"yaml": SCENARIO})
    slug = f"s-{uuid.uuid4().hex[:6]}"
    suite = api.post("/test-suites", {"slug": slug, "name": slug, "scenario_slugs": ["ask-once"]})
    service.adapter_transport = httpx.ASGITransport(app=app)
    try:
        run = api.post("/evaluation-runs", {"agent_version_id": version, "suite_id": suite["id"]})["id"]
        worker.drain()
    finally:
        service.adapter_transport = None
    (e,) = api.get(f"/evaluation-runs/{run}/executions")
    assert e["status"] == "passed", api.get(f"/scenario-executions/{e['id']}")["error"]
    return e["trace_id"]


@pytest.fixture
def rooms(api):
    return register(api, "rooms", "1.0.0", "2.0.0", **HTTP)


@pytest.fixture
def tried(api, client, worker, rooms):
    """1.0.0, tested while the name pointed to the old model."""
    run_tests(api, client, worker, rooms[0], (ALIAS, OLD))
    return rooms[0]


def test_the_name_points_to_another_model(api, client, worker, tried):
    seen(client, worker, (ALIAS, OLD))
    assert found(api) == []
    trace = seen(client, worker, (ALIAS, NEW))
    (f,) = found(api)
    assert f["title"] == f"{NEW} answers under version 1.0.0, not {OLD}"
    assert (f["severity"], f["agent"]["slug"], f["trace_ids"]) == ("high", "rooms", [trace])
    assert f["monitor"] is None and f["gateway"] is None and f["incident"]
    ev = f["evidence"]
    assert ev["tested"] is True and ev["agent_version"] == "1.0.0"
    (m,) = ev["models"]
    assert (m["asked"], m["answered"], m["new"], m["known"]) == (ALIAS, NEW, "answered", [OLD])
    had = models(api, tried)
    assert {k: v["tested"] for k, v in had.items()} == {(ALIAS, OLD): True, (ALIAS, NEW): False}
    assert had[(ALIAS, NEW)]["trace_id"] == trace


def test_the_same_model_is_told_once_also_after_it_is_resolved(api, client, worker, tried):
    for _ in range(3):
        seen(client, worker, (ALIAS, NEW))
    (f,) = found(api)
    assert f["occurrences"] == 1
    api.post(f"/findings/{f['id']}/resolve", {"note": "meant so"})
    seen(client, worker, (ALIAS, NEW))
    assert [x["status"] for x in found(api)] == ["resolved"]
    seen(client, worker, (ALIAS, "house-model-1201"))
    assert sorted(x["status"] for x in found(api)) == ["open", "resolved"]
    (f,) = [x for x in found(api) if x["status"] == "open"]
    assert f["evidence"]["models"][0]["known"] == [OLD]  # what was seen since is not what was tested


def test_the_agent_asks_for_another_model(api, client, worker, tried):
    seen(client, worker, ("cheap-model", "cheap-model-1"))
    (f,) = found(api)
    assert f["title"] == "Version 1.0.0 asks cheap-model, a model it was not tested with"
    assert (f["evidence"]["models"][0]["new"], f["evidence"]["models"][0]["known"]) == ("asked", [ALIAS])


def test_two_known_models_that_change_places(api, client, worker, rooms):
    """Both were tested; that the big one's name is now answered by the small one was not."""
    run_tests(api, client, worker, rooms[0], ("big", "big-1"), ("small", "small-1"))
    seen(client, worker, ("big", "big-1"), ("small", "small-1"))
    assert found(api) == []
    seen(client, worker, ("big", "small-1"))
    (f,) = found(api)
    assert f["title"] == "small-1 answers under version 1.0.0, not big-1"


def test_a_call_that_failed_changes_no_model(api, client, worker, tried):
    seen(client, worker, (ALIAS, None), **{"error.type": "timeout"})
    assert found(api) == [] and models(api, tried)[(ALIAS, None)]["tested"] is False
    seen(client, worker, (ALIAS, OLD))
    assert found(api) == []


def test_a_library_with_one_name_for_both(api, client, worker, rooms):
    """OpenInference: `llm.model_name` is the model that was used."""

    def one(name):
        return seen(client, worker, (None, None), **{"llm.model_name": name})

    one("model-a")
    one("model-a")
    assert found(api) == []
    one("model-b")
    (f,) = found(api)
    assert f["title"] == "model-b answers under version 1.0.0, not model-a"
    assert f["evidence"]["models"][0]["asked"] == ""


def test_a_version_without_tests_is_compared_with_what_answered_before(api, client, worker, rooms):
    seen(client, worker, (ALIAS, OLD))
    seen(client, worker, ("another", "another-1"))  # nobody said which models are meant
    assert found(api) == []
    seen(client, worker, (ALIAS, NEW))
    (f,) = found(api)
    assert (f["severity"], f["evidence"]["tested"]) == ("medium", False)
    assert f["title"] == f"{NEW} answers under version 1.0.0, not {OLD}"


def test_tests_that_do_not_say_who_answered(api, client, worker, rooms):
    """The test client told the asked name only: what answered is compared with production's own past."""
    run_tests(api, client, worker, rooms[0], (ALIAS, None))
    seen(client, worker, (ALIAS, OLD))
    assert found(api) == []
    seen(client, worker, (ALIAS, NEW))
    (f,) = found(api)
    assert f["evidence"]["models"][0]["known"] == [OLD]


def test_a_new_version_has_its_own_models(api, client, worker, tried, rooms):
    seen(client, worker, (ALIAS, NEW), version="2.0.0")
    assert found(api) == [] and set(models(api, rooms[1])) == {(ALIAS, NEW)}


def test_testing_it_again_makes_it_known(api, client, worker, tried):
    run_tests(api, client, worker, tried, (ALIAS, NEW))
    seen(client, worker, (ALIAS, NEW))
    assert found(api) == []
    assert {m["tested"] for m in models(api, tried).values()} == {True}


def test_the_tests_themselves_are_not_production(api, client, worker, tried):
    assert models(api, tried)[(ALIAS, OLD)]["first_seen_at"] is None
    run_tests(api, client, worker, tried, (ALIAS, NEW))
    assert found(api) == []
    assert all(m["first_seen_at"] is None for m in models(api, tried).values())


def test_a_trace_that_may_be_a_running_tests_waits(api, client, worker, tried):
    """The agent's spans open the trace; whether it is a test shows when the execution takes it over."""
    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.evaluations.models import EvaluationRun, ScenarioExecution
    from agentrel_api.workers.models import Job

    def running(started=None):
        with session_scope() as db:
            db.execute(update(EvaluationRun).values(status="running"))
            db.execute(update(ScenarioExecution).values(status="running", started_at=started or utcnow()))

    running()
    seen(client, worker, (ALIAS, NEW))
    assert found(api) == []
    with session_scope() as db:
        (job,) = db.scalars(select(Job).where(Job.kind == "answering_model.seen", Job.status == "queued"))
        assert timedelta(seconds=20) < job.run_after - utcnow() < timedelta(seconds=40)
    # a test that began after the trace is not where it came from
    running(utcnow() + timedelta(minutes=1))
    with session_scope() as db:
        db.execute(update(Job).where(Job.status == "queued").values(run_after=utcnow()))
    worker.drain()
    assert len(found(api)) == 1


def test_the_version_is_named_by_a_later_batch(api, client, worker, tried):
    trace = secrets.token_hex(16)
    first = call(trace, ALIAS, NEW, by=None, version=None, parent=ROOT)
    assert send(client, [first]).status_code == 202
    worker.drain()
    assert found(api) == []
    assert send(client, [span(trace, ROOT, None, "turn", by="rooms")]).status_code == 202
    worker.drain()
    assert len(found(api)) == 1


@pytest.mark.parametrize("order", ["called first", "caller first", "one batch"])
def test_agents_in_one_trace_keep_their_own_models(api, client, worker, tried, order):
    """The caller asked its own model and the agent it called another: neither has the other's."""
    (food,) = register(api, "food")
    trace = secrets.token_hex(16)
    called = [
        call(trace, "food-model", "food-model-1", by="food", parent=REFUND),
        span(trace, REFUND, CALL, "food-agent", by="food"),
    ]
    caller = [
        call(trace, ALIAS, OLD, parent=ROOT),
        span(trace, CALL, ROOT, "ask_food", "tool", "rooms", **{"tool.name": "ask_food"}),
        span(trace, ROOT, None, "rooms-agent", by="rooms"),
    ]
    batches = {"called first": [called, caller], "caller first": [caller, called]}
    for batch in batches.get(order, [called + caller]):
        assert send(client, batch).status_code == 202
        worker.drain()
    assert found(api) == []
    assert set(models(api, tried)) == {(ALIAS, OLD)}
    assert set(models(api, food)) == {("food-model", "food-model-1")}


def test_the_model_of_an_agent_that_was_called_in_a_test_is_not_the_versions(api, client, worker, rooms):
    register(api, "food")
    run_tests(api, client, worker, rooms[0], (ALIAS, OLD), others=[("food", ("food-model", "food-model-1"))])
    assert set(models(api, rooms[0])) == {(ALIAS, OLD)}
    seen(client, worker, ("food-model", "food-model-1"))
    assert len(found(api)) == 1


def test_an_agent_that_names_an_unknown_version_is_nobodys(api, client, worker, tried):
    register(api, "food")
    trace = secrets.token_hex(16)
    parts = [call(trace, ALIAS, OLD), call(trace, "food-model", "x", by="food", version="dev")]
    assert send(client, parts).status_code == 202
    worker.drain()
    assert found(api) == [] and set(models(api, tried)) == {(ALIAS, OLD)}


def test_two_new_models_at_once_are_one_finding(api, client, worker, tried):
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.monitoring import answering
    from agentrel_api.workers.queue import ClaimedJob

    trace = seen(client, worker, (ALIAS, OLD))
    start = threading.Barrier(4, timeout=WAIT_S)
    errors = []

    def look(name):
        payload = {"version_id": tried, "trace_id": trace, "asked": ALIAS, "answered": name}
        start.wait()
        try:
            answering.handle(ClaimedJob(uuid.uuid4(), answering.JOB_KIND, payload, 1, 3, "w"))
        except Exception as e:
            errors.append(e)

    # two of them are the same one, taken by two workers
    threads = [threading.Thread(target=look, args=(n,)) for n in (NEW, NEW, "house-x", "house-y")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    (f,) = found(api)
    assert f["occurrences"] == 3 and f["title"].startswith("3 other models under version 1.0.0, the latest ")
    assert len({m["answered"] for m in f["evidence"]["models"]}) == 3
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(answering.AnsweringModel)) == 4


def test_names_that_somebody_makes_up_are_not_kept_without_end(api, client, worker, tried, monkeypatch):
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.monitoring import answering
    from agentrel_api.workers.models import Job

    monkeypatch.setattr(answering, "MOST", 5)
    seen(client, worker, *[(ALIAS, f"made-up-{i}") for i in range(9)])
    assert len(models(api, tried)) == 6  # and the tested one
    with session_scope() as db:
        jobs = db.scalar(select(func.count()).select_from(Job).where(Job.kind == answering.JOB_KIND))
    seen(client, worker, *[(ALIAS, f"more-{i}") for i in range(9)])
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Job).where(Job.kind == answering.JOB_KIND)) == jobs


def test_a_name_without_end_is_cut(api, client, worker, tried):
    for _ in range(2):
        seen(client, worker, (ALIAS, "x" * 5000))
    assert (ALIAS, "x" * 200) in models(api, tried) and found(api)[0]["occurrences"] == 1


def test_production_that_does_not_say_what_it_asked(api, client, worker, tried):
    """Tested with one library, run with another: any model of the tests will do."""
    seen(client, worker, (None, NEW))
    seen(client, worker, (None, OLD))
    (f,) = found(api)
    assert f["occurrences"] == 1 and f["evidence"]["models"][0]["known"] == [OLD]


def test_a_later_batch_without_a_name_is_the_traces(api, client, worker, tried):
    trace = secrets.token_hex(16)
    assert send(client, [span(trace, ROOT, None, "turn", by="rooms")]).status_code == 202
    late = call(trace, ALIAS, NEW, by=None, version=None, parent=ROOT)
    assert send(client, [late]).status_code == 202
    worker.drain()
    assert len(found(api)) == 1


def test_when_it_was_last_seen_is_written_once_an_hour(api, client, worker, tried):
    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.monitoring.models import AnsweringModel

    seen(client, worker, (ALIAS, NEW))
    first = models(api, tried)[(ALIAS, NEW)]
    seen(client, worker, (ALIAS, NEW))
    assert models(api, tried)[(ALIAS, NEW)]["last_seen_at"] == first["last_seen_at"]
    with session_scope() as db:
        db.execute(update(AnsweringModel).values(last_seen_at=utcnow() - timedelta(hours=2)))
    seen(client, worker, (ALIAS, NEW))
    again = models(api, tried)[(ALIAS, NEW)]
    assert again["last_seen_at"] >= first["last_seen_at"] and again["first_seen_at"] == first["first_seen_at"]


def test_another_workspace_neither_sees_nor_changes_it(api, client, worker, tried, capsys):
    trace = seen(client, worker, (ALIAS, NEW))
    capsys.readouterr()
    create_key("outsider@other.test", "admin", "other")
    key = capsys.readouterr().out.strip().splitlines()[-1]
    other = api_for(client, key)
    with pytest.raises(ApiError) as e:
        other.get(f"/agent-versions/{tried}/models")
    assert e.value.status == 404
    (theirs,) = register(other, "rooms")  # the same names, and the same trace id
    assert send(client, [call(trace, "their-model", "their-model-1")], key).status_code == 202
    worker.drain()
    assert set(models(other, theirs)) == {("their-model", "their-model-1")} and found(other) == []
    assert set(models(api, tried)) == {(ALIAS, OLD), (ALIAS, NEW)}
    seen(client, worker, (ALIAS, OLD))
    assert set(models(other, theirs)) == {("their-model", "their-model-1")}
    assert models(api, tried)[(ALIAS, OLD)]["first_seen_at"]  # ours is not lost to the one of the same name


def test_the_vercel_sdk_names(api, client, worker, rooms):
    seen(client, worker, (None, None), **{"ai.model.id": ALIAS, "ai.response.model": OLD})
    assert set(models(api, rooms[0])) == {(ALIAS, OLD)}
