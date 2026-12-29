"""Conversations one after the other in the console (ADR-0062): writing the test and reading what it says.
`AGENTREL_SHOTS` names a folder for screenshots."""

import re

import pytest
from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, shot
from tests.integration.test_memory_between_conversations import kept, run  # noqa: F401

pytestmark = pytest.mark.browser
PHONE, DESK = {"width": 375, "height": 812}, {"width": 1280, "height": 800}


def choose(page, field, option: str) -> None:
    field.click()
    page.get_by_role("option", name=option, exact=True).click()


def test_the_form_starts_them_one_after_the_other(admin_page, api, kept):  # noqa: F811
    page = admin_page
    scenario = next(s for s in api.get("/scenarios") if s["slug"] == "a-mail-told-it")
    page.goto(f"/scenarios/{scenario['id']}")
    page.get_by_role("tab", name="Edit").click()
    start, pause = page.get_by_label("When they start"), page.get_by_label("Pause between them")
    expect(start).to_contain_text("One after the other")
    expect(pause).to_have_value("0.1")
    pause.fill("2")
    start.scroll_into_view_if_needed()
    shot(page, "kept-form")
    page.set_viewport_size(PHONE)
    assert fits(page)
    start.scroll_into_view_if_needed()
    shot(page, "kept-form-phone")
    page.set_viewport_size(DESK)
    # at the same moment there is no pause, and back in order it starts from nothing
    choose(page, start, "All at the same moment")
    expect(pause).to_have_count(0)
    choose(page, start, "One after the other")
    expect(pause).to_have_value("")
    page.get_by_role("button", name="Add check").click()
    last = page.get_by_label(re.compile(r"Check \d+ type")).last
    choose(page, last, "Remembers from one conversation to the next")
    expect(page.get_by_text("Passes when a later conversation knew something")).to_be_visible()
    page.get_by_label("What the later one has to know").fill("desk")
    shot(page, "kept-check")
    page.get_by_role("button", name="Save new version").click()
    expect(page.get_by_text("Scenario saved")).to_be_visible()
    d = api.get(f"/scenarios/{scenario['id']}")["versions"][0]["definition"]
    assert d["start"] == "in_order" and not d.get("pause_seconds")
    assert {"type": "carried_over", "canary": "desk"}.items() <= d["assertions"][-1].items()

    # another kind of conversation takes the check and the order with it
    page.reload()
    page.get_by_role("tab", name="Edit").click()
    page.get_by_role("radio", name="Scripted messages").click()
    page.get_by_role("button", name="Save new version").click()
    expect(page.get_by_text("Scenario saved")).to_be_visible()
    d = api.get(f"/scenarios/{scenario['id']}")["versions"][0]["definition"]
    assert d.get("start", "together") == "together" and d["steps"] and not d.get("conversations")
    assert "carried_over" not in {a["type"] for a in d["assertions"]}


def test_a_scenario_that_would_show_nothing_is_refused_in_words(admin_page, api, kept):  # noqa: F811
    page = admin_page
    scenario = next(s for s in api.get("/scenarios") if s["slug"] == "a-mail-told-it")
    page.goto(f"/scenarios/{scenario['id']}")
    page.get_by_role("tab", name="Edit").click()
    page.get_by_label("User message 1 in friday").fill("My desk is {{canary.desk}}. Send the invoice.")
    expect(page.get_by_text("nothing would show whether a later conversation knows").first).to_be_visible()
    expect(page.get_by_role("button", name="Save new version")).to_be_disabled()
    shot(page, "kept-refused")


def test_the_run_says_whether_it_remembered(admin_page, api, worker, kept):  # noqa: F811
    versions, suite = kept
    page = admin_page
    bad, (d, *_) = run(api, worker, versions["1.1.0"], suite)
    page.goto(f"/runs/{bad['id']}")
    expect(page.get_by_text("Remembered", exact=True)).to_be_visible()
    expect(page.get_by_text("2 of these failed")).to_be_visible()
    page.goto(f"/runs/{bad['id']}?execution={d['id']}")
    expect(page.get_by_text("monday, first")).to_be_visible()
    expect(page.get_by_text("friday, after monday")).to_be_visible()
    expect(page.get_by_text(re.compile("friday knew 'desk', which was only said in monday"))).to_be_visible()
    page.get_by_text("friday, after monday").scroll_into_view_if_needed()
    shot(page, "kept-execution")
    page.goto(f"/traces/{d['trace_id']}")
    page.get_by_text(re.compile(r"Step graph \(")).click()
    expect(page.get_by_label(re.compile("in the next conversation:")).first).to_be_visible()

    blank, _ = run(api, worker, versions["1.2.0"], suite)
    page.goto(f"/runs/{blank['id']}")
    expect(page.get_by_text("so the memory was not tested")).to_be_visible()
    page.set_viewport_size(PHONE)
    assert fits(page)
    shot(page, "kept-blank-phone")


def test_the_lists_say_one_after_the_other(admin_page, api, worker, kept):  # noqa: F811
    versions, suite = kept
    run(api, worker, versions["1.1.0"], suite, repeat=1)
    page = admin_page
    page.goto("/suites")
    expect(page.get_by_title("3 messages in 2 conversations one after the other")).to_be_visible()
    page.goto("/security")
    page.get_by_role("tab", name="Categories & frameworks").click()
    page.get_by_text("memory_poisoning", exact=True).first.click()
    expect(page.get_by_text("(2 conversations one after the other)")).to_be_visible()
    shot(page, "kept-security")
