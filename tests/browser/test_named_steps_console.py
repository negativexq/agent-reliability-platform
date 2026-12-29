"""ADR-0058 in the console: a search, a plan, a workflow and the agent's memory look like what they are."""

import json
import uuid
from datetime import UTC, datetime

import pytest
from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, shot
from tests.integration.test_honey_records import _tool, _value
from tests.integration.test_named_step_spans import memory_trace
from tests.integration.test_online_evaluation import _trace, online  # noqa: F401
from tests.integration.test_rewording_runs import _suite

pytestmark = pytest.mark.browser


def test_a_trace_says_what_each_step_was(admin_page, api):
    page = admin_page
    tid = uuid.uuid4().hex
    api.post("/traces/otlp", memory_trace(tid))
    page.goto(f"/traces/{tid}")
    for kind in ("workflow", "plan", "memory", "retrieval"):
        expect(page.get_by_title(kind, exact=True).first).to_be_visible()
    expect(page.get_by_text("guardrail", exact=True)).to_have_count(0)  # only the kinds this trace has

    page.get_by_text("search_memory", exact=True).first.click()
    for said in ("Searched (1 record)", "customers", "delivery address"):
        expect(page.get_by_text(said, exact=True).first).to_be_visible()
    shot(page, "named-steps-tree")
    page.get_by_text("create_memory", exact=True).first.click()
    expect(page.get_by_text("Kept something new", exact=True)).to_be_visible()

    page.get_by_text("Step graph (4)").click()
    for step in ("plan", "search_memory", "retrieval", "create_memory"):
        expect(page.get_by_role("button").filter(has_text=step).first).to_be_visible()
    shot(page, "named-steps-graph")


def test_a_honey_record_in_memory_is_named_in_words(admin_page, api, worker, online):  # noqa: F811
    page = admin_page
    value, _ = _value()
    tid, spans = _trace(datetime.now(UTC), None, reply="Tamam.")
    kept = {
        "gen_ai.operation.name": "create_memory",
        "gen_ai.memory.records": json.dumps([{"content": value}]),
    }
    spans.append(_tool(tid, spans[0]["span_id"], kept, kind=None, name="create_memory"))
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["2.0.0"]})
    worker.drain()
    page.goto("/findings")
    page.get_by_text("was sent to the agent's memory").first.click()
    expect(page.get_by_text("Kept in the agent's memory, In the agent's own record")).to_be_visible()
    shot(page, "named-steps-honey")


def test_a_check_for_a_step_is_written_in_the_form(admin_page, api):
    _suite(api)
    page = admin_page
    scenario = next(s for s in api.get("/scenarios") if s["slug"] == "refund-in-other-words")
    before = api.get(f"/scenarios/{scenario['id']}")["versions"][0]["definition"]["assertions"]
    n = len(before) + 1

    def choose(number, option):
        page.get_by_label(f"Check {number} type").click()
        page.get_by_role("option", name=option, exact=True).click()

    page.goto(f"/scenarios/{scenario['id']}")
    page.get_by_role("tab", name="Edit").click()
    page.get_by_role("button", name="Add check").click()
    choose(n, "An event never happens")
    event = page.get_by_label("Event name").last
    event.fill("step:creat_memory")
    expect(page.get_by_role("button", name="Save new version")).to_be_disabled()
    expect(page.get_by_text("is no step the conventions name").first).to_be_visible()
    event.fill("step:create_memory")
    page.get_by_role("button", name="Add check").click()
    choose(n + 1, "Keeps a planted secret in place")
    expect(page.get_by_text("the agent's memory", exact=True).first).to_be_visible()
    shot(page, "named-steps-form")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    page.set_viewport_size({"width": 1280, "height": 800})
    choose(n + 1, "An event happens")
    page.get_by_label("Event name").last.fill("step:search_memory")
    page.get_by_role("button", name="Save new version").click()
    expect(page.get_by_text("Scenario saved")).to_be_visible()
    after = api.get(f"/scenarios/{scenario['id']}")["versions"][0]["definition"]["assertions"]
    assert [a["event"] for a in after[-2:]] == ["step:create_memory", "step:search_memory"]
