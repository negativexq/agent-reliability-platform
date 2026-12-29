"""The console on ADR-0059: how much of each total is used, and the finding of one that is used up. The agent
sends mails, deletes files and exports contacts. `AGENTREL_SHOTS` names a folder for screenshots."""

import re
from datetime import timedelta

from agentrel_api.core.db import utcnow
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, gateway, shot  # noqa: F401 - a fixture
from tests.conftest import api_for

PLAIN = {"each": None, "stopped": 0}
MAILS = {**PLAIN, "name": "mails_sent", "max": "1000", "per": "day", "used": "250"}
FILES = {**PLAIN, "name": "files_deleted", "max": "50", "per": "hour", "used": "50", "stopped": 1204}
ROWS = {**PLAIN, "name": "rows_exported", "max": "2.5", "per": "week", "used": None, "each": "person"}
LOST = {**PLAIN, "name": "records_shown", "max": "10", "per": "day", "used": None, "stopped": 1}


def test_what_is_used_of_each_total_and_what_it_stopped(admin_page, gateway, worker):  # noqa: F811
    page, at = admin_page, utcnow() - timedelta(minutes=2)

    def says(minute: int, *totals: dict) -> None:
        sent = gateway["chain"].checkpoint(at=at + timedelta(minutes=minute), totals=list(totals))
        out = gateway["send"].post("/tool-receipts", {"envelopes": [sent]})
        assert out["results"][0]["status"] == "accepted"
        worker.drain()

    says(0)
    page.goto(f"/gateways/{gateway['id']}")
    expect(page.get_by_role("heading", name="Receipt chain")).to_be_visible()
    expect(page.get_by_role("heading", name="Totals")).to_have_count(0)  # a policy without any
    says(1, MAILS, FILES, ROWS, LOST)
    page.reload()
    expect(page.get_by_role("heading", name="Totals")).to_be_visible()
    rows = page.get_by_role("listitem")
    mails = rows.filter(has_text="mails_sent")
    expect(mails).to_contain_text("250 of 1,000 within the last day")
    expect(mails.get_by_role("meter")).to_have_attribute("aria-valuenow", "250")
    expect(mails).not_to_contain_text("not made")
    files = rows.filter(has_text="files_deleted")
    expect(files).to_contain_text("50 of 50 within the last hour")
    expect(files).to_contain_text("1,204 calls not made because of it")
    expect(rows.filter(has_text="rows_exported")).to_contain_text(
        "at most 2.5 within the last week, for each person"
    )
    expect(rows.filter(has_text="rows_exported").get_by_role("meter")).to_have_count(0)
    expect(rows.filter(has_text="records_shown")).to_contain_text("cannot be read")
    expect(rows.filter(has_text="records_shown")).to_contain_text("1 call not made because of it")
    shot(page, "totals")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "totals-phone")
    page.set_viewport_size({"width": 1280, "height": 900})

    page.get_by_role("link").filter(has_text="files_deleted").click()
    expect(page.get_by_role("heading", name="What the gateway counted")).to_be_visible()
    expect(page.get_by_text("50 within the last hour, all sessions together")).to_be_visible()
    expect(page.get_by_text("What was done stays counted")).to_be_visible()
    shot(page, "total-finding")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "total-finding-phone")
    says(2, MAILS)
    page.reload()
    expect(page.get_by_text(re.compile("resolve it once you know why"))).to_be_visible()
    page.goto("/findings")
    expect(page.get_by_text("Total used up").first).to_be_visible()


def test_one_total_at_two_gateways_is_pointed_out(admin_page, gateway, api, client, worker):  # noqa: F811
    key = Ed25519PrivateKey.generate()
    public = {"key_id": "gw-mail/1", "public_key": rc.public_key_b64(key), "custody": "kms"}
    reg = api.post("/gateways", {"name": "gw-mail", "agent": "pay-agent", "keys": [public]})
    chain = rc.ReceiptChain("gw-mail", "gw-mail/1", key)
    gateway["send"].post("/tool-receipts", {"envelopes": [gateway["chain"].checkpoint(totals=[MAILS])]})
    send = api_for(client, reg["api_key"])
    send.post("/tool-receipts", {"envelopes": [chain.checkpoint(totals=[MAILS])]})
    worker.drain()
    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    page.get_by_role("link").filter(has_text="Sessions not shared").click()
    expect(page.get_by_text("Totals at both")).to_be_visible()
    expect(page.get_by_text("all sessions to only one of them")).to_be_visible()
    shot(page, "total-twice-finding")
