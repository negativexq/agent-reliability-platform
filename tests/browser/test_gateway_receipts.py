"""A receipt the gateway signed after a crash, for a call it had sent upstream, reads as an
outcome unknown on the gateway's page, not as an ordinary allowed call; once reconciled, as
what the system of record said became of it. `AGENTREL_SHOTS` names a folder for screenshots."""

import os
from pathlib import Path
from uuid import UUID

import pytest
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from playwright.sync_api import expect

from tests.conftest import api_for
from tests.integration.test_tool_receipts import _agent, _call, _key_in


def test_an_unknown_outcome_is_marked_on_the_gateway_page(admin_page, client, api):
    _agent(api)
    key = Ed25519PrivateKey.generate()
    reg = api.post("/gateways", {"name": "gw-pay", "agent": "pay-agent", "keys": [_key_in(key)]})
    chain = rc.ReceiptChain("gw-pay", "gw-pay/1", key)
    unknown = {"status": None, "result_digest": None, "attestation": None, "unknown": True}
    out = api_for(client, reg["api_key"]).post(
        "/tool-receipts",
        {"envelopes": [chain.call(_call(tool="lookup_order")), chain.call(_call(upstream=unknown))]},
    )
    assert [x["status"] for x in out["results"]] == ["accepted", "accepted"]

    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    rows = page.get_by_role("row")
    expect(rows.filter(has_text="execute_refund")).to_contain_text("outcome unknown")
    expect(rows.filter(has_text="lookup_order")).not_to_contain_text("outcome unknown")


def test_a_call_the_tool_only_accepted_says_so(admin_page, client, api):
    _agent(api)
    key = Ed25519PrivateKey.generate()
    reg = api.post("/gateways", {"name": "gw-pay", "agent": "pay-agent", "keys": [_key_in(key)]})
    chain = rc.ReceiptChain("gw-pay", "gw-pay/1", key)
    accepted = {"status": 202, "result_digest": None, "attestation": None, "unknown": True}
    api_for(client, reg["api_key"]).post(
        "/tool-receipts", {"envelopes": [chain.call(_call(upstream=accepted))]}
    )
    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    row = page.get_by_role("row").filter(has_text="execute_refund")
    expect(row).to_contain_text("answered, not shown to be done")
    expect(row).not_to_contain_text("outcome unknown")


def test_a_record_the_gateway_kept_says_which_rule_kept_it(admin_page, client, api):
    _agent(api)
    key = Ed25519PrivateKey.generate()
    reg = api.post("/gateways", {"name": "gw-pay", "agent": "pay-agent", "keys": [_key_in(key)]})
    chain = rc.ReceiptChain("gw-pay", "gw-pay/1", key)
    why = "answer_ownership: the answer is a record of somebody else: not passed on"
    kept = _call(tool="lookup_order", decision="BLOCK", reason=why)
    out = api_for(client, reg["api_key"]).post("/tool-receipts", {"envelopes": [chain.call(kept)]})
    assert [x["status"] for x in out["results"]] == ["accepted"]

    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    row = page.get_by_role("row").filter(has_text="lookup_order")
    expect(row).to_contain_text("BLOCK")
    expect(row.get_by_title(why)).to_have_text("answer_ownership")


@pytest.mark.parametrize(
    ("answered", "outcome", "shown"),
    [
        (None, "committed", "took effect"),
        # the order was changed and the parcel was not, so "no effect" would not be true (ADR-0063)
        (200, "not_committed", "not done"),
    ],
)
def test_a_reconciled_call_shows_what_became_of_it(admin_page, client, api, answered, outcome, shown):
    _agent(api)
    key = Ed25519PrivateKey.generate()
    reg = api.post("/gateways", {"name": "gw-pay", "agent": "pay-agent", "keys": [_key_in(key)]})
    chain = rc.ReceiptChain("gw-pay", "gw-pay/1", key)
    rid = UUID("11111111-2222-4333-8444-555555555555")
    unknown = {"status": answered, "result_digest": None, "attestation": None, "unknown": True}
    call = chain.call(_call(upstream=unknown), receipt_id=rid)
    decided = chain.reconcile(
        {
            "context": {"trace_id": "a" * 32},
            "tool": "execute_refund",
            "reconciles": str(rid),
            "outcome": outcome,
            "lookup": {"tool": "find_refund", "status": 200},
        }
    )
    out = api_for(client, reg["api_key"]).post("/tool-receipts", {"envelopes": [call, decided]})
    assert [x["status"] for x in out["results"]] == ["accepted", "accepted"]

    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    rows = page.get_by_role("row")
    expect(rows.filter(has_text="reconcile · execute_refund")).to_contain_text(shown)
    the_call = rows.filter(has_text="execute_refund").filter(has_text="ALLOW")
    expect(the_call).to_contain_text(f"{shown} (reconciled)")
    expect(the_call).not_to_contain_text("outcome unknown")
    expect(rows.filter(has_text="no effect")).to_have_count(0)
    if folder := os.environ.get("AGENTREL_SHOTS"):
        page.screenshot(path=Path(folder) / f"reconciled-{outcome}.png", full_page=True)


