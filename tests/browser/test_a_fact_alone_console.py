"""A condition about a fact alone (ADR-0065) on the guardrails page: tried before it is used, and shown as it
was written. `AGENTREL_SHOTS` names a folder for screenshots."""

import json
import re

import pytest
from agentrel_cli.client import ApiError
from agentrel_guardrails import load_policy, policy_digest
from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, shot

FACT = "folders.{folder_id}.locked"
POLICY = {
    "id": "office",
    "tools": {
        "share_folder": {
            "authentication": "none",
            "constraints": [{"fact": FACT, "op": "eq", "value": False, "message": "the folder is locked"}],
        }
    },
}


def test_it_is_tried_and_shown_on_the_guardrails_page(admin_page, api):
    page = admin_page
    agent = api.post(
        "/agents", {"slug": "office", "name": "Office", "risk_level": "low", "agent_type": "tool_calling"}
    )
    version = {"version": "1.0.0", "adapter_config": {"endpoint": "http://localhost:9/invoke"}}
    api.post(f"/agents/{agent['id']}/versions", {**version, "guardrail_config": {"policy": POLICY}})
    page.goto("/guardrails")
    expect(page.get_by_text(policy_digest(load_policy(POLICY))[:19])).to_be_visible()
    request = page.get_by_label("Request (JSON)")

    def tried(facts: dict, outcome: str, why: str = "") -> None:
        call = {"stage": "tool", "tool": "share_folder", "args": {"folder_id": "F1"}, "context": {}}
        call["context"]["facts"] = facts
        request.fill(json.dumps(call))
        with page.expect_response(re.compile("guardrails/check")) as got:
            page.get_by_role("button", name="Check", exact=True).click()
        assert (got.value.json()["outcome"], why in got.value.json()["reason"]) == (outcome, True)
        expect(page.get_by_text(outcome, exact=True).first).to_be_visible()

    tried({"folders": {"F1": {"locked": False}}}, "ALLOW")
    tried({"folders": {"F1": {"locked": True}}}, "BLOCK", "the folder is locked")
    expect(page.get_by_text(f"business_constraint:{FACT}").first).to_be_visible()
    shot(page, "fact-alone-refused")
    for facts in ({"folders": {"F1": {"locked": None}}}, {"folders": {"F1": {}}}, {}):
        tried(facts, "BLOCK", "cannot verify")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "fact-alone-phone")
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_text("office@1.0.0", exact=True).first.click()
    expect(page.get_by_role("dialog")).to_contain_text(FACT)
    shot(page, "fact-alone-policy")

    wrong = json.loads(json.dumps(POLICY))
    wrong["tools"]["share_folder"]["constraints"][0]["if_given"] = True
    with pytest.raises(ApiError, match="need `arg`") as e:
        api.post("/guardrails/validate", {"yaml": json.dumps(wrong)})
    assert e.value.status == 422
