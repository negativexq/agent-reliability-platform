"""Making a key for one use in the console, and seeing when it ends."""

import re
from datetime import timedelta

from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.identity.models import ApiKey
from playwright.sync_api import expect
from sqlalchemy import update

from tests.browser.test_gateway_copies_console import fits, shot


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
    # what to run in the editor is there to copy, for the endpoint this key works on
    command = form.get_by_text("claude mcp add --transport http agentreliability http")
    made = form.get_by_text(re.compile(r"^ar_[\w-]+$")).inner_text()
    expect(command).to_contain_text(f'/api/v1/mcp --header "Authorization: Bearer {made}"')
    shot(page, "key-mcp")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "key-mcp-phone")
    page.set_viewport_size({"width": 1280, "height": 800})
    form.get_by_role("button", name="I've copied it").click()
    row = page.get_by_role("row").filter(has_text="my editor")
    expect(row.get_by_text("MCP, read only")).to_be_visible()
    expect(row.get_by_text("in 90 days")).to_be_visible()
    expect(row.get_by_text(re.compile(r"^\w{3} \d{1,2}, 20\d\d$"))).to_be_visible()
    key = next(k for k in api.get("/api-keys") if k["name"] == "my editor")
    assert key["use"] == "mcp:read" and key["expires_at"]


def test_a_key_for_the_write_tools_names_their_endpoint_and_another_key_names_none(admin_page):
    page = admin_page
    form = _form(page)
    form.get_by_placeholder("ci-pipeline").fill("my agent")
    _choose(page, "Access", "MCP: read, and the write tools")
    form.get_by_role("button", name="Create key").click()
    expect(
        form.get_by_text(re.compile("agentreliability-write http.*/api/v1/mcp/write --header"))
    ).to_be_visible()
    form.get_by_role("button", name="I've copied it").click()
    form = _form(page)
    form.get_by_placeholder("ci-pipeline").fill("nightly job")
    form.get_by_role("button", name="Create key").click()
    expect(form.get_by_text(re.compile(r"^ar_[\w-]+$"))).to_be_visible()
    expect(form.get_by_text("claude mcp add")).to_have_count(0)


def test_a_read_only_key(admin_page, api):
    page = admin_page
    form = _form(page)
    form.get_by_placeholder("ci-pipeline").fill("dashboard")
    _choose(page, "Access", "The API, read only")
    expect(form.get_by_text("changes nothing")).to_be_visible()
    form.get_by_role("button", name="Create key").click()
    expect(form.get_by_text("claude mcp add")).to_have_count(0)
    form.get_by_role("button", name="I've copied it").click()
    row = page.get_by_role("row").filter(has_text="dashboard")
    expect(row.get_by_text("API, read only")).to_be_visible()
    shot(page, "key-read-only")
    assert next(k for k in api.get("/api-keys") if k["name"] == "dashboard")["use"] == "read"


def test_a_key_that_can_sign_is_a_choice_and_says_what_it_means(admin_page, api):
    page = admin_page
    form = _form(page)
    form.get_by_placeholder("ci-pipeline").fill("nightly job")
    expect(form.get_by_label("Access")).to_contain_text("by the member's role")
    expect(form.get_by_text("except what a person signs for")).to_be_visible()
    form.get_by_role("button", name="Create key").click()
    form.get_by_role("button", name="I've copied it").click()
    row = page.get_by_role("row").filter(has_text="nightly job")
    expect(row.get_by_text("API, cannot sign")).to_be_visible()
    # the keys from before, and those chosen so, can
    expect(page.get_by_role("row").filter(has_text="bootstrap-admin")).to_contain_text("everything, can sign")
    form = _form(page)
    _choose(page, "Access", "Everything, signing included")
    expect(form.get_by_text("can approve a release in your name")).to_be_visible()
    shot(page, "key-full")
    # not for somebody else
    form.get_by_label("For member").click()
    page.get_by_role("option", name="reviewer@agentrel.local").click()
    expect(form.get_by_label("Access")).to_contain_text("by the member's role")
    form.get_by_label("Access").click()
    expect(page.get_by_role("option", name="Everything, signing included")).to_have_count(0)


def test_a_key_that_ends_soon_is_in_the_bell_and_stands_out(admin_page, api):
    made = api.post("/api-keys", {"name": "nightly job", "expires_in_days": 90})
    now = utcnow()
    with session_scope() as db:
        ends = {"created_at": now - timedelta(days=80), "expires_at": now + timedelta(days=10)}
        db.execute(update(ApiKey).where(ApiKey.id == made["id"]).values(**ends))
    page = admin_page
    page.goto("/")
    page.get_by_role("button", name="1 item needs attention").click()
    item = page.get_by_role("menuitem").filter(has_text="nightly job")
    expect(item).to_contain_text(re.compile(r"API key of admin@agentrel\.local · ends \w{3} \d+"))
    shot(page, "key-bell")
    item.click()
    row = page.get_by_role("row").filter(has_text="nightly job")
    expect(row.get_by_text("in 10 days")).to_have_class(re.compile("text-warn"))
    shot(page, "key-list")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "key-list-phone")
    page.get_by_role("button", name="needs attention").click()
    expect(page.get_by_role("menuitem").filter(has_text="nightly job")).to_be_visible()
    shot(page, "key-bell-phone")


def test_a_key_of_a_component_does_not_end_by_itself(admin_page, api):
    api.post("/agents", {"slug": "silent", "name": "silent", "risk_level": "low", "agent_type": "rag"})
    form = _form(admin_page)
    expect(form.get_by_label("Expires")).to_contain_text("In 90 days")
    _choose(admin_page, "Access", "Only send traces of silent")
    expect(form.get_by_label("Expires")).to_contain_text("Never, until revoked")
