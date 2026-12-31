"""ADR-0065 in the console: the tools for which any good answer counts as done, on the gateway's page and in a
release that asks for it. `AGENTREL_SHOTS` names a folder for screenshots."""

import re

from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, gateway, shot  # noqa: F401 - a fixture
from tests.integration.test_gateway_monitoring import prod  # noqa: F401 - a fixture
from tests.integration.test_receipt_evidence import _run

NONE = {"tools": [], "not_labelled": []}
PHONE, DESK = {"width": 375, "height": 812}, {"width": 1280, "height": 900}


def test_the_gateways_page_names_them_and_tells_none_from_not_said(admin_page, gateway):  # noqa: F811
    page = admin_page

    def says(said):
        envelope = gateway["chain"].checkpoint(work_not_shown=said)
        out = gateway["send"].post("/tool-receipts", {"envelopes": [envelope]})
        assert out["results"][0]["status"] == "accepted"
        page.reload()

    page.goto(f"/gateways/{gateway['id']}")
    expect(page.get_by_text("the gateway has not started sending").last).to_be_visible()
    says(None)
    expect(page.get_by_text("it does not say: a gateway from before this check")).to_have_count(3)
    says({"tools": ["cancel_meeting", "remove_person"], "not_labelled": ["share_file"]})
    named = page.get_by_text("any good answer counts as done, also an empty one")
    expect(named).to_contain_text("cancel_meeting, remove_person")
    expect(page.get_by_text("whether these change something")).to_contain_text("share_file")
    shot(page, "work-not-shown")
    page.set_viewport_size(PHONE)
    assert fits(page)
    shot(page, "work-not-shown-phone")
    page.set_viewport_size(DESK)
    says({**NONE, "first_not_said": ["book_room", "change_iban"]})
    word = page.get_by_text("only the tool's own word says whether it is half done")
    expect(word).to_contain_text("book_room, change_iban")
    expect(page.get_by_text("shown for every tool that changes something")).to_be_visible()
    shot(page, "first-not-said")
    page.set_viewport_size(PHONE)
    assert fits(page)
    page.set_viewport_size(DESK)
    says(NONE)
    expect(word).to_have_count(0)
    expect(page.get_by_text("shown for every tool that changes something")).to_be_visible()
    expect(named).to_have_count(0)
    shot(page, "work-shown")


def test_the_tools_without_a_rule_have_a_line_of_their_own(admin_page, gateway):  # noqa: F811
    """ADR-0071."""
    page = admin_page

    def says(**said):
        no_rule = {**dict.fromkeys(("tools", "not_labelled", "said_to_read"), []), **said}
        asked = {"lacking": [], "not_known": []}
        chain = gateway["chain"]
        envelope = chain.checkpoint(work_not_shown=NONE, no_rule=no_rule if said else None, nobody_asks=asked)
        out = gateway["send"].post("/tool-receipts", {"envelopes": [envelope]})
        assert out["results"][0]["status"] == "accepted"
        page.reload()

    page.goto(f"/gateways/{gateway['id']}")
    fine = page.get_by_text("every tool that changes something has a rule")
    says()
    expect(page.get_by_text("it does not say: a gateway from before this check")).to_be_visible()
    expect(fine).to_have_count(0)
    many = [f"remove_member_of_the_building_{i}" for i in range(12)]
    says(tools=many, not_labelled=["share_file"], said_to_read=["archive_folder"])
    expect(page.get_by_text("no rule about what they do or how often")).to_contain_text(", ".join(many))
    expect(page.get_by_text("their server says that they do")).to_contain_text("archive_folder")
    expect(page.get_by_text("no rule either")).to_contain_text("share_file")
    expect(fine).to_have_count(0)
    shot(page, "no-rule")
    page.set_viewport_size(PHONE)
    assert fits(page)
    shot(page, "no-rule-phone")
    page.set_viewport_size(DESK)
    for one in ({"not_labelled": ["share_file"]}, {"said_to_read": ["share_file"]}):
        says(**one)
        expect(page.get_by_text("share_file")).to_be_visible()
        expect(fine).to_have_count(0)
    says(tools=[])
    expect(fine).to_be_visible()
    shot(page, "no-rule-none")


