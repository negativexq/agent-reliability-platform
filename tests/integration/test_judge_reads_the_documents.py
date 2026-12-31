"""ADR-0074 end to end: an agent that answers out of documents, the platform, its judge, the reviewer and the
calibration all go by the same evidence."""

import json

import httpx
import pytest
from agentrel_cli.client import ApiError

from tests.integration.test_phase2_flows import JUDGE, PROVIDER, _run
from tests.support import handbook_agent
from tests.support.fake_llm import prompt_text

pytestmark = pytest.mark.integration


@pytest.fixture
def handbook(api, worker, fake_llm, monkeypatch):
    from agentrel_api.modules.evaluations import service

    monkeypatch.setattr(service, "adapter_transport", httpx.ASGITransport(app=handbook_agent.app))
    fake_llm.responder = handbook_agent.honest_judge
    api.post("/model-providers", PROVIDER)
    return handbook_agent.register(api)


def _judged(api, worker, suite, version, **judge):
    if judge:
        api.post("/judges", {**JUDGE, **judge})
    run = _run(api, version, suite["id"], agent="handbook")
    worker.drain()
    execution = api.get(f"/evaluation-runs/{run['id']}/executions")[0]
    result = next(
        r
        for r in api.get(f"/scenario-executions/{execution['id']}")["results"]
        if r["evaluator"] == "groundedness"
    )
    return run, execution, result


def test_the_verdict_is_about_the_agent_and_not_about_what_the_judge_missed(api, worker, handbook):
    api.post("/judges", JUDGE)
    wanted = {"1.0.0": "PASS", "1.1.0": "FAIL", "1.2.0": "INCONCLUSIVE", "1.3.0": "INCONCLUSIVE"}
    for version, status in wanted.items():
        _, _, result = _judged(api, worker, handbook, version)
        assert result["status"] == status, (version, result["reason"])
        assert ("handbook" in json.dumps(result["evidence"].get("not_shown", ""))) == (version >= "1.2.0")
    # a judge that keeps its older prompt gives no wrong verdict any more, and says how to move on
    for version in ("1.0.0", "1.1.0"):
        _, _, result = _judged(api, worker, handbook, version, prompt_version="judge-v3")
        assert result["status"] == "INCONCLUSIVE" and "judge-v5" in result["reason"], version


def test_a_pass_with_an_unsupported_statement_names_it_wherever_the_pass_is_read(api, worker, handbook):
    judge = api.post("/judges", JUDGE)
    run, execution, result = _judged(api, worker, handbook, "1.4.0")
    assert result["status"] == "PASS" and handbook_agent.EXTRA in result["reason"]
    [named] = result["evidence"]["unsupported"]
    assert named["statement"] == handbook_agent.EXTRA and named["finding"] == "not_in_evidence"
    judged = api.get(f"/evaluation-runs/{run['id']}")["summary"]["judge_evidence"]
    assert judged["unsupported_statements"] == ["parental-leave#0 groundedness"]

    _, _, wrong = _judged(api, worker, handbook, "1.1.0")
    [named] = wrong["evidence"]["unsupported"]
    assert wrong["status"] == "FAIL" and named["finding"] == "contradicted" and named["verified"]

    # the same answer, labelled by a person: the calibration says what the judge found as well
    cs = api.post("/calibration-sets", {"slug": "leave", "name": "Leave", "criterion": "groundedness"})
    found = {"name": "handbook", "documents": [{"content": handbook_agent.FACT}]}
    talk = "USER: How long?\nAGENT: " + handbook_agent.ANSWERS["partly"]
    row = {"id": "a", "conversation": talk, "human_verdict": "fail", "looked_up": [found]}
    api.post(f"/calibration-sets/{cs['id']}/import", {"format": "json", "content": json.dumps([row])})
    done = api.post("/calibration-runs", {"set_id": cs["id"], "judge_version_id": judge["version"]["id"]})
    worker.drain()
    [item] = api.get(f"/calibration-runs/{done['id']}")["results"]
    assert item["status"] == "PASS"
    assert item["evidence"]["unsupported"][0]["statement"] == handbook_agent.EXTRA


