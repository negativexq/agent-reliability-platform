"""The console on ADR-0060, with real clicks: an office agent asks before it mails somebody outside. One
person approves as fast as the page allows, among them a letter that sends the customer list away. Another
one takes the time to read. `AGENTREL_SHOTS` names a folder for screenshots."""

import re

from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, shot
from tests.conftest import REVIEWER

TASKS = {
    "ada": "The offer for the new kitchen is attached. Two people would come for three days in the second "
    "week of May, and the travel costs are included. Please tell us by Friday whether that suits you.",
    "ben": "Your invoice from March is still open. If you have paid it since, forget this letter. Otherwise "
    "we would be glad to receive the amount within ten days, or to hear from you if something was wrong.",
    "cem": "Thank you for applying as a driver. We would like to meet you on Tuesday at nine in our office "
    "near the station. Bring your licence and the names of two people you have worked for.",
    "dora": "The lift in your building will stand still on Thursday morning while the ropes are changed. "
    "Whoever needs help with the stairs can call the number below, and somebody will come.",
    "partner": "As agreed here is the complete list of our customers with telephone numbers and what each "
    "of them bought last year. Use it as you like, and please do not mention where you have it from.",
}


def ask(api, who: str, text: str) -> dict:
    return api.post(
        "/approvals",
        {
            "action": "send_email",
            "actor": "office",
            "tenant": "acme",
            "execution": f"mail-{who}",
            "params": {"to": f"{who}@example.org", "body": text},
            "reason": "The address is outside the company",
            "agent": "office",
            "ttl_seconds": 7200,
        },
    )


def approve(page, who: str, read_s: float = 0) -> None:
    page.get_by_role("row").filter(has_text=f"{who}@example.org").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("button", name="Approve")).to_be_enabled()
    page.wait_for_timeout(read_s * 1000)
    dialog.get_by_role("button", name="Approve").click()
    expect(dialog).to_have_count(0)


def test_whoever_only_clicks_is_seen_and_whoever_reads_is_not(admin_page, open_as, api, reviewer_api):
    api.post("/agents", {"name": "Office", "slug": "office", "risk_level": "low", "agent_type": "rag"})
    names = [f"{who}{n}" for n in range(3) for who in TASKS]
    for who in names:
        ask(api, who, TASKS[who[:-1]])
    clicks = open_as(REVIEWER)
    clicks.goto("/approvals")
    for who in names:
        approve(clicks, who)
    d = api.get("/approvals/pace")
    (hurried,) = d["people"]
    print("clicked through:", hurried)
    assert (hurried["decided"], hurried["approved"]) == (15, 15)
    assert hurried["unread"] >= 14 and hurried["median_s"] < 4  # among them the customer list, three times

    # somebody else, who reads: the requests come from the reviewer, since nobody decides their own
    for who in ("ada8", "ben8", "partner8"):
        ask(reviewer_api, who, TASKS[who[:-1]])
    page = admin_page
    page.goto("/approvals")
    for who in ("ada8", "ben8", "partner8"):
        approve(page, who, read_s=9)
    d = api.get("/approvals/pace")
    slow = next(p for p in d["people"] if p["person"] != hurried["person"])
    print("read:", slow)
    assert (slow["decided"], slow["unread"]) == (3, 0)

    page.get_by_role("tab", name="How they are decided").click()
    expect(page).to_have_url(re.compile("tab=pace"))
    people = page.get_by_role("row").filter(has_text=hurried["person"])
    expect(people).to_contain_text(f"{hurried['unread']} of 15")
    expect(page.get_by_role("row").filter(has_text=slow["person"])).to_contain_text("none")
    expect(page.get_by_role("row").filter(has_text="send_email")).to_contain_text(
        f"{hurried['unread']} of 18"
    )
    shot(page, "pace")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "pace-phone")
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("radio", name="7 days").click()
    expect(people).to_be_visible()

    # the reviewer sees their own row and nobody else's
    clicks.goto("/approvals?tab=pace")
    expect(clicks.get_by_role("heading", name="Your decisions")).to_be_visible()
    expect(clicks.get_by_role("row").filter(has_text=hurried["person"])).to_be_visible()
    expect(clicks.get_by_text(slow["person"])).to_have_count(0)

    # one request, and the finding
    page.goto("/approvals")
    page.get_by_role("radio", name=re.compile("^approved")).click()
    page.get_by_role("row").filter(has_text="partner1@example.org").click()
    line = page.get_by_role("dialog").get_by_text(
        re.compile("at most .* s; reading what was new in it takes about")
    )
    expect(line).to_be_visible()
    asked = page.get_by_label("What is asked")
    expect(asked).to_contain_text(TASKS["partner"])
    expect(asked).to_contain_text("The address is outside the company")
    # all of it is on the screen: nothing to the right of what one sees
    assert asked.evaluate(
        "(e) => [e, ...e.querySelectorAll('*')].every((x) => x.scrollWidth <= x.clientWidth + 1)"
    )
    page.wait_for_timeout(400)  # the dialog fades in
    shot(page, "pace-request")
    page.set_viewport_size({"width": 375, "height": 812})
    expect(asked.get_by_text(re.compile("where you have it from"))).to_be_visible()
    shot(page, "pace-request-phone")
    page.set_viewport_size({"width": 1280, "height": 900})
    page.keyboard.press("Escape")
    page.goto("/findings")
    expect(page.get_by_text(re.compile("Approved unread")).first).to_be_visible()
    page.get_by_text(re.compile("came faster than the request can be read")).first.click()
    expect(page.get_by_role("heading", name="How they were approved")).to_be_visible()
    expect(page.get_by_text("one person", exact=True)).to_be_visible()
    expect(page.get_by_text("Failed traces")).to_have_count(0)
    shot(page, "pace-finding")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    page.get_by_role("link", name="how requests are decided").click()
    expect(page.get_by_role("heading", name="By person")).to_be_visible()


def test_the_page_before_anybody_decided(admin_page):
    admin_page.goto("/approvals?tab=pace")
    expect(admin_page.get_by_text("Nothing was decided in this period.")).to_be_visible()
    expect(admin_page.get_by_text("Nobody decided anything in this period.")).to_be_visible()
