"""The console on what came with ADR-0039 and ADR-0041: a tool that is no longer as somebody read it, and a
second process of a gateway, registered in the form. `AGENTREL_SHOTS` names a folder for screenshots."""

import os
import re
from datetime import timedelta
from pathlib import Path

import pytest
from agentrel_api.core.db import utcnow
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from playwright.sync_api import expect

from tests.conftest import api_for
from tests.integration.test_tool_receipts import _agent, _key_in

CHANGED = {"search_knowledge_base": ["description"], "get_refund_policy": ["gone"]}


def shot(page, name: str) -> None:
    if folder := os.environ.get("AGENTREL_SHOTS"):
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


def fits(page) -> bool:
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.fixture
def gateway(client, api):
    _agent(api)
    api.post("/agents", {"slug": "other", "name": "Other", "risk_level": "low", "agent_type": "rag"})
    key = Ed25519PrivateKey.generate()
    reg = api.post("/gateways", {"name": "gw-pay", "agent": "pay-agent", "keys": [_key_in(key)]})
    chain = rc.ReceiptChain("gw-pay", "gw-pay/1", key)
    return {**reg, "chain": chain, "send": api_for(client, reg["api_key"])}


def test_a_second_process_is_registered_as_a_copy(admin_page, gateway):
    page = admin_page
    page.goto("/gateways")
    page.get_by_role("button", name="Register gateway").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_placeholder("gw-pay", exact=True).fill("gw-pay-b")
    of = dialog.get_by_label("Another process of")

    def choose(field, option: str) -> None:
        field.click()
        page.get_by_role("option", name=option).click()

    agent = dialog.get_by_label(re.compile("^Agent"))
    expect(of).to_have_count(0)  # nothing to copy before an agent is chosen
    choose(agent, "Other (other)")
    expect(of).to_have_count(0)  # this one has no gateway
    choose(agent, "(pay-agent)")
    expect(dialog.get_by_text("enforcement.gateway: gw-pay-b")).to_be_visible()
    choose(of, "gw-pay")
    expect(dialog.get_by_text(re.compile(r"enforcement\.gateway: gw-pay$"))).to_be_visible()
    dialog.get_by_placeholder("gw-pay/2026-12").fill("gw-pay-b/1")
    dialog.get_by_placeholder("base64, 44 characters").fill(rc.public_key_b64(Ed25519PrivateKey.generate()))
    shot(page, "register")
    dialog.get_by_role("button", name="Register").click()
    dialog.get_by_role("button", name="I've copied it").click()

    row = page.get_by_role("link").filter(has_text="copy of gw-pay")
    expect(row).to_contain_text("gw-pay-b")
    shot(page, "list")
    row.click()
    expect(page.get_by_role("heading", name="gw-pay-b")).to_be_visible()
    expect(page.get_by_text("copy of gw-pay")).to_be_visible()
    shot(page, "copy")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "copy-phone")


def test_a_tool_that_changed_is_named_on_the_gateway_and_in_the_finding(admin_page, gateway, worker):
    envelope = gateway["chain"].checkpoint(tools_changed=CHANGED)
    out = gateway["send"].post("/tool-receipts", {"envelopes": [envelope]})
    assert out["results"][0]["status"] == "accepted"
    worker.drain()
    page = admin_page
    page.goto(f"/gateways/{gateway['id']}")
    expect(page.get_by_text("Refused, not as pinned")).to_be_visible()
    expect(page.get_by_text("search_knowledge_base (description)")).to_be_visible()
    shot(page, "changed")
    page.get_by_role("link").filter(has_text="Tool not as pinned").click()
    expect(page.get_by_text("What the gateway saw")).to_be_visible()
    expect(page.get_by_text("changed: description")).to_be_visible()
    expect(page.get_by_text("no longer offered by its server")).to_be_visible()
    expect(page.get_by_text("agentrel-gateway pin --check")).to_be_visible()
    expect(page.get_by_text("is its spool draining")).to_have_count(0)  # advice for a broken chain
    shot(page, "finding")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "finding-phone")
    page.goto("/findings")
    expect(page.get_by_text("Tool not as pinned").first).to_be_visible()


