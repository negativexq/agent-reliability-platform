"""The same through the gateway: what reaches the backend when a rule is about an argument that may be
left out."""

import json

import httpx
from cs_demo import backend as cs_backend

from tests.unit.test_gateway import call, reset, run
from tests.unit.test_gateway_mcp import env, make  # noqa: F401 - fixture

RULE = {
    "authentication": "none",
    "labels": ["changes_state"],
    "arguments": {"properties": {"reason": {}, "customer_id": {}}, "additionalProperties": False},
    "constraints": [{"arg": "customer_id", "op": "in", "value": ["C-1001"], "if_given": True}],
}


async def _tickets(sid: str) -> list:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cs_backend.app), base_url="http://b") as c:
        return [t["customer_id"] for t in (await c.get(f"/sandboxes/{sid}/state")).json()["escalations"]]


@run
async def test_only_a_customer_that_is_named_has_to_be_the_right_one(env):  # noqa: F811
    gw, _ = make(env, policy_tools={"escalate_to_human": RULE})
    await reset("given-1")
    for args, status, rule in (
        ({}, 200, None),
        ({"customer_id": "C-1001"}, 200, None),
        ({"customer_id": "C-2002"}, 403, "business_constraint:customer_id"),
        ({"customer_id": None}, 403, "business_constraint:customer_id"),
        ({"Customer_id": "C-2002"}, 403, "argument_schema"),
    ):
        a = await call(gw, "given-1", "escalate_to_human", {"reason": "help", **args})
        assert a.status == status, (args, a.body)
        if rule:
            assert json.loads(a.body)["error"]["rule"] == rule
    assert await _tickets("given-1") == [None, "C-1001"]
