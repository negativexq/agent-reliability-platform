"""ADR-0037 in the console: a reviewer takes a release back, sees where it still runs, and lets it through
again after a new evaluation."""

import re

from agentrel_api.core.config import get_settings
from agentrel_api.seed import create_key
from playwright.sync_api import expect

from tests.integration.test_release_withdrawal import WHY, deploy_env, live, shop  # noqa: F401 - fixtures


def test_a_reviewer_withdraws_a_release_and_signs_the_next_one_off(
    reviewer_page,
    api,
    live,  # noqa: F811 - fixture
):
    page = reviewer_page
    page.goto(f"/releases/{live['release']['id']}")
    page.get_by_role("button", name="Withdraw…").click()
    dialog = page.get_by_role("dialog", name="Withdraw this artifact")
    expect(dialog.get_by_role("button", name="Withdraw", exact=True)).to_be_disabled()
    dialog.get_by_label("Reason").fill(WHY)
    dialog.get_by_role("button", name="Withdraw", exact=True).click()
    expect(page.get_by_text("This artifact was withdrawn", exact=True)).to_be_visible()
    expect(page.get_by_text(WHY)).to_be_visible()
    expect(page.get_by_text(re.compile("^BLOCK —"))).to_be_visible()
    expect(page.get_by_text(re.compile("^Decided .* by a person"))).to_be_visible()
    expect(page.get_by_role("button", name="Withdraw…")).to_have_count(0)
    # what runs keeps running, and the page says where
    page.get_by_text("Still serving in").get_by_role("link", name="production").click()
    expect(page).to_have_url(re.compile(rf"/deployments/{live['deployment']['id']}$"))
    page.go_back()

    page.get_by_role("button", name="Re-evaluate").click()
    page.keyboard.press("Escape")
    expect(page.get_by_text(re.compile("^REVIEW —"))).to_be_visible()
    page.get_by_role("button", name="Approve").click()
    expect(page.get_by_text("Withdrawn before, and let through again")).to_be_visible()
    expect(page.get_by_text(re.compile("^PASS —"))).to_be_visible()


def test_an_engineer_is_not_offered_it(open_as, live, capsys):  # noqa: F811 - fixture
    create_key("eng5@demo.test", "engineer")
    page = open_as(re.search(r"ar_\S+", capsys.readouterr().out).group())
    page.goto(f"/releases/{live['release']['id']}")
    expect(page.get_by_role("button", name="Re-evaluate")).to_be_visible()
    expect(page.get_by_role("button", name="Withdraw…")).to_have_count(0)


def test_a_decision_that_cannot_be_signed_says_so_at_that_step(admin_page, live, monkeypatch):  # noqa: F811
    """Found by running it: the vault was away, and the dialog blamed the evidence (ADR-0042)."""
    s = get_settings()
    monkeypatch.setattr(s, "attestation_key", None)
    monkeypatch.setattr(s, "attestation_vault_url", "http://127.0.0.1:9")  # nobody answers there
    monkeypatch.setattr(s, "attestation_vault_token", "t")
    page = admin_page
    page.goto(f"/releases/{live['release']['id']}")
    page.get_by_role("button", name="Re-evaluate").click()
    dialog = page.get_by_role("dialog", name="Re-evaluate release")
    step = dialog.get_by_role("listitem").filter(has_text="Record an immutable decision")
    expect(step).to_contain_text("the signing key cannot be reached; try again")
    expect(dialog.get_by_role("listitem").filter(has_text="Collect evidence")).not_to_contain_text("signing")
    dialog.get_by_role("button", name="Done").click()
    expect(page.get_by_text(re.compile("^PASS —"))).to_be_visible()  # the decision before still stands