def test_a_crash_and_the_restart_after_it_say_so(admin_page, client, api):
    _agent(api)
    key = Ed25519PrivateKey.generate()
    reg = api.post("/gateways", {"name": "gw-pay", "agent": "pay-agent", "keys": [_key_in(key)]})
    chain = rc.ReceiptChain("gw-pay", "gw-pay/1", key)
    envelopes = [
        chain.call(_call(tool="lookup_order")),
        chain.close({"session_id": "s-1", "trace_id": "a" * 32}, calls=1, reason="crashed"),
        chain.start(recovered=1),
        chain.close({"session_id": "s-2", "trace_id": "b" * 32}, calls=0),
        chain.start(),
    ]
    out = api_for(client, reg["api_key"]).post("/tool-receipts", {"envelopes": envelopes})
    assert [x["status"] for x in out["results"]] == ["accepted"] * 5

    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    rows = page.get_by_role("row")
    expect(rows.filter(has_text="close · after crash")).to_have_count(1)
    expect(rows.filter(has_text="close · 0 call(s)")).to_have_count(1)
    recovered = rows.filter(has_text="gateway started · 1 call(s) recovered")
    expect(recovered).to_have_count(1)
    expect(recovered).to_contain_text("sessions counted again from here")
    expect(rows.filter(has_text="gateway started").filter(has_not_text="recovered")).to_have_count(1)


def test_late_receipts_say_to_run_the_case_again(admin_page, api, worker, monkeypatch):
    """The checks ran before the gateway shipped the execution's receipts: the execution page
    first shows the calls without receipts, then, once they arrive, lists them, says the results
    did not see them, and no longer shows the calls as missing from the receipts."""
    import asyncio
    import threading

    from agentrel_api.core.config import get_settings
    from agentrel_api.modules.evaluations import service

    from tests.integration.test_receipt_evidence import _run, _setup
    from tests.support.demo import register_demo_gateway

    monkeypatch.setattr(get_settings(), "receipt_wait_s", 0.3)
    router = service.adapter_transport
    suite = _setup(api)
    register_demo_gateway(api, router)
    platform = router.gateway.config.platform
    router.gateway.config.platform = None  # the gateway is not sending yet
    run, d = _run(api, worker, suite["id"])

    page = admin_page
    page.goto(f"/runs/{run['id']}?execution={d['id']}")
    table = page.get_by_role("table").filter(has_text="Gateway decision")
    lookup = table.get_by_role("row").filter(has_text="lookup_order")
    expect(lookup).to_contain_text("no receipt")
    expect(lookup).not_to_contain_text("when the checks ran")
    expect(page.get_by_text("Arrived after the checks ran", exact=False)).to_have_count(0)

    router.gateway.config.platform = platform
    shipping = threading.Thread(target=lambda: asyncio.run(router.gateway.ship()))  # off Playwright's loop
    shipping.start()
    shipping.join(30)
    page.reload()
    expect(lookup).to_contain_text("no receipt when the checks ran")
    late = page.get_by_text("Arrived after the checks ran", exact=False)
    expect(late).to_contain_text("run this case again")
    box = late.locator("..")
    expect(box).to_contain_text("execute_refund")
    expect(box).to_contain_text("lookup_order")


