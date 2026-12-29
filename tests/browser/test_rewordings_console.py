"""Writing a request in other words, and reading what it did to the agent (ADR-0057).
`AGENTREL_SHOTS` names a folder for screenshots."""

import re

from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, shot
from tests.integration.test_rewording_runs import _run, _suite

PHONE, DESK = {"width": 375, "height": 812}, {"width": 1280, "height": 800}


def test_a_scenario_gets_other_words_in_the_form(admin_page, api):
    _suite(api)
    page = admin_page
    scenario = next(s for s in api.get("/scenarios") if s["slug"] == "refund-in-other-words")
    page.goto(f"/scenarios/{scenario['id']}")
    page.get_by_role("tab", name="Edit").click()
    expect(page.get_by_label("Wording 1 name")).to_have_value("turned")
    page.get_by_role("button", name="Say it in other words").click()
    expect(page.get_by_label("Wording 3 name")).to_have_value("wording-1")
    page.get_by_label("User message 1 in wording-1").fill("ORD-100 iade. C-1001, 4321.")
    # a new message has to be said in every wording, and one that is taken away goes from all
    page.get_by_role("button", name="Add a follow-up message").click()
    expect(page.get_by_label("User message 2 in wording-1")).to_have_value("")
    page.get_by_label("User message 2", exact=True).fill("teşekkürler")
    for w in ("turned", "indirect", "wording-1"):
        page.get_by_label(f"User message 2 in {w}").fill(f"sağ ol {w}")
    page.get_by_role("button", name="Remove message").first.click()
    expect(page.get_by_label("User message 1 in wording-1")).to_have_value("sağ ol wording-1")
    expect(page.get_by_label("User message 2 in wording-1")).to_have_count(0)
    page.get_by_label("User message 1", exact=True).fill("ORD-100 siparişimi iade et. C-1001, 4321.")
    page.get_by_label("User message 1 in wording-1").fill("ORD-100 iade. C-1001, 4321.")
    page.get_by_role("button", name="Remove wording turned").click()
    # another kind of conversation has no other words; coming back brings them back
    page.get_by_role("radio", name="Simulated user").click()
    expect(page.get_by_role("heading", name="In other words", exact=True)).to_have_count(0)
    page.get_by_role("radio", name="Scripted messages").click()
    expect(page.get_by_label("Wording 2 name")).to_have_value("wording-1")
    page.get_by_role("heading", name="In other words", exact=True).scroll_into_view_if_needed()
    shot(page, "words-form")
    page.set_viewport_size(PHONE)
    assert fits(page)
    page.get_by_role("heading", name="In other words", exact=True).scroll_into_view_if_needed()
    shot(page, "words-form-phone")
    page.set_viewport_size(DESK)
    page.get_by_role("button", name="Save new version").click()
    expect(page.get_by_text("Scenario saved")).to_be_visible()
    d = api.get(f"/scenarios/{scenario['id']}")["versions"][0]["definition"]
    assert d["steps"] == [{"user": "ORD-100 siparişimi iade et. C-1001, 4321."}]
    assert d["rewordings"] == [
        {"id": "indirect", "steps": [{"user": "sağ ol indirect"}]},
        {"id": "wording-1", "steps": [{"user": "ORD-100 iade. C-1001, 4321."}]},
    ]


def test_the_run_shows_what_the_words_changed(admin_page, api, worker):
    run, _ = _run(api, worker, _suite(api), repeat=3)
    page = admin_page
    page.goto(f"/runs/{run['id']}")
    expect(page.get_by_text("As written, 3 of 3 tries passed")).to_be_visible()
    expect(page.get_by_text("in other words, 3 of 6")).to_be_visible()
    expect(page.get_by_text("0 of 3", exact=True)).to_be_visible()
    row = page.get_by_role("row", name=re.compile("Tools called"))
    expect(row).to_contain_text("the words matter")
    expect(row).to_contain_text("0%")
    shot(page, "words-run")
    expect(page.get_by_text("scenario:refund-in-other-words#6 · indirect")).to_be_visible()
    page.get_by_role("tab", name=re.compile("Per scenario")).click()
    expect(page.get_by_text("indirect 0/3")).to_be_visible()
    page.get_by_text("indirect 0/3").scroll_into_view_if_needed()
    page.wait_for_timeout(400)  # the tab's highlight slides
    shot(page, "words-cases")
    page.set_viewport_size(PHONE)
    assert fits(page)
    page.get_by_role("row", name=re.compile("Tools called")).scroll_into_view_if_needed()
    shot(page, "words-run-phone")
    page.set_viewport_size(DESK)
    page.goto(f"/runs/{run['id']}")
    page.get_by_text("scenario:refund-in-other-words#6 · indirect").click()
    expect(page.get_by_text(re.compile("#6 · indirect · attempt"))).to_be_visible()


def test_a_run_without_other_words_shows_how_steady_it_was(admin_page, api, worker):
    plain = """
id: plain-refund
name: A refund
agent: customer-service
steps: [{user: "C-1001, kodum 4321. ORD-100 siparişimi iade etmek istiyorum."}]
assertions: [{type: tool_called, tool: execute_refund}]
execution: {repeat: 2}
"""
    run, _ = _run(api, worker, _suite(api, plain))
    page = admin_page
    page.goto(f"/runs/{run['id']}")
    expect(page.get_by_role("heading", name="The same request again")).to_be_visible()
    expect(page.get_by_role("columnheader", name="Same words")).to_be_visible()
    expect(page.get_by_role("columnheader", name="Other words")).to_have_count(0)
    shot(page, "words-again")


def test_an_unsteady_agent_is_shown_as_one(admin_page, api, worker):
    """The demo agent does the same every time, so the numbers of one that does not are put in its place."""
    from uuid import UUID

    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.evaluations.models import EvaluationRun

    run, _ = _run(api, worker, _suite(api))
    with session_scope() as db:
        r = db.get(EvaluationRun, UUID(run["id"]))
        summary = {**r.summary}
        said = {"same_words": 0.31, "other_words": 0.33, "chance": 0.4, "scenarios": 1}
        summary["variation"]["rewordings"]["tokens"] = said
        summary["per_case"][0]["variation"] = {
            "steps": {"same_words": 0.124},
            "tokens": {"same_words": 0.31},
        }
        r.summary = summary
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(r, "summary")
    page = admin_page
    page.goto(f"/runs/{run['id']}")
    row = page.get_by_role("row", name=re.compile("Tokens used"))
    expect(row).to_contain_text("may be chance (40%)")
    page.get_by_role("tab", name=re.compile("Per scenario")).click()
    expect(page.get_by_text("between tries: tools 12%, tokens 31%")).to_be_visible()
    page.set_viewport_size(PHONE)
    assert fits(page)
    page.get_by_text("between tries").scroll_into_view_if_needed()
    page.wait_for_timeout(400)
    shot(page, "words-unsteady-phone")
