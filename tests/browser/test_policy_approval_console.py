"""ADR-0035 in the console: a refused deployment leads to the policy version nobody has read, a
reviewer reads what changed and approves it, and an admin decides what an environment accepts."""

import re

from playwright.sync_api import expect

from tests.integration.test_policy_approval import (  # noqa: F401 - fixtures
    LOOSE,
    STRICT,
    _approval,
    _deploy,
    _policy,
    _release,
    deploy_env,
    shop,
)


def test_a_reviewer_reads_the_policy_that_held_up_a_deployment(
    admin_page,
    reviewer_page,
    api,
    reviewer_api,
    worker,
    shop,  # noqa: F811 - fixture
):
    _approval(reviewer_api, _policy(api, STRICT)["id"])
    rel, dec = _release(api, "5.1.1", _policy(api, LOOSE)["id"], [shop])
    assert dec["decision"] == "PASS"

    # the person who asks is told before asking, and the refusal leads to the version
    admin_page.goto(f"/releases/{rel['id']}")
    expect(admin_page.get_by_text("not approved").first).to_be_visible()  # the policy; its tests follow
    admin_page.get_by_role("button", name="Deploy…").click()
    dialog = admin_page.get_by_role("dialog", name="Request deployment")
    dialog.get_by_label("Environment", exact=True).click()
    admin_page.get_by_role("option", name=re.compile("^production")).click()
    expect(dialog.get_by_text("nobody has approved")).to_be_visible()
    dialog.get_by_role("button", name="Request deployment").click()
    expect(admin_page.get_by_text("Deployment refused")).to_be_visible()
    admin_page.get_by_role("link", name="Open shipping v2").first.click()
    expect(admin_page).to_have_url(re.compile(r"/policies/[0-9a-f-]+\?version=2$"))
    # who wrote it cannot approve it
    expect(admin_page.get_by_text("You wrote this version")).to_be_visible()
    expect(admin_page.get_by_role("button", name=re.compile("^Approve"))).to_have_count(0)

    page = reviewer_page
    page.goto(admin_page.url)
    changes = page.get_by_label("Changes since version 1")
    expect(changes.get_by_text("critical_constraints.approval_bypasses.max")).to_be_visible()
    expect(changes.get_by_text("0 → removed").first).to_be_visible()
    page.get_by_label("Approval comment").fill("fine for the pilot")
    page.get_by_role("button", name="Approve version 2").click()
    expect(page.get_by_text("fine for the pilot")).to_be_visible()
    assert _deploy(api, worker, "production", release_id=rel["id"])["status"] == "HEALTHY"

    # an older version opens from the history and keeps its own approval
    page.get_by_role("tab", name=re.compile("^History")).click()
    page.get_by_role("link", name="v1").click()
    expect(page.get_by_text("You are reading version 1. The latest is version 2.")).to_be_visible()
    page.get_by_role("button", name="Withdraw approval").click()
    page.get_by_role("dialog").get_by_role("button", name="Withdraw", exact=True).click()
    expect(page.get_by_text("No reviewer has approved version 1.")).to_be_visible()


def test_an_admin_decides_what_an_environment_accepts(admin_page, reviewer_page, api, shop):  # noqa: F811
    reviewer_page.goto("/environments/production")
    expect(reviewer_page.get_by_text("An admin can change this.").first).to_be_visible()
    page = admin_page
    page.goto("/environments/production")
    page.get_by_role("button", name="Accept any policy").click()
    page.get_by_role("dialog").get_by_role("button", name="Accept any policy").click()
    expect(page.get_by_text("Any policy is accepted: a release")).to_be_visible()
    assert api.get("/environments/production")["require_approved_policy"] is False
    page.get_by_role("button", name="Require an approved policy").click()
    expect(page.get_by_text("approved only")).to_be_visible()
    assert api.get("/environments/production")["require_approved_policy"] is True