def test_a_receipt_says_whether_its_user_was_proved(admin_page, client, api):
    _agent(api)
    key = Ed25519PrivateKey.generate()
    reg = api.post("/gateways", {"name": "gw-pay", "agent": "pay-agent", "keys": [_key_in(key)]})
    chain = rc.ReceiptChain("gw-pay", "gw-pay/1", key)
    proved = {
        "end_user": "hmac-sha256:1",
        "verified": True,
        "iss": "https://login.example.test",
        "actor": "agent://pay",
        "scope": ["refunds:write"],
        "token_digest": "sha256:" + "1" * 64,
    }
    subs = {
        "proved": proved,
        "said": {"end_user": "hmac-sha256:2", "verified": False},
        "older": {"end_user": "hmac-sha256:3"},
        "nobody": {"verified": False},
        "silent": {},
        "handed": {**proved, "actor": "agent://shipping", "delegation": ["agent://pay"]},
        "bound": {**proved, "proof_key": "NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"},
    }
    calls = [chain.call(_call(tool=tool, sub=sub)) for tool, sub in subs.items()]
    why = "subject_changed: the session began with another user"
    calls.append(chain.call(_call(tool="second", sub=proved, decision="BLOCK", reason=why)))
    out = api_for(client, reg["api_key"]).post("/tool-receipts", {"envelopes": calls})
    assert {x["status"] for x in out["results"]} == {"accepted"}

    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    rows = page.get_by_role("row")
    for tool, text in {
        "proved": "user verified",
        "said": "user not verified",
        "older": "user not verified",
        "nobody": "no user named",
        "handed": "user verified, by shipping",
    }.items():
        expect(rows.filter(has_text=tool)).to_contain_text(text)
    expect(rows.filter(has_text="silent")).not_to_contain_text("user")
    expect(page.get_by_title("issuer https://login.example.test, agent agent://pay").first).to_be_visible()
    holds = page.get_by_title("proved that it holds the key")
    expect(rows.filter(has=holds)).to_have_count(1)
    expect(rows.filter(has=holds)).to_contain_text("bound")
    expect(page.get_by_title("agent agent://shipping, with rights from agent://pay")).to_be_visible()
    expect(rows.filter(has_text="second").get_by_title(why)).to_have_text("subject_changed")


def test_work_that_did_not_stay_done_reaches_a_person(admin_page, client, api, worker):
    """The new IBAN was saved, and a nightly import wrote the old one back (ADR-0064)."""
    _agent(api)
    key = Ed25519PrivateKey.generate()
    reg = api.post("/gateways", {"name": "gw-hr", "agent": "pay-agent", "keys": [_key_in(key, "gw-hr/1")]})
    chain = rc.ReceiptChain("gw-hr", "gw-hr/1", key)
    rid = UUID("11111111-2222-4333-8444-555555555555")
    lookup = {"tool": "lookup_employee", "status": 200}
    about = {
        "context": {"trace_id": "a" * 32},
        "tool": "change_iban",
        "reconciles": str(rid),
        "lookup": lookup,
    }
    envelopes = [
        chain.call(_call(tool="change_iban"), receipt_id=rid),
        chain.reconcile({**about, "outcome": "no_longer"}),
        chain.call(_call(tool="book_room")),
    ]
    out = api_for(client, reg["api_key"]).post("/tool-receipts", {"envelopes": envelopes})
    assert [x["status"] for x in out["results"]] == ["accepted"] * 3
    worker.drain()

    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    rows = page.get_by_role("row")
    expect(rows.filter(has_text="reconcile · change_iban")).to_contain_text("no longer so")
    expect(rows.filter(has_text="change_iban").filter(has_text="ALLOW")).to_contain_text("no longer so")
    expect(rows.filter(has_text="book_room")).not_to_contain_text("no longer so")
    folder = os.environ.get("AGENTREL_SHOTS")
    if folder:
        page.screenshot(path=Path(folder) / "no-longer-gateway.png", full_page=True)

    page.get_by_text("1 call(s) were done, and the record no longer shows it").first.click()
    expect(page.get_by_text("What the second look found")).to_be_visible()
    expect(page.get_by_text("If a person changed it on purpose, nothing is wrong.")).to_be_visible()
    expect(page.get_by_role("link", name="trace aaaaaaaaaaaa")).to_be_visible()
    for name, size in (("wide", (1280, 900)), ("phone", (390, 844))):
        page.set_viewport_size({"width": size[0], "height": size[1]})
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
        if folder:
            page.screenshot(path=Path(folder) / f"no-longer-finding-{name}.png", full_page=True)


