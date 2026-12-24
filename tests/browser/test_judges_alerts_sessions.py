"""A judge that a second person reads, alerts that went out together, and a member's open sessions."""

import re

from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, shot
from tests.conftest import REVIEWER
from tests.integration.test_alert_digest import _open, _rule
from tests.integration.test_phase2_flows import JUDGE, _judge_setup

REV = "reviewer@agentrel.local"


def _phone(page, name):
    page.set_viewport_size({"width": 375, "height": 812})
    page.wait_for_timeout(300)
    assert fits(page), name
    shot(page, name)
    page.set_viewport_size({"width": 1280, "height": 800})


def _confirm(page, button):
    dialog = page.get_by_role("alertdialog").or_(page.get_by_role("dialog")).last
    dialog.get_by_role("button", name=button, exact=True).click()


def test_a_second_person_reads_a_judge(admin_page, reviewer_page, api, fake_llm):
    _, judge = _judge_setup(api)
    of = api.by_slug("/judges", JUDGE["slug"], "judge")["id"]
    milder = api.post("/judges", {**JUDGE, "pass_threshold": 2})
    page = admin_page
    page.goto(f"/judges/{of}?version={judge['version']['id']}")
    expect(page.get_by_text("Approval of version 1")).to_be_visible()  # the version the link names
    expect(page.get_by_text("You wrote or chose some of what is new")).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("^Approve"))).to_have_count(0)
    shot(page, "judge-author")

    page = reviewer_page
    page.goto(f"/judges/{of}?version={judge['version']['id']}")
    page.get_by_label("Approval comment").fill("read it")
    page.get_by_role("button", name=re.compile("^Approve")).click()
    expect(page.get_by_text("Judge version approved")).to_be_visible()
    page.goto(f"/judges/{of}")  # the newest one, with what is milder in it
    expect(page.get_by_text("Approval of version 2")).to_be_visible()
    expect(page.get_by_text("pass_threshold", exact=True)).to_be_visible()
    shot(page, "judge-reviewer")
    _phone(page, "judge-phone")
    page.get_by_role("button", name=re.compile("^Approve")).click()
    expect(page.get_by_role("button", name=re.compile("Withdraw"))).to_be_visible()
    assert api.get(f"/judge-versions/{milder['version']['id']}/approval")["approval"]["reviewer"] == REV
    page.get_by_role("button", name=re.compile("Withdraw")).click()
    _confirm(page, "Withdraw")
    expect(page.get_by_text("Approval withdrawn")).to_be_visible()


def test_alerts_that_went_out_together_say_so(admin_page, api, worker, monkeypatch):
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "alert_burst", 2)
    body = {"slug": "oncall", "name": "On-call", "kind": "email", "config": {"to": ["oncall@x.io"]}}
    _rule(api, api.post("/alert-channels", body))
    _open("first", "second", "third", "fourth")
    page = admin_page
    page.goto("/alerts")
    expect(page.get_by_text("More alerts, being collected")).to_be_visible()
    page.get_by_role("button", name="Grouped", exact=True).or_(
        page.get_by_role("radio", name="Grouped", exact=True)
    ).first.click()
    expect(page.get_by_text("first", exact=True)).to_have_count(0)
    shot(page, "alerts-grouped")
    _phone(page, "alerts-phone")
    page.get_by_text("fourth", exact=True).click()
    sheet = page.get_by_role("dialog", name="Alert delivery")
    expect(sheet.get_by_text("together with others, in one message")).to_be_visible()
    page.wait_for_timeout(400)  # it slides in
    shot(page, "alert-sheet")


def test_an_admin_signs_a_member_out(admin_page, reviewer_page, open_as, api):
    second = open_as(REVIEWER)
    second.goto("/")
    reviewer_page.goto("/")
    page = admin_page
    page.goto("/settings?tab=members")
    row = page.get_by_role("listitem").filter(has_text=REV)
    row.get_by_role("button", name=f"Sessions of {REV}").click()
    dialog = page.get_by_role("dialog", name=re.compile("is signed in$"))
    expect(dialog.get_by_role("button", name="End", exact=True)).to_have_count(2)
    page.wait_for_timeout(300)
    shot(page, "sessions")
    _phone(page, "sessions-phone")
    dialog.get_by_role("button", name="End", exact=True).first.click()
    _confirm(page, "End session")
    expect(page.get_by_text("Ended 1 session")).to_be_visible()
    expect(dialog.get_by_role("button", name="End", exact=True)).to_have_count(1)
    dialog.get_by_role("button", name="Sign out everywhere").click()
    _confirm(page, "Sign out everywhere")
    expect(dialog.get_by_text("Not signed in anywhere.")).to_be_visible()
    shot(page, "sessions-none")
    reviewer_page.goto("/agents")  # and that browser asks who it is
    expect(reviewer_page.get_by_role("button", name=re.compile("^Sign in")).first).to_be_visible()
