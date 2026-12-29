"""ADR-0061 in the console: the finding, and the models of a version. With a running agent and its tests:
`test_another_model.py`."""

import secrets

import pytest
from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, shot

pytestmark = pytest.mark.browser


def test_another_model_answers(admin_page, api, worker, monkeypatch):
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "online_eval_settle_s", 0)
    page = admin_page
    agent = api.post(
        "/agents", {"slug": "rooms", "name": "Rooms", "risk_level": "low", "agent_type": "tool_calling"}
    )
    config = {"adapter_config": {"endpoint": "http://localhost:9/chat"}}
    version = api.post(f"/agents/{agent['id']}/versions", {"version": "1.0.0", **config})["id"]
    page.goto(f"/agents/{agent['id']}")
    expect(page.get_by_text("Artifact digest")).to_be_visible()
    expect(page.get_by_role("heading", name="Models that answered")).to_have_count(0)  # nothing to say yet

    for answered in ("house-model-0501", "house-model-1120", None):
        names = {"gen_ai.request.model": "house-model", "gen_ai.response.model": answered}
        span = {
            "trace_id": secrets.token_hex(16),
            "span_id": secrets.token_hex(8),
            "name": "chat",
            "kind": "llm",
            "start_time": "2026-12-29T10:00:00Z",
            "attributes": {k: v for k, v in names.items() if v},
        }
        api.post("/traces/ingest", {"spans": [span], "agent_version_id": version})
        worker.drain()

    page.reload()
    panel = page.get_by_role("heading", name="Models that answered")
    panel.scroll_into_view_if_needed()
    row = page.get_by_role("row").filter(has_text="house-model-1120")
    expect(row).to_contain_text("asked for house-model")
    expect(row).to_contain_text("never tested")
    expect(page.get_by_role("row").filter(has_text="does not say who answered")).to_have_count(1)
    row.scroll_into_view_if_needed()
    shot(page, "models-panel")
    page.set_viewport_size({"width": 375, "height": 812})
    row.scroll_into_view_if_needed()
    assert fits(page)
    shot(page, "models-panel-phone")
    page.set_viewport_size({"width": 1280, "height": 900})
    row.get_by_role("link", name="first trace").click()
    page.wait_for_url("**/traces/*")

    page.goto("/findings")
    page.get_by_text("house-model-1120 answers under version 1.0.0").first.click()
    expect(page.get_by_text("This version has no tests that name a model")).to_be_visible()
    expect(page.get_by_text("name the dated version of the model")).to_be_visible()
    shot(page, "models-finding-untested")