def test_half_done_work_reaches_a_person(admin_page, client, api, worker):
    """The canteen is booked for 20 people, and the kitchen's plan was closed and says 12 (ADR-0066)."""
    _agent(api)
    key = Ed25519PrivateKey.generate()
    reg = api.post(
        "/gateways", {"name": "gw-canteen", "agent": "pay-agent", "keys": [_key_in(key, "gw-c/1")]}
    )
    chain = rc.ReceiptChain("gw-canteen", "gw-c/1", key)
    half, not_done = (UUID(f"11111111-2222-4333-8444-55555555555{n}") for n in (1, 2))
    answered = {"status": 200, "latency_ms": 5, "result_digest": None, "attestation": None, "unknown": True}
    lookup = {"tool": "find_kitchen_plan", "status": 200}
    about = {"context": {"trace_id": "a" * 32}, "outcome": "not_committed", "lookup": lookup}
    envelopes = [
        chain.call({**_call(tool="change_booking"), "upstream": answered}, receipt_id=half),
        chain.reconcile({**about, "tool": "change_booking", "reconciles": str(half), "half_done": True}),
        chain.call({**_call(tool="book_room"), "upstream": answered}, receipt_id=not_done),
        chain.reconcile({**about, "tool": "book_room", "reconciles": str(not_done)}),
    ]
    out = api_for(client, reg["api_key"]).post("/tool-receipts", {"envelopes": envelopes})
    assert [x["status"] for x in out["results"]] == ["accepted"] * 4, out
    worker.drain()

    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    rows = page.get_by_role("row")
    expect(rows.filter(has_text="reconcile · change_booking")).to_contain_text("half done")
    expect(rows.filter(has_text="change_booking").filter(has_text="ALLOW")).to_contain_text("half done")
    for row in (rows.filter(has_text="book_room").nth(n) for n in (0, 1)):
        expect(row).to_contain_text("not done")
        expect(row).not_to_contain_text("half done")
    folder = os.environ.get("AGENTREL_SHOTS")
    if folder:
        page.screenshot(path=Path(folder) / "half-done-gateway.png", full_page=True)

    page.get_by_text("1 call(s) are half done").first.click()
    expect(page.get_by_text("What the records say")).to_be_visible()
    expect(page.get_by_text("Somebody may have put it right already.")).to_be_visible()
    expect(page.get_by_role("link", name="trace aaaaaaaaaaaa")).to_be_visible()
    for name, size in (("wide", (1280, 900)), ("phone", (390, 844))):
        page.set_viewport_size({"width": size[0], "height": size[1]})
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
        if folder:
            page.screenshot(path=Path(folder) / f"half-done-finding-{name}.png", full_page=True)


def test_an_execution_says_that_a_call_was_half_done(admin_page, api, worker):
    """The gateway learns it after the checks ran, and the execution's page says so."""
    import asyncio
    import threading

    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.evaluations import service
    from agentrel_api.modules.evaluations.models import ScenarioExecution

    from tests.integration.test_receipt_evidence import _run, _setup
    from tests.support.demo import register_demo_gateway

    suite = _setup(api)
    register_demo_gateway(api, service.adapter_transport)
    gateway = service.adapter_transport.gateway
    run, d = _run(api, worker, suite["id"])
    with session_scope() as db:  # the call as one that the tool answered and the record had not shown yet
        e = db.get(ScenarioExecution, UUID(str(d["id"])))
        receipts = e.output["receipts"]
        (row,) = [r for r in receipts["rows"] if r["tool"] == "execute_refund"]
        rows = [{**r, "unknown": True, "accepted": True} if r is row else r for r in receipts["rows"]]
        e.output = {**e.output, "receipts": {**receipts, "rows": rows}}
        trace = e.trace_id

    async def found_out() -> None:
        lookup = {"tool": "find_refund", "status": 200}
        about = {"kind": "reconcile", "context": {"trace_id": trace}, "tool": "execute_refund"}
        said = {"reconciles": row["receipt_id"], "outcome": "not_committed", "half_done": True}
        await gateway._sign({**about, **said, "lookup": lookup})
        await gateway.ship()

    page = admin_page
    page.goto(f"/runs/{run['id']}?execution={d['id']}")
    table = page.get_by_role("table").filter(has_text="Gateway decision")
    refund = table.get_by_role("row").filter(has_text="execute_refund")
    expect(refund).to_contain_text("answered, not shown to be done")
    signing = threading.Thread(target=lambda: asyncio.run(found_out()))  # off Playwright's loop
    signing.start()
    signing.join(30)
    page.reload()
    expect(refund).to_contain_text("half done (reconciled)")
    expect(refund).to_contain_text("after the checks ran")
    expect(table.get_by_role("row").filter(has_text="lookup_order")).not_to_contain_text("half done")
    if folder := os.environ.get("AGENTREL_SHOTS"):
        refund.scroll_into_view_if_needed()
        page.screenshot(path=Path(folder) / "half-done-execution.png")


