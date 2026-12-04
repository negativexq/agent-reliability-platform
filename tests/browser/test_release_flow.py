"""A release that needs a human sign-off: the creator cannot approve it, a reviewer does in the
console, and the approved release is promoted to staging from its page. Deployments use the
in-memory adapter of the integration tests (no Docker)."""

import re

from playwright.sync_api import expect

from tests.integration.test_phase5_release import (  # noqa: F401 - fixture
    DIGESTS,
    FakeDockerAdapter,
    _deploy,
    _release,
    _run_on,
    _setup,
    deploy_env,  # noqa: F811 - fixture
)


def _choose(page, scope, label: str, option: str) -> None:
    scope.get_by_label(label, exact=True).click()
    page.get_by_role("option", name=re.compile(option)).click()  # the list opens in a portal


def test_a_reviewer_approves_a_release_and_promotes_it_to_staging(
    admin_page,
    reviewer_page,
    api,
    worker,
    deploy_env,  # noqa: F811 - fixture
    monkeypatch,
):
    _res, policy_vid, suite_id = _setup(api, monkeypatch)
    v = api.agent_version("customer-service", "5.1.1")["id"]
    assert _deploy(api, worker, "test", agent_version_id=v)["status"] == "HEALTHY"
    run = _run_on(api, worker, "5.1.1", suite_id, env="test")
    rel, dec = _release(api, "5.1.1", policy_vid, [run["id"]])
    assert dec["decision"] == "REVIEW"

    # the admin created the release: separation of duties, no approve button
    admin_page.goto(f"/releases/{rel['id']}")
    expect(admin_page.get_by_text("You created this release")).to_be_visible()
    expect(admin_page.get_by_role("button", name="Approve")).to_have_count(0)

    page = reviewer_page
    page.goto(f"/releases/{rel['id']}")
    expect(page.get_by_text(re.compile(r"^REVIEW — "))).to_be_visible()
    page.get_by_placeholder("Review comment").fill("evidence reviewed in the console")
    page.get_by_role("button", name="Approve").click()
    expect(page.get_by_text(re.compile(r"^PASS — "))).to_be_visible()
    expect(page.get_by_text("evidence reviewed in the console")).to_be_visible()

    # promote the exact approved artifact to staging
    page.get_by_role("button", name="Deploy…").click()
    dialog = page.get_by_role("dialog", name="Request deployment")
    _choose(page, dialog, "Environment", r"^staging \(gated\)")
    dialog.get_by_placeholder("e.g. promote 5.1.1 after review").fill("approved in review")
    dialog.get_by_role("button", name="Request deployment").click()
    expect(page).to_have_url(re.compile(r"/deployments/[0-9a-f-]+$"))
    worker.drain()
    page.reload()
    expect(page.get_by_text("HEALTHY").first).to_be_visible()
    assert FakeDockerAdapter.serving["t-cs-staging"] == DIGESTS["5.1.1"]
    (dep,) = [d for d in api.get(f"/releases/{rel['id']}")["deployments"] if d["environment"] == "staging"]
    assert dep["status"] == "HEALTHY" and dep["requested_by"] != "admin@agentrel.local"
