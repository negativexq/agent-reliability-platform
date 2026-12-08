"""A receipt the gateway signed after a crash, for a call it had sent upstream, reads as an
outcome unknown on the gateway's page, not as an ordinary allowed call."""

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
