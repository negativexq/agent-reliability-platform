"""ADR-0036 in the console: a refused deployment leads to the suite nobody has read, a reviewer sees which
check was taken out and approves it, and an admin decides what an environment accepts."""

import json
import re

from playwright.sync_api import expect

from tests.integration.test_test_approval import (  # noqa: F401 - fixtures
    POLICY,
    _decide,
    _deploy,
    _release,
    _run_on,
    deploy_env,
    shop,
)


def test_a_reviewer_reads_the_tests_that_held_up_a_deployment(
    admin_page,
    reviewer_page,
    api,
    reviewer_api,
    worker,
    shop,  # noqa: F811 - fixture
):
    _decide(reviewer_api, shop["id"])
    first = shop["scenarios"][0]
    found = api.get(f"/scenarios/{first['id']}")["versions"][0]["definition"]
    weaker = {**found, "assertions": found["assertions"][:1]}
    api.request("PUT", "/scenarios", json={"yaml": json.dumps(weaker)})
    policy = api.post("/policies", {"yaml": POLICY})["latest"]["id"]
    rel, dec = _release(api, "5.1.1", policy, [_run_on(api, worker, "5.1.1", shop["id"])["id"]])
    assert dec["decision"] == "PASS", dec["reason"]

    # the person who asks is told before asking, and the refusal leads to the suite
    admin_page.goto(f"/releases/{rel['id']}")
    admin_page.get_by_role("button", name="Deploy…").click()
    dialog = admin_page.get_by_role("dialog", name="Request deployment")
    dialog.get_by_label("Environment", exact=True).click()
    admin_page.get_by_role("option", name=re.compile("^production")).click()
    expect(dialog.get_by_text("nobody has approved")).to_be_visible()
    dialog.get_by_role("button", name="Request deployment").click()
    expect(admin_page.get_by_text("Deployment refused")).to_be_visible()
    admin_page.get_by_role("link", name="cs-regression").first.click()
    expect(admin_page).to_have_url(re.compile(rf"/suites\?review={shop['id']}$"))
    sheet = admin_page.get_by_role("dialog", name="Suite approval")
    # who wrote it cannot approve it
    expect(sheet.get_by_text("You wrote or chose some of what is new")).to_be_visible()
    expect(sheet.get_by_role("button", name=re.compile("^Approve"))).to_have_count(0)

    page = reviewer_page
    page.goto(admin_page.url)
    changed = page.get_by_label("Changed tests")
    expect(changed.get_by_role("link", name=first["slug"])).to_be_visible()
    # each check that was taken out is a line of its own, and what stayed is not listed
    expect(changed.get_by_text("assertions", exact=True)).to_have_count(len(found["assertions"]) - 1)
    expect(changed.get_by_text("removed", exact=True)).to_have_count(len(found["assertions"]) - 1)
    page.get_by_label("Approval comment").fill("the check moved to another suite")
    page.get_by_role("button", name="Approve these scenarios").click()
    expect(page.get_by_text("read this suite")).to_be_visible()
    expect(page.get_by_text("the check moved to another suite")).to_be_visible()
    assert _deploy(api, worker, "production", release_id=rel["id"])["status"] == "HEALTHY"

    page.get_by_role("button", name="Withdraw approval").click()
    page.get_by_role("dialog").get_by_role("button", name="Withdraw", exact=True).click()
    expect(page.get_by_text("No reviewer has approved what this suite runs now.")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page).to_have_url(re.compile(r"/suites$"))


def test_a_dataset_version_is_approved_on_its_page(reviewer_page, api):
    ds = api.post("/datasets", {"slug": "cases", "name": "Cases"})
    item = {"external_id": "a", "input": {"message": "hi"}, "expected_output": {"not_contains": ["x"]}}
    api.post(f"/datasets/{ds['id']}/versions", {"items": [item], "notes": ""})
    page = reviewer_page
    page.goto(f"/datasets/{ds['id']}")
    page.get_by_role("button", name="Approve version 1").click()
    expect(page.get_by_text(re.compile("read version 1"))).to_be_visible()
    expect(page.get_by_role("cell", name="approved", exact=True)).to_be_visible()


def test_an_admin_decides_which_tests_an_environment_accepts(admin_page, reviewer_page, api, shop):  # noqa: F811
    page = admin_page
    page.goto("/environments/production")
    page.get_by_role("button", name="Accept any tests").click()
    page.get_by_role("dialog").get_by_role("button", name="Accept any tests").click()
    expect(page.get_by_text("Any tests are accepted: a release")).to_be_visible()
    assert api.get("/environments/production")["require_approved_tests"] is False
    page.get_by_role("button", name="Require approved tests").click()
    expect(page.get_by_text("A release ships here only when a reviewer read")).to_be_visible()
    assert api.get("/environments/production")["require_approved_tests"] is True