def test_a_tool_that_lacks_the_rule_others_have_has_a_line_too(admin_page, gateway):  # noqa: F811
    """ADR-0073."""
    page = admin_page

    def says(**said):
        asks = {"lacking": [], "not_known": [], **said}
        none = dict.fromkeys(("tools", "not_labelled", "said_to_read"), [])
        chain = gateway["chain"]
        envelope = chain.checkpoint(work_not_shown=NONE, no_rule=none, nobody_asks=asks if said else None)
        out = gateway["send"].post("/tool-receipts", {"envelopes": [envelope]})
        assert out["results"][0]["status"] == "accepted"
        page.reload()

    page.goto(f"/gateways/{gateway['id']}")
    fine = page.get_by_text("no tool is without a rule that others have for the same argument")
    says()
    expect(page.get_by_text("it does not say: a gateway from before this check")).to_be_visible()
    expect(fine).to_have_count(0)
    both = {"tool": "change_address_of_a_shipment", "arg": "order_id", "rules": ["tenant", "ownership"]}
    one = {"tool": "read_note", "arg": "booking_id", "rules": ["ownership"]}
    says(lacking=[both, one], not_known=["share_file", "post_message"])
    line = "takes order_id without the rules tenant, ownership that the policy has for it elsewhere"
    expect(page.get_by_text(f"change_address_of_a_shipment {line}")).to_be_visible()
    expect(page.get_by_text("read_note takes booking_id without the rule ownership that")).to_be_visible()
    unsure = page.get_by_text("not known which arguments these take")
    expect(unsure).to_contain_text("share_file, post_message")
    expect(fine).to_have_count(0)
    shot(page, "nobody-asks")
    page.set_viewport_size(PHONE)
    assert fits(page)
    shot(page, "nobody-asks-phone")
    page.set_viewport_size(DESK)
    says(not_known=["share_file"])
    expect(unsure).to_be_visible()
    expect(fine).to_have_count(0)
    loose = {"tool": "change_address_of_a_shipment", "places": [""]}
    inside = {"tool": "move_items", "places": ["", "items.*"]}
    says(not_closed=[loose, inside])
    name = "may be called with a name that nobody looks at, for a second record"
    expect(page.get_by_text(f"change_address_of_a_shipment {name}", exact=True)).to_be_visible()
    expect(page.get_by_text(f"move_items {name}, in the call itself, items.*")).to_be_visible()
    expect(fine).to_have_count(0)
    shot(page, "not-closed")
    page.set_viewport_size(PHONE)
    assert fits(page)
    shot(page, "not-closed-phone")
    page.set_viewport_size(DESK)
    tools = ["add_issue_comment", "assign_somebody_to_an_issue", "close_issue"]
    says(told_by_less=[{"object": "issue", "beside": ["owner", "repo"], "tools": tools}])
    line = (
        "issue is told without owner, repo, which add_issue_comment, assign_somebody_to_an_issue, close_issue"
    )
    expect(page.get_by_text(f"{line} cannot be called without")).to_be_visible()
    expect(fine).to_have_count(0)
    shot(page, "told-by-less")
    page.set_viewport_size(PHONE)
    assert fits(page)
    shot(page, "told-by-less-phone")
    page.set_viewport_size(DESK)
    why = "opens a ticket for whoever is on duty, and takes no number of an order or of a shipment"
    ticket = {"tool": "escalate_to_human", "why": why}
    silent = [{"tool": t} for t in ("change_address_by_ref", "book_for_somebody")]
    line = "the policy says that these name no record, and not why: change_address_by_ref, book_for_somebody"
    says(touches_nothing=[*silent, ticket])
    expect(page.get_by_text(line, exact=True)).to_be_visible()
    expect(page.get_by_text(f"escalate_to_human names no record, by the policy: {why}")).to_be_visible()
    expect(fine).to_have_count(0)
    shot(page, "touches-nothing")
    page.set_viewport_size(PHONE)
    assert fits(page)
    shot(page, "touches-nothing-phone")
    page.set_viewport_size(DESK)
    says(touches_nothing=[ticket])  # a reason is shown, and is nothing to be warned of
    expect(page.get_by_text(why)).to_be_visible()
    expect(fine).to_be_visible()
    says(not_closed=[])
    expect(fine).to_be_visible()
    says(lacking=[])
    expect(fine).to_be_visible()
    shot(page, "nobody-asks-none")


def test_a_release_policy_asks_for_it(admin_page, prod, worker):  # noqa: F811
    page, api = admin_page, prod["api"]
    yaml = "id: shown\nrisk_level: high\nevidence: {minimum_repeats: 1}\n"
    policy = api.post("/policies", {"yaml": yaml})
    page.goto(f"/policies/{policy['id']}")
    expect(page.get_by_text("done work")).to_have_count(0)  # off by default
    page.get_by_role("tab", name="Edit").click()
    box = page.get_by_role("checkbox", name="Every tool that changes something shows when its work is done")
    expect(box).not_to_be_checked()
    box.click()
    shot(page, "policy-form")
    page.get_by_role("button", name=re.compile("^Save")).click()
    expect(page.get_by_text("shown for every tool that changes something").first).to_be_visible()
    shot(page, "policy-rules")
    newest = api.get(f"/policies/{policy['id']}")["versions"][0]
    assert newest["definition"]["evidence"]["require_work_shown"] is True

    suite = api.post("/test-suites", {"slug": "one", "name": "one", "scenario_slugs": ["cs-normal-refund"]})
    run, _ = _run(api, worker, suite["id"])
    body = {"policy_version_id": newest["id"], "evaluation_run_ids": [run["id"]]}
    release = api.post("/releases", {"agent_version_id": prod["version"], **body})

    def decided(said) -> None:
        envelope = prod["chain"].checkpoint(work_not_shown=said)
        prod["gw"].post("/tool-receipts", {"envelopes": [envelope]})
        api.post(f"/releases/{release['id']}/evaluate")
        page.goto(f"/releases/{release['id']}")

    decided(None)
    expect(page.get_by_text(re.compile("cs-gateway has not reported")).first).to_be_visible()
    shot(page, "release-not-said")
    decided({"tools": ["cancel_order"], "not_labelled": []})
    expect(
        page.get_by_text(re.compile("every good answer counts as done.*cancel_order")).first
    ).to_be_visible()
    shot(page, "release-named")
    page.set_viewport_size(PHONE)
    assert fits(page)
    page.set_viewport_size(DESK)
    decided(NONE)
    page.get_by_label("Rule filter").get_by_text("passed").click()
    expect(page.get_by_text("Done work is shown by the tools").first).to_be_visible()
    shot(page, "release-shown")
