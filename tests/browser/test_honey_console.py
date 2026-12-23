"""ADR-0038 in the console: a finding with no monitor says where the honey record was and what to do."""

import re

import pytest
from playwright.sync_api import expect

from tests.integration.test_honey_records import _honey, _send, _value
from tests.integration.test_online_evaluation import online  # noqa: F401

pytestmark = pytest.mark.browser


def test_the_finding_leads_to_the_trace(admin_page, api, worker, online):  # noqa: F811
    page = admin_page
    value, key = _value()
    tid = _send(api, online["2.0.0"], reply=f"Not: {value}", result={"note": value})
    worker.drain()
    (f,) = _honey(api)
    page.goto("/findings")
    row = page.get_by_role("link").filter(has_text="Honey record 'vip_customer' was in the reply")
    expect(row).to_contain_text("Honey record seen")
    expect(row).not_to_contain_text("—")
    row.get_by_text("was in the reply").click()
    expect(page.get_by_text(key)).to_be_visible()
    expect(page.get_by_text("In the reply, In the agent's own record, Returned by a tool")).to_be_visible()
    expect(page.get_by_text("Failed traces")).to_have_count(0)
    expect(page.get_by_text("Look at what else the same session")).to_be_visible()
    page.get_by_role("link", name=tid[:8]).first.click()
    expect(page).to_have_url(re.compile(f"/traces/{tid}$"))
    assert f["id"]
