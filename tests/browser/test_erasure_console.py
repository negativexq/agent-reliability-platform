"""Settings → Retention: deleting an end user whose id is stored masked, and what the answer says."""

import re
import secrets
from datetime import UTC, datetime

from agentrel_api.core.config import get_settings
from playwright.sync_api import expect

TCKN = "10000000146"  # valid check digits, nobody's


def _trace(api):
    now = datetime.now(UTC).isoformat()
    api.post(
        "/traces/ingest",
        {
            "spans": [
                {
                    "trace_id": secrets.token_hex(16),
                    "span_id": secrets.token_hex(8),
                    "name": "turn",
                    "kind": "agent",
                    "start_time": now,
                    "end_time": now,
                    "attributes": {"user.id": TCKN},
                }
            ]
        },
    )


def test_the_answer_says_what_could_not_be_told_apart(admin_page, api, monkeypatch):
    _trace(api)  # received before there was a key
    monkeypatch.setattr(get_settings(), "identity_key", "an identity key for this test")
    _trace(api)
    page = admin_page
    page.goto("/settings?tab=retention")
    page.get_by_role("textbox", name="End user id").fill(TCKN)
    page.get_by_role("button", name="Delete traces").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete traces").click()
    expect(page.get_by_text("Deleted 1 trace and 1 span.")).to_be_visible()
    expect(page.get_by_role("alert").filter(has_text="1 trace holds only the masked form")).to_be_visible()
    expect(page.get_by_text("Traces deleted")).to_have_count(0)  # the form says how many

    page.get_by_role("textbox", name="End user id").fill("[TR_NATIONAL_ID]")
    page.get_by_role("button", name="Delete traces").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete traces").click()
    expect(page.get_by_text(re.compile("other people share it"))).to_be_visible()
