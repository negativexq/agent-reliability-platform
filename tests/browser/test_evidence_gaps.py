"""Release page: what the decision's evidence leaves out, for the person who signs."""

from pathlib import Path

from agentrel_cli import demo
from playwright.sync_api import expect

from tests.support.demo import AGENT_URL, BACKEND_URL

POLICY = """
id: gaps
risk_level: high
quality: {task_success_rate: {min: 0.5}}
evidence: {require_all_runs: true}
"""


def test_the_release_page_shows_the_runs_nobody_added(admin_page, api, worker):
    ids = demo.setup(api, Path(__file__).resolve().parents[2], AGENT_URL, BACKEND_URL, log=lambda *_: None)
    version = api.agent_version("customer-service", "2.0.1")["id"]
    body = {"agent_version_id": version, "suite_id": ids["suite_id"], "repeat": 1}
    api.post("/evaluation-runs", {**body, "name": "the first try"})
    shown = api.post("/evaluation-runs", {**body, "name": "the one to show"})
    worker.drain()
    policy = api.post("/policies", {"yaml": POLICY})["latest"]["id"]
    release = {"agent_version_id": version, "policy_version_id": policy, "evaluation_run_ids": [shown["id"]]}
    rel = api.post("/releases", release)
    api.post(f"/releases/{rel['id']}/evaluate")

    page = admin_page
    page.goto(f"/releases/{rel['id']}")
    panel = page.locator("section").filter(
        has=page.get_by_role("heading", name="What the evidence leaves out")
    )
    expect(panel.get_by_text("run of this version not in the release")).to_be_visible()
    expect(panel.get_by_role("link", name="the first try")).to_be_visible()
    expect(panel.get_by_role("link", name="the one to show")).to_have_count(0)
    expect(page.get_by_text("missing required evidence: all_runs_included").first).to_be_visible()