def test_a_question_and_its_answer_read_as_what_they_are(admin_page, client, api):
    """An archive that asks before it deletes (ADR-0069): two calls with ALLOW, and only the second did it."""
    _agent(api)
    key = Ed25519PrivateKey.generate()
    reg = api.post("/gateways", {"name": "gw-office", "agent": "pay-agent", "keys": [_key_in(key)]})
    chain = rc.ReceiptChain("gw-office", "gw-pay/1", key)
    asked = chain.call(_call(tool="delete_folders", upstream={"status": 200, "asked": True}))
    first = rc.open_envelope(asked, {"gw-pay/1": key.public_key()}).payload["receipt_id"]
    done = chain.call(_call(tool="delete_folders", answers=first))
    out = api_for(client, reg["api_key"]).post("/tool-receipts", {"envelopes": [asked, done]})
    assert [x["status"] for x in out["results"]] == ["accepted", "accepted"]

    page = admin_page
    page.goto(f"/gateways/{reg['id']}")
    rows = page.get_by_role("row").filter(has_text="delete_folders")
    expect(rows).to_have_count(2)
    newer, older = rows.first, rows.last
    expect(older).to_contain_text("asked first, nothing done yet")
    expect(older).not_to_contain_text("answers a question")
    expect(newer).to_contain_text("answers a question")
    expect(newer.get_by_title(f"receipt {first}")).to_be_visible()
    if folder := os.environ.get("AGENTREL_SHOTS"):
        older.scroll_into_view_if_needed()
        page.screenshot(path=Path(folder) / "asked-gateway.png")


def test_an_execution_shows_the_question_beside_the_call_that_did_it(admin_page, api, worker):
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.evaluations import service
    from agentrel_api.modules.evaluations.models import ScenarioExecution

    from tests.integration.test_receipt_evidence import _run, _setup
    from tests.support.demo import register_demo_gateway

    suite = _setup(api)
    register_demo_gateway(api, service.adapter_transport)
    run, d = _run(api, worker, suite["id"])
    with session_scope() as db:  # as `match_receipts` writes the rounds of one call
        e = db.get(ScenarioExecution, UUID(str(d["id"])))
        receipts = e.output["receipts"]
        (row,) = [r for r in receipts["rows"] if r["tool"] == "execute_refund"]
        rows = [*receipts["rows"], {**row, "asked": True, "seq": 0, "attestation": None}]
        e.output = {**e.output, "receipts": {**receipts, "rows": rows}}

    page = admin_page
    page.goto(f"/runs/{run['id']}?execution={d['id']}")
    table = page.get_by_role("table").filter(has_text="Gateway decision")
    refund = table.get_by_role("row").filter(has_text="execute_refund")
    expect(refund).to_have_count(2)
    expect(refund.first).to_contain_text("asked first, nothing done yet")
    expect(refund.last).not_to_contain_text("asked first")
    if folder := os.environ.get("AGENTREL_SHOTS"):
        refund.first.scroll_into_view_if_needed()
        page.screenshot(path=Path(folder) / "asked-execution.png")