def test_two_copies_that_do_not_share_are_pointed_out(admin_page, gateway, api, client, worker):
    key = Ed25519PrivateKey.generate()
    public = {"key_id": "gw-pay-b/1", "public_key": rc.public_key_b64(key), "custody": "kms"}
    public["valid_until"] = (utcnow() + timedelta(days=90)).isoformat()
    body = {"name": "gw-pay-b", "agent": "pay-agent", "copy_of": "gw-pay", "keys": [public]}
    copy = api.post("/gateways", body)
    chain = rc.ReceiptChain("gw-pay-b", "gw-pay-b/1", key)
    gateway["send"].post("/tool-receipts", {"envelopes": [gateway["chain"].checkpoint(sessions_in="a" * 32)]})
    api_for(client, copy["api_key"]).post("/tool-receipts", {"envelopes": [chain.checkpoint()]})
    worker.drain()
    page = admin_page
    page.goto(f"/gateways/{gateway['id']}")
    expect(page.get_by_text("yes, folder aaaaaaaa")).to_be_visible()
    page.goto(f"/gateways/{copy['id']}")
    expect(page.get_by_text("it does not say so: set shared_dir")).to_be_visible()
    expect(page.get_by_text(re.compile(r"valid from .+ until \w{3} \d"))).to_be_visible()
    shot(page, "not-shared")
    page.get_by_role("link").filter(has_text="Sessions not shared").click()
    expect(page.get_by_text("What the gateways said")).to_be_visible()
    expect(page.get_by_text("shares in folder aaaaaaaa")).to_be_visible()
    expect(page.get_by_text("does not say that it shares")).to_be_visible()
    expect(page.get_by_text("Set the same shared_dir for both")).to_be_visible()
    expect(page.get_by_text("is its spool draining")).to_have_count(0)
    shot(page, "not-shared-finding")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "not-shared-finding-phone")
    page.goto("/findings")
    expect(page.get_by_text("Sessions not shared").first).to_be_visible()


def test_a_run_says_why_a_split_session_is_not_covered(admin_page, api, worker):
    """A real run. The demo has one gateway, so that there were two copies is put into the API's answer."""
    from agentrel_api.modules.evaluations import service

    from tests.integration.test_receipt_evidence import _run, _setup
    from tests.support.demo import register_demo_gateway

    suite = _setup(api)
    register_demo_gateway(api, service.adapter_transport)
    run, d = _run(api, worker, suite["id"])
    assert d["receipts"]["covered"] and "copies" not in d["receipts"]

    def split(route):
        answer = route.fetch()
        body = answer.json()
        body["receipts"] |= {"covered": False, "matched": False, "copies": ["cs-gateway", "cs-gateway-b"]}
        route.fulfill(response=answer, json=body)

    page = admin_page
    page.route(f"**/api/v1/scenario-executions/{d['id']}", split)
    page.goto(f"/runs/{run['id']}?execution={d['id']}")
    expect(page.get_by_text("2 copies of the gateway (cs-gateway, cs-gateway-b)")).to_be_visible()
    expect(page.get_by_text("not covered", exact=True)).to_be_visible()
    page.get_by_text("2 copies of the gateway").scroll_into_view_if_needed()
    shot(page, "split-session")