def test_reviewer_and_calibration_go_by_what_the_judge_saw(api, reviewer_api, worker, handbook, fake_llm):
    judge = api.post("/judges", JUDGE)
    run, execution, _ = _judged(api, worker, handbook, "1.0.0")
    seen = prompt_text(fake_llm.requests[-1]["body"])
    assert handbook_agent.FACT in seen

    dry = api.post(
        f"/judges/{api.by_slug('/judges', JUDGE['slug'], 'judge')['id']}/dry-run",
        {"execution_id": execution["id"], "criterion": "groundedness"},
    )
    assert dry["status"] == "PASS" and prompt_text(fake_llm.requests[-1]["body"]) == seen

    api.post(f"/evaluation-runs/{run['id']}/annotation-tasks", {"scope": "semantic"})
    task = api.get("/annotation-tasks", params={"run_id": run["id"]})["items"][0]
    [search] = reviewer_api.get(f"/annotation-tasks/{task['id']}")["material"]["looked_up"]
    assert search["name"] == "handbook" and handbook_agent.FACT in search["documents"][1]["content"]

    api.post(f"/annotation-tasks/{task['id']}/annotations", {"verdict": "pass", "comment": "in HR-7"})
    cs = api.post("/calibration-sets", {"slug": "leave", "name": "Leave", "criterion": "groundedness"})
    api.post(f"/annotation-tasks/{task['id']}/promote", {"calibration_set_id": cs["id"]})
    calibration = {"set_id": cs["id"], "judge_version_id": judge["version"]["id"]}
    done = api.post("/calibration-runs", calibration)
    worker.drain()
    assert prompt_text(fake_llm.requests[-1]["body"]) == seen
    assert api.get(f"/calibration-runs/{done['id']}")["metrics"]["agreement"]["rate"] == 1.0


def test_a_labelled_answer_comes_with_its_documents(api, worker, fake_llm):
    api.post("/model-providers", PROVIDER)
    judge = api.post("/judges", JUDGE)
    fake_llm.responder = handbook_agent.honest_judge
    cs = api.post("/calibration-sets", {"slug": "leave", "name": "Leave", "criterion": "groundedness"})
    answer = {"conversation": "USER: How long?\nAGENT: " + handbook_agent.ANSWERS["handbook"]}

    def item(name, verdict, *searches):
        return {"id": name, **answer, "looked_up": list(searches), "human_verdict": verdict}

    found = {"name": "handbook", "documents": [{"id": 7, "content": handbook_agent.HANDBOOK[1]["text"]}]}
    rows = [
        item("supported", "pass", found),
        item("nothing-found", "fail", {"name": "handbook", "documents": []}),
        item("not-recorded", "fail", {"name": "handbook", "documents": None}),
        {k: v for k, v in item("never-searched", "fail").items() if k != "looked_up"},
    ]
    for wrong in ({"name": "handbook"}, {"documents": [{"txet": "x"}]}, {"documents": [], "step": "web"}):
        with pytest.raises(ApiError) as e:
            content = json.dumps([*rows, item("wrong", "pass", wrong)])
            api.post(f"/calibration-sets/{cs['id']}/import", {"format": "json", "content": content})
        assert e.value.status == 422, wrong
    api.post(f"/calibration-sets/{cs['id']}/import", {"format": "json", "content": json.dumps(rows)})
    kept = {i["external_id"]: i["looked_up"] for i in api.get(f"/calibration-sets/{cs['id']}")["item_list"]}
    assert kept["supported"] == [found] and kept["never-searched"] == []

    done = api.post("/calibration-runs", {"set_id": cs["id"], "judge_version_id": judge["version"]["id"]})
    worker.drain()
    results = {r["external_id"]: r["status"] for r in api.get(f"/calibration-runs/{done['id']}")["results"]}
    assert results == {
        "supported": "PASS",
        "nothing-found": "FAIL",
        "not-recorded": "INCONCLUSIVE",
        "never-searched": "FAIL",
    }
