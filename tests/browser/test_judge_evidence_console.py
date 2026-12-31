"""ADR-0074 in the console: the reviewer sees the documents a judge was shown, a result says what was not
shown, and a judge on an older prompt can be moved to the current one."""

import json
import re

import httpx
from playwright.sync_api import expect

from tests.browser.test_judges_alerts_sessions import _phone, shot
from tests.integration.test_phase2_flows import JUDGE, PROVIDER, _run
from tests.support import handbook_agent


def test_what_the_agent_looked_up_is_there_for_the_reviewer(admin_page, api, worker, fake_llm, monkeypatch):
    from agentrel_api.modules.evaluations import service

    monkeypatch.setattr(service, "adapter_transport", httpx.ASGITransport(app=handbook_agent.app))
    fake_llm.responder = handbook_agent.honest_judge
    api.post("/model-providers", PROVIDER)
    api.post("/judges", {**JUDGE, "prompt_version": "judge-v3"})
    suite = handbook_agent.register(api)
    page, tasks = admin_page, {}
    for version in ("1.0.0", "1.2.0"):
        run = _run(api, version, suite["id"], agent="handbook")
        worker.drain()
        api.post(f"/evaluation-runs/{run['id']}/annotation-tasks", {"scope": "semantic"})
        tasks[version] = api.get("/annotation-tasks", params={"run_id": run["id"]})["items"][0]["id"]

    page.goto(f"/review/{tasks['1.0.0']}")
    expect(page.get_by_text("What the agent looked up (agent-reported)")).to_be_visible()
    expect(page.get_by_text("searched for “parental leave”")).to_be_visible()
    whole = page.get_by_text(re.compile(r"New parents may take 18 weeks of leave\.$"))
    expect(whole).to_be_hidden()  # a long document opens on a click
    page.get_by_text(re.compile("^Tell your manager early")).first.click()
    expect(whole).to_be_visible()
    expect(page.get_by_text("the documents it looked up")).to_be_visible()  # the question names them too
    whole.scroll_into_view_if_needed()
    shot(page, "review-documents")
    _phone(page, "review-documents-phone")
    page.goto(f"/review/{tasks['1.2.0']}")
    expect(page.get_by_text("The trace names it and does not say what is in it.")).to_have_count(2)
    shot(page, "review-documents-not-recorded")

    # the older prompt gave no verdict and says so; the judge's page shows the way to the current one
    execution = api.get(f"/evaluation-runs/{run['id']}/executions")[0]
    page.goto(f"/runs/{run['id']}?execution={execution['id']}")
    expect(page.get_by_text("save the judge with judge-v4").first).to_be_visible()
    page.wait_for_timeout(500)  # the sheet slides in
    shot(page, "result-not-shown")
    page.goto(f"/judges/{api.by_slug('/judges', JUDGE['slug'], 'judge')['id']}")
    expect(page.get_by_text("An older prompt: it does not show the judge the documents")).to_be_visible()
    shot(page, "judge-older-prompt")
    page.get_by_role("button", name="New version").click()
    dialog = page.get_by_role("dialog", name=re.compile("New version of"))
    move = dialog.get_by_label("Move to the current prompt, judge-v4")
    expect(move).not_to_be_checked()  # it ends the judge's calibrations, so a person chooses it
    move.check()
    move.scroll_into_view_if_needed()
    shot(page, "judge-move-to-current")
    dialog.get_by_role("button", name=re.compile("^(Save|Create)")).click()
    expect(page.get_by_text("Judge version saved")).to_be_visible()
    latest = api.by_slug("/judges", JUDGE["slug"], "judge")["latest"]
    assert latest["version"] == 2 and latest["definition"]["prompt_version"] == "judge-v4"
    page.reload()
    expect(page.get_by_text("judge-v4 / rubric 1")).to_be_visible()
    expect(page.get_by_text("An older prompt:")).to_have_count(0)


def test_a_labelled_answer_shows_its_searches(admin_page, api, fake_llm):
    api.post("/model-providers", PROVIDER)
    cs = api.post("/calibration-sets", {"slug": "leave", "name": "Leave", "criterion": "groundedness"})
    found = {"name": "handbook", "documents": [{"id": "HR-7", "content": handbook_agent.FACT}]}
    row = {"id": "a", "conversation": "USER: x\nAGENT: y", "human_verdict": "pass", "looked_up": [found]}
    api.post(f"/calibration-sets/{cs['id']}/import", {"format": "json", "content": json.dumps([row])})
    page = admin_page
    page.goto(f"/calibration/{cs['id']}")
    expect(page.get_by_text("1 search", exact=True)).to_be_visible()
    page.get_by_role("button", name="Import labels").click()
    expect(page.get_by_role("dialog").get_by_text("looked_up")).to_be_visible()
    shot(page, "calibration-searches")
