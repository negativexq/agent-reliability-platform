"""Stopping an agent from its page (ADR-0056): the button, what each gateway said, and letting it go on.
`AGENTREL_SHOTS` names a folder for screenshots."""

import re
from datetime import UTC, datetime

from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, gateway, shot  # noqa: F401 - a fixture
from tests.conftest import api_for
from tests.integration.test_tool_receipts import _key_in


def _says(gw, stop_id=None, **more) -> None:
    held = {"stop_id": stop_id, "under_way": 0, "open": 0, **more} if stop_id else None
    envelope = gw["chain"].checkpoint(at=datetime.now(UTC), stopped=held)
    assert gw["send"].post("/tool-receipts", {"envelopes": [envelope]})["results"][0]["status"] == "accepted"


def test_an_agent_is_stopped_and_let_go_on(admin_page, gateway, api, client):  # noqa: F811
    key = Ed25519PrivateKey.generate()
    body = {
        "name": "gw-pay-b",
        "agent": "pay-agent",
        "copy_of": "gw-pay",
        "keys": [_key_in(key, "gw-pay-b/1")],
    }
    second = {
        "chain": rc.ReceiptChain("gw-pay-b", "gw-pay-b/1", key),
        "send": api_for(client, api.post("/gateways", body)["api_key"]),
    }
    agents = {a["slug"]: a["id"] for a in api.get("/agents")}
    page = admin_page
    page.goto(f"/agents/{agents['other']}")
    expect(page.get_by_role("button", name="Run evaluation")).to_be_visible()
    expect(page.get_by_role("button", name="Stop agent")).to_have_count(0)  # it has no gateway

    page.goto(f"/agents/{agents['pay-agent']}")
    page.get_by_role("button", name="Stop agent").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("button", name="Stop agent")).to_be_disabled()
    reason = dialog.get_by_label("Why")
    expect(reason).to_be_focused()
    reason.fill("   ")
    expect(dialog.get_by_role("button", name="Stop agent")).to_be_disabled()
    reason.fill("Refunds nobody asked for")
    shot(page, "stop-dialog")
    dialog.get_by_role("button", name="Stop agent").click()
    expect(dialog).to_have_count(0)

    banner = page.get_by_role("region", name="Agent stopped")
    expect(banner).to_contain_text("not every gateway has confirmed it")
    expect(banner).to_contain_text("Refunds nobody asked for")
    expect(banner.get_by_text("Not confirmed")).to_have_count(2)
    expect(page.get_by_role("button", name="Stop agent")).to_have_count(0)
    shot(page, "stop-sent")

    stop = api.get(f"/agents/{agents['pay-agent']}/stops")["active"]["id"]
    _says(gateway, stop, under_way=1, open=2)
    expect(banner).to_contain_text("1 call had already left")  # without a reload
    expect(banner).to_contain_text("2 calls without a known outcome")
    expect(banner.get_by_text("Not confirmed")).to_have_count(1)
    shot(page, "stop-half")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "stop-half-phone")
    page.set_viewport_size({"width": 1280, "height": 800})

    _says(gateway, stop)
    _says(second, stop)
    expect(banner).to_contain_text(re.compile("pay-agent is stopped"))
    expect(banner.get_by_text("Refuses every call")).to_have_count(2)
    shot(page, "stop-held")
    page.goto("/agents")
    row = page.get_by_role("link").filter(has_text="pay-agent")
    expect(row).to_contain_text("Stopped")
    expect(page.get_by_role("link").filter(has_text="Other")).not_to_contain_text("Stopped")
    shot(page, "stop-list")
    page.goto(f"/gateways/{gateway['id']}")
    expect(page.get_by_text("it refuses every call")).to_be_visible()

    page.goto(f"/agents/{agents['pay-agent']}")
    banner.get_by_role("button", name="Let it go on").click()
    dialog.get_by_label("Why it is safe again").fill("The prompt is fixed")
    dialog.get_by_role("button", name="Let it go on").click()
    expect(banner).to_have_count(0)
    expect(page.get_by_text("Still refusing its calls: gw-pay, gw-pay-b")).to_be_visible()
    _says(gateway)
    _says(second)
    expect(page.get_by_text("Still refusing its calls")).to_have_count(0)
    expect(page.get_by_role("button", name="Stop agent")).to_be_visible()
    past = page.get_by_role("heading", name="Earlier stops").locator("xpath=ancestor::section")
    expect(past).to_contain_text("The prompt is fixed")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "stop-past-phone")


def test_an_old_page_does_not_end_a_newer_stop(admin_page, gateway, api):  # noqa: F811
    agent = next(a["id"] for a in api.get("/agents") if a["slug"] == "pay-agent")
    at = f"/agents/{agent}/stops"
    first = api.post(at, {"reason": "first"})["active"]["id"]
    page = admin_page
    page.goto(f"/agents/{agent}")
    page.get_by_role("button", name="Let it go on").click()
    page.get_by_role("dialog").get_by_label("Why it is safe again").fill("fine")
    page.route("**/stops", lambda r: r.abort())  # the page hears nothing new
    api.post(f"{at}/{first}/end", {"reason": "somebody else"})
    second = api.post(at, {"reason": "second"})["active"]["id"]
    page.get_by_role("dialog").get_by_role("button", name="Let it go on").click()
    expect(page.get_by_role("dialog")).to_contain_text("ended by")
    assert api.get(at)["active"]["id"] == second


def test_a_viewer_sees_the_stop_and_has_no_button(admin_page, gateway, api):  # noqa: F811
    agent = next(a["id"] for a in api.get("/agents") if a["slug"] == "pay-agent")
    page = admin_page
    page.route("**/api/v1/me", lambda r: r.fulfill(json={**r.fetch().json(), "role": "viewer"}))
    page.goto(f"/agents/{agent}")
    expect(page.get_by_role("button", name="Run evaluation")).to_be_visible()
    expect(page.get_by_role("button", name="Stop agent")).to_have_count(0)
    api.post(f"/agents/{agent}/stops", {"reason": "why"})
    page.reload()
    expect(page.get_by_role("region", name="Agent stopped")).to_be_visible()
    expect(page.get_by_role("button", name="Let it go on")).to_have_count(0)
