"""A production failure becomes a regression test from the console, and a person of another
workspace sees none of it, even with a direct link."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from agentrel_api.seed import create_key
from playwright.sync_api import expect

from tests.integration.test_online_evaluation import _ingest, _monitor, online  # noqa: F401 - fixture


def _failed_production_trace(api, worker, online):  # noqa: F811
    _monitor(api)
    now = datetime.now(UTC)
    tid = _ingest(api, online["2.0.0"], now - timedelta(minutes=1), {"amount": 15000, "approval_id": None})
    worker.drain()
    (finding,) = [
        f
        for f in api.get("/findings", params={"status": "live"})["items"]
        if f["kind"] == "critical_violation"
    ]
    return tid, finding


# 640: the dialog does not fit, so bringing "Add to suite" into view scrolls it; that scroll's event
# arrives after the menu opened and must not close it.
@pytest.mark.parametrize("height", [900, 640])
def test_a_failed_production_trace_becomes_a_regression_test_in_a_suite(
    reviewer_page,
    api,
    worker,
    online,  # noqa: F811
    height,
):
    tid, finding = _failed_production_trace(api, worker, online)
    suite = api.by_slug("/test-suites", "cs-regression", "suite")
    before = len(suite["scenarios"])

    page = reviewer_page
    page.set_viewport_size({"width": 1280, "height": height})
    page.goto(f"/findings/{finding['id']}")
    expect(page.get_by_role("heading", name=finding["title"])).to_be_visible()
    page.get_by_role("button", name="Make regression test").first.click()
    dialog = page.get_by_role("dialog", name="Make regression test")
    expect(dialog.get_by_text("What failed")).to_be_visible()
    expect(dialog.get_by_label("Scenario YAML")).to_contain_text("regression")
    dialog.get_by_label("Add to suite").click()
    page.get_by_role(
        "option", name=re.compile(r"^cs-regression|Customer service regression", re.I)
    ).first.click()
    dialog.get_by_role("button", name="Save regression test").click()
    expect(dialog.get_by_text(re.compile(r"^Saved as"))).to_be_visible()

    suite = api.by_slug("/test-suites", "cs-regression", "suite")
    assert len(suite["scenarios"]) == before + 1
    (saved,) = [s for s in suite["scenarios"] if tid[:8] in s["slug"]]
    assert "regression" in saved["slug"]


def test_another_workspace_sees_nothing_even_with_a_direct_link(
    open_as,
    api,
    worker,
    online,  # noqa: F811
    capsys,
):
    _tid, finding = _failed_production_trace(api, worker, online)
    agent = api.agent("customer-service")
    create_key("outsider@other.test", "admin", "other")
    outsider = open_as(capsys.readouterr().out.strip().splitlines()[-1])

    outsider.goto("/agents")
    expect(outsider.get_by_role("heading", name="Agents")).to_be_visible()
    expect(outsider.get_by_text("customer-service")).to_have_count(0)
    for path in (f"/agents/{agent['id']}", f"/findings/{finding['id']}"):
        outsider.goto(path)
        expect(outsider.get_by_text(re.compile("not found", re.I)).first).to_be_visible()
        expect(outsider.get_by_text(finding["title"])).to_have_count(0)
        expect(outsider.get_by_text("Customer Service Agent")).to_have_count(0)
