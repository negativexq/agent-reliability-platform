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


# The editor above the menu loads on first use, and is taller than the text field that stands in for it.
# When it came after the menu had opened, the menu closed (640) or stayed behind, away from its button (900).
@pytest.mark.parametrize("height", [900, 640])
def test_a_menu_stays_with_its_button_when_the_page_moves_by_itself(
    reviewer_page,
    api,
    worker,
    online,  # noqa: F811
    height,
):
    _tid, finding = _failed_production_trace(api, worker, online)
    page = reviewer_page
    held = []
    page.route(re.compile(r"CodeEditorImpl.*\.js"), lambda route: held.append(route))
    page.set_viewport_size({"width": 1280, "height": height})
    page.goto(f"/findings/{finding['id']}")
    page.get_by_role("button", name="Make regression test").first.click()
    dialog = page.get_by_role("dialog", name="Make regression test")
    expect(dialog.get_by_label("Scenario YAML")).to_contain_text("regression")
    button = dialog.get_by_label("Add to suite")
    button.click()
    menu = page.get_by_role("listbox")
    expect(menu).to_be_visible()
    # its place in what the dialog holds: on the screen it can end where it began, when the dialog scrolls as
    # far as it grew
    place = "([el, box]) => el.getBoundingClientRect().y + box.scrollTop"
    parts = [button.element_handle(), dialog.element_handle()]
    was = page.evaluate(place, parts)
    for route in held:
        route.continue_()
    expect(dialog.locator(".cm-content")).to_be_visible()
    page.wait_for_function(f"([el, box, was]) => ({place})([el, box]) !== was", arg=[*parts, was])
    page.wait_for_timeout(300)  # the menu's own opening animation
    expect(menu).to_be_visible()
    b, m = button.bounding_box(), menu.bounding_box()
    gap = m["y"] - (b["y"] + b["height"]) if m["y"] > b["y"] else b["y"] - (m["y"] + m["height"])
    assert 0 <= gap <= 8, (b, m)
    assert min(b["y"], m["y"]) >= 0 and max(b["y"] + b["height"], m["y"] + m["height"]) <= height, (b, m)

    # a person who scrolls the button away is done with the menu
    page.set_viewport_size({"width": 1280, "height": 500})
    expect(menu).to_have_count(0)
    button.click()
    expect(menu).to_be_visible()
    box = dialog.bounding_box()  # its edge and not something in it, which could scroll out of view meanwhile
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 10)
    page.mouse.wheel(0, -400)
    expect(menu).to_have_count(0)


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
