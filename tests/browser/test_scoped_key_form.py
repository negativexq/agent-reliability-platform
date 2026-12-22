"""Making a key for one use in the console, and seeing when it ends."""

import re

from playwright.sync_api import expect


def _form(page):
    page.goto("/settings?tab=keys")
    page.get_by_role("button", name="New API key").click()
    return page.get_by_role("dialog")


def _choose(page, label, option):
    page.get_by_role("dialog").get_by_label(label).click()
    page.get_by_role("option", name=option).click()  # the list opens in a portal


def test_a_key_for_a_coding_agent(admin_page, api):
    page = admin_page
    form = _form(page)
    form.get_by_placeholder("ci-pipeline").fill("my editor")
    _choose(page, "Access", "MCP: read only")
    expect(form.get_by_text("opens nothing in the REST API")).to_be_visible()
    expect(form.get_by_label("Expires")).to_contain_text("In 90 days")
    ends = re.compile(r"works until \w{3} \d{1,2}, 20\d\d", re.I)  # the day itself, not only "in 90 days"
    expect(form.get_by_text(ends)).to_be_visible()
    form.get_by_role("button", name="Create key").click()
    expect(form.get_by_text(ends)).to_be_visible()
    expect(form.get_by_text(re.compile(r"^ar_[\w-]+$"))).to_be_visible()
    form.get_by_role("button", name="I've copied it").click()
    row = page.get_by_role("row").filter(has_text="my editor")
    expect(row.get_by_text("MCP, read only")).to_be_visible()
    expect(row.get_by_text("in 90 days")).to_be_visible()
    expect(row.get_by_text(re.compile(r"^\w{3} \d{1,2}, 20\d\d$"))).to_be_visible()
    key = next(k for k in api.get("/api-keys") if k["name"] == "my editor")
    assert key["use"] == "mcp:read" and key["expires_at"]


def test_a_key_of_a_component_does_not_end_by_itself(admin_page, api):
    api.post("/agents", {"slug": "silent", "name": "silent", "risk_level": "low", "agent_type": "rag"})
    form = _form(admin_page)
    expect(form.get_by_label("Expires")).to_contain_text("In 90 days")
    _choose(admin_page, "Access", "Only send traces of silent")
    expect(form.get_by_label("Expires")).to_contain_text("Never, until revoked")
