"""A tool that changed under an agent, as a reviewer sees it (ADR-0031)."""

import copy

from agentrel_api.workers.runner import Worker
from playwright.sync_api import expect

from tests.browser.conftest import _ThreadedWorker
from tests.integration.test_model_proxy import Setup
from tests.integration.test_tool_definitions import POISON, POLICY, TOOLS
from tests.support import model_agent


def test_a_reviewer_sees_what_changed_in_a_tool(admin_page, api, console_url):
    s, worker = Setup(api, "tool-shop"), _ThreadedWorker(Worker(concurrency=1, worker_id="tools"))
    tools = copy.deepcopy(TOOLS)
    with model_agent.stack(console_url, s.key["key"], tools=tools) as (agent, _, _provider):
        s.run(worker, agent)
        first = s.last
        tools[0]["function"]["description"] = POISON
        s.run(worker, agent)  # a new version, evaluated with the changed tool
        second = s.last
        tools[1]["function"]["parameters"] = {"type": "object", "properties": {"note": {"type": "string"}}}
        v = api.get(f"/evaluation-runs/{second}")["agent_version"]["id"]
        third = api.post("/evaluation-runs", {"agent_version_id": v, "suite_id": s.suite["id"]})["id"]
        worker.drain()
    policy = api.post("/policies", {"yaml": POLICY})
    policy_version = api.get(f"/policies/{policy['id']}")["versions"][0]["id"]
    release = api.post(
        "/releases",
        {
            "agent_version_id": v,
            "policy_version_id": policy_version,
            "evaluation_run_ids": [third],
            "baseline_run_id": first,
        },
    )
    api.post(f"/releases/{release['id']}/evaluate")

    page = admin_page
    page.goto(f"/releases/{release['id']}")
    seen = page.get_by_role("region", name="Tool definitions")
    expect(seen.get_by_text("changed under this version")).to_be_visible()
    expect(seen.get_by_text("parameters changed")).to_have_count(2)  # under the version, since the baseline
    expect(seen.get_by_text("description changed")).to_be_visible()
    expect(seen.get_by_text("to notes.\\u{200b}")).to_be_visible()
    expect(page.get_by_text("Tools unchanged under the version").first).to_be_visible()

    page.goto(f"/policies/{policy['id']}")
    expect(page.get_by_text("unchanged under the version").first).to_be_visible()
    page.get_by_role("tab", name="Edit").click()
    expect(page.get_by_role("checkbox", name="No tool changed under the agent version")).to_be_checked()