def test_a_gateway_that_never_started_is_not_shown_as_healthy(admin_page, gateway, api):
    from agentrel_api.modules.gateways import health

    page = admin_page
    page.goto("/gateways")
    row = page.get_by_role("link").filter(has_text="gw-pay")
    expect(row.get_by_text("not started")).to_be_visible()
    shot(page, "never-list")
    health.sweep(now=utcnow() + timedelta(hours=25))
    row.click()
    expect(page.get_by_text("nothing has arrived from it yet")).to_be_visible()
    shot(page, "never-gateway")
    page.get_by_role("link").filter(has_text="Gateway is silent").click()
    expect(page.get_by_text("it has never said that it runs")).to_be_visible()
    expect(page.get_by_text("25 h when last checked: no checkpoint ever")).to_be_visible()
    expect(page.get_by_text("Check where the agent sends its tool calls")).to_be_visible()
    expect(page.get_by_text("is its spool draining")).to_have_count(0)
    shot(page, "never-finding")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "never-finding-phone")


def test_a_session_at_two_gateways_registered_apart_is_named(admin_page, gateway, api, client, worker):
    from agentrel_api.modules.gateways import health

    key = Ed25519PrivateKey.generate()
    public = {"key_id": "gw-mail/1", "public_key": rc.public_key_b64(key), "custody": "kms"}
    mail = api.post("/gateways", {"name": "gw-mail", "agent": "pay-agent", "keys": [public]})
    chain = rc.ReceiptChain("gw-mail", "gw-mail/1", key)
    session = "conversation-" + "7f3a" * 12  # as long as an id can be
    both = ((gateway["chain"], gateway["send"]), (chain, api_for(client, mail["api_key"])))
    for signs, send in both:
        call = {
            "mode": "enforce",
            "act": {"agent_id": "pay-agent", "credential_id": "pay"},
            "context": {"session_id": session},
            "tool": "execute_refund",
            "args_digest": rc.args_digest({}),
            "args_preview": {},
            "policy_digest": "sha256:" + "0" * 64,
            "decision": "ALLOW",
            "upstream": {"status": 200},
            "enforced": True,
        }
        out = send.post("/tool-receipts", {"envelopes": [signs.call(call), signs.checkpoint()]})
        assert {r["status"] for r in out["results"]} == {"accepted"}, out
    worker.drain()
    health.sweep()
    page = admin_page
    page.goto(f"/gateways/{mail['id']}")
    page.get_by_role("link").filter(has_text="Sessions not shared").click()
    expect(page.get_by_text("1 in the last day, such as")).to_be_visible()
    expect(page.get_by_text(session)).to_be_visible()
    expect(page.get_by_text("send each session to only one of them")).to_be_visible()
    expect(page.get_by_text("a session belongs to it")).to_be_visible()
    shot(page, "apart-finding")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "apart-finding-phone")


def test_a_way_around_the_gateway_is_shown_with_what_to_do(admin_page, gateway, worker):
    way = lambda n, t: {"network": n, "token": t}  # noqa: E731
    tools = {
        "execute_refund": way("open", "refused"),
        "lookup_order": way("open", "not_refused"),
        "search_docs": way("unknown", "unknown"),
    }
    found = {"tools": tools, "addresses": {"db.internal:5432": "open"}}
    page = admin_page
    page.goto(f"/gateways/{gateway['id']}")
    expect(page.get_by_text("not tried: run agentrel-gateway probe")).to_be_visible()
    out = gateway["send"].post("/tool-receipts", {"envelopes": [gateway["chain"].checkpoint(boundary=found)]})
    assert out["results"][0]["status"] == "accepted"
    worker.drain()
    page.reload()
    expect(page.get_by_text("open: lookup_order, db.internal:5432")).to_be_visible()
    expect(page.get_by_text("closed for 1 of 3 tools")).to_be_visible()
    expect(page.get_by_text("not known: search_docs")).to_be_visible()
    shot(page, "around")
    page.get_by_role("link").filter(has_text="The agent can go around").click()
    expect(page.get_by_text("What the agent can reach")).to_be_visible()
    expect(page.get_by_text("it takes a call without the gateway's token")).to_be_visible()
    expect(
        page.get_by_text("Put the agent in a network that has the gateway and nothing else")
    ).to_be_visible()
    shot(page, "around-finding")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "around-finding-phone")
    page.go_back()
    assert fits(page)
    shot(page, "around-phone")
