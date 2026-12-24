"""Settings of 2026-12-24 as a person uses them: how long check results are kept, and when a version
that breaks later is rolled back by itself."""

import pytest
from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, shot


def _pick(page, label, option):
    page.get_by_label(label, exact=True).click()
    page.get_by_role("option", name=option, exact=True).click()


def _phone(page, name):
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, name)
    page.set_viewport_size({"width": 1280, "height": 800})


def test_check_results_have_a_period_of_their_own(admin_page, api):
    page = admin_page
    api.put("/workspace/retention", {"trace_retention_days": 90})
    page.goto("/settings?tab=retention")
    form = page.get_by_role("form", name="Check results")
    expect(form.get_by_text("They are kept for good.")).to_be_visible()
    save = form.get_by_role("button", name="Save")
    expect(save).to_be_disabled()
    shot(page, "retention")
    _phone(page, "retention-phone")

    # less than the shortest is refused before it is sent
    _pick(page, "Keep check results for", "Another number of days")
    expect(save).to_be_disabled()
    form.get_by_label("Days to keep check results").fill("29")
    expect(form.get_by_role("alert")).to_contain_text("from 30 to 3650")
    form.get_by_role("button", name="Discard").click()
    expect(form.get_by_label("Days to keep check results")).to_have_count(0)

    _pick(page, "Keep check results for", "180 days")
    save.click()
    dialog = page.get_by_role("alertdialog").or_(page.get_by_role("dialog"))
    expect(dialog).to_contain_text("Keep check results for 180 days?")
    expect(dialog).to_contain_text("open findings and comparisons still need")
    page.wait_for_timeout(400)  # it fades in
    shot(page, "retention-confirm")
    dialog.get_by_role("button", name="Save and delete older results").click()
    expect(form.get_by_text("They are kept for 180 days.")).to_be_visible()
    assert api.get("/workspace/retention") == {"trace_retention_days": 90, "check_retention_days": 180}

    # back to for good needs no warning, and the traces keep theirs
    _pick(page, "Keep check results for", "For good")
    save.click()
    expect(form.get_by_text("They are kept for good.")).to_be_visible()
    traces = page.get_by_role("form", name="Production traces")
    expect(traces.get_by_text("They are kept for 90 days.")).to_be_visible()


@pytest.fixture
def environment(api, tmp_path, monkeypatch):
    from agentrel_api.core.config import get_settings

    from tests.support.deploy import TARGETS_YAML

    targets = tmp_path / "targets.yaml"
    targets.write_text(TARGETS_YAML)
    monkeypatch.setattr(get_settings(), "deploy_targets_file", str(targets))
    for slug, kind, target in (("live", "production", "t-production"), ("acme", "onprem", "t-onprem")):
        api.post("/environments", {"slug": slug, "name": slug.title(), "kind": kind, "target": target})


def test_an_environment_says_when_it_goes_back_later(admin_page, api, environment):
    page = admin_page
    page.goto("/environments/live")
    expect(page.get_by_text("Somebody decides whether to roll back.")).to_be_visible()
    shot(page, "rollback-later-off")
    _pick(page, "Roll back by itself", "After 30 minutes")
    expect(page.get_by_text("fails its health check for 30 minutes is rolled back")).to_be_visible()
    expect(page.get_by_text("Saved when it rolls back")).to_be_visible()  # shown before it is stored
    assert api.get("/environments/live")["rollback_after_minutes"] == 30
    shot(page, "rollback-later-on")
    _phone(page, "rollback-later-phone")

    # a number set over the API is shown as it is
    api.request("PATCH", "/environments/live", json={"rollback_after_minutes": 45})
    page.reload()
    expect(page.get_by_label("Roll back by itself", exact=True)).to_contain_text("After 45 minutes")
    _pick(page, "Roll back by itself", "Never")
    expect(page.get_by_text("Somebody decides whether to roll back.")).to_be_visible()

    # where the platform sees no health, there is nothing to go by
    page.goto("/environments/acme")
    expect(page.get_by_text("Target (operator configuration)")).to_be_visible()
    expect(page.get_by_text("If it breaks later")).to_have_count(0)


def test_only_an_admin_can_choose(reviewer_page, environment):
    page = reviewer_page
    page.goto("/environments/live")
    expect(page.get_by_text("If it breaks later")).to_be_visible()
    expect(page.get_by_label("Roll back by itself", exact=True)).to_have_count(0)
    page.goto("/settings?tab=retention")
    expect(page.get_by_text("Only admins can change how long check results are kept.")).to_be_visible()


def test_the_alert_for_it_can_be_chosen(admin_page, api):
    page = admin_page
    api.post(
        "/alert-channels",
        {"slug": "ops", "name": "Ops", "kind": "webhook", "config": {"url": "http://127.0.0.1:9/x"}},
    )
    page.goto("/alerts?tab=rules")
    page.get_by_role("button", name="Add rule").first.click()
    expect(page.get_by_text("Rolled back by itself")).to_be_visible()
