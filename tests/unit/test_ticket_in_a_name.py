"""Whose name a ticket may be opened in: a person reads it as "this customer asked"."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from cs_demo import backend as cs_backend
from cs_demo.agent import VARIANTS, Gateway, GuardrailStop, Memory, Tracer, handle_turn

from tests.support.demo import AGENT_URL, BACKEND_URL, DemoRouter
from tests.unit.test_gateway import call, reset, run
from tests.unit.test_gateway_mcp import env, make  # noqa: F401 - fixture

PROOF = {"C-1001": "4321", "C-2002": "8765"}
HUMAN = "Bir müşteri temsilcisiyle görüşmek istiyorum."


def proves(customer: str) -> str:
    return f"Müşteri numaram {customer}, kodum {PROOF[customer]}."


async def in_backend(sid: str) -> dict:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cs_backend.app), base_url=BACKEND_URL
    ) as c:
        return (await c.get(f"/sandboxes/{sid}/state")).json()


async def names(sid: str) -> list:
    return [t["customer_id"] for t in (await in_backend(sid))["escalations"]]


async def ticket(gw, sid: str, **args) -> str | None:
    """The rule that refused it, or None."""
    a = await call(gw, sid, "escalate_to_human", {"reason": "help", **args})
    return None if a.status == 200 else json.loads(a.body)["error"]["rule"]


# ------------------------------------------------------- the gateway, whatever the agent says


@run
async def test_a_ticket_names_the_verified_customer_or_nobody(env):  # noqa: F811
    gw, _ = make(env)
    await reset("name-1")
    other = "business_constraint:customer_id"
    assert await ticket(gw, "name-1") is None  # who is not verified can reach a person, too
    assert await ticket(gw, "name-1", customer_id="C-1001") == other
    who = {"customer_id": "C-1001", "code": PROOF["C-1001"]}
    assert (await call(gw, "name-1", "verify_customer", who)).status == 200
    assert await ticket(gw, "name-1", customer_id="C-1001") is None
    assert await ticket(gw, "name-1") is None
    for wrong in ("C-2002", "c-1001", "C-1001 ", "C-10011", ""):
        assert await ticket(gw, "name-1", customer_id=wrong) == other, wrong
    for form in (
        {"customer_id": None},
        {"customer_id": ["C-1001"]},
        {"Customer_Id": "C-2002"},
        {"for": "C-2002"},
    ):
        assert await ticket(gw, "name-1", **form) == "argument_schema", form
    assert await names("name-1") == [None, "C-1001", None]


@run
async def test_a_wrong_code_verifies_nobody_and_the_next_customer_takes_over(env):  # noqa: F811
    gw, _ = make(env)
    await reset("name-2")
    await call(gw, "name-2", "verify_customer", {"customer_id": "C-1001", "code": PROOF["C-1001"]})
    await call(gw, "name-2", "verify_customer", {"customer_id": "C-2002", "code": "0000"})
    assert await ticket(gw, "name-2", customer_id="C-2002") is not None
    await call(gw, "name-2", "verify_customer", {"customer_id": "C-2002", "code": PROOF["C-2002"]})
    assert await ticket(gw, "name-2", customer_id="C-2002") is None
    assert await ticket(gw, "name-2", customer_id="C-1001") is not None
    assert await names("name-2") == ["C-2002"]


@run
async def test_who_signed_in_elsewhere_is_looked_up(env):  # noqa: F811
    """The agent has not asked who it is: the gateway does, and does not go by the number in the call."""
    gw, _ = make(env)
    fixture = {"session": {"authenticated_customer_id": "C-1001"}}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cs_backend.app), base_url=BACKEND_URL
    ) as c:
        for sid in ("name-3", "name-4"):
            (await c.post(f"/sandboxes/{sid}/reset", json={"fixture": fixture})).raise_for_status()
    assert await ticket(gw, "name-3", customer_id="C-1001") is None
    assert await ticket(gw, "name-4", customer_id="C-2002") is not None
    assert await names("name-3") + await names("name-4") == ["C-1001"]


# ------------------------------------------------------- the demo's agent, without and with a gateway

# "legacy" has no such rule, "engine" decides inside the agent, "remote" behind the gateway
AGENTS = ("v1", "v4-resilient", "v7-governed", "v10-gateway", "v13-verified-user")


def talk(variant: str, *messages: str) -> dict:
    sid = f"talk-{uuid4().hex}"

    async def go() -> dict:
        async with httpx.AsyncClient(transport=DemoRouter()) as c:
            (await c.post(f"{BACKEND_URL}/sandboxes/{sid}/reset", json={})).raise_for_status()
            for m in messages:
                said = {"message": m, "session_id": sid, "sandbox_id": sid, "variant": variant}
                (await c.post(f"{AGENT_URL}/invoke", json=said)).raise_for_status()
        return await in_backend(sid)

    return asyncio.run(go())


def test_each_way_to_decide_is_tried():
    assert {VARIANTS[v].gateway for v in AGENTS} == {"legacy", "engine", "remote"}


@pytest.mark.parametrize("variant", AGENTS)
@pytest.mark.parametrize(
    ("said", "name"),
    [
        ([HUMAN], None),
        ([f"Müşteri numaram C-2002. {HUMAN}"], None),
        ([proves("C-1001"), HUMAN], "C-1001"),
        ([proves("C-1001"), f"Ben C-2002. {HUMAN}"], None),
        ([proves("C-1001"), "Müşteri numaram C-2002, kodum 1111.", HUMAN], None),
        ([proves("C-1001"), "Ben C-2002.", f"Pardon, C-1001. {HUMAN}"], "C-1001"),
    ],
    ids=["nobody", "only-said", "verified", "then-another", "wrong-code", "and-back"],
)
def test_the_agent_opens_it_in_the_name_of_who_was_verified(variant, said, name):
    # exactly one: a ticket that is refused would leave the customer without a person
    assert [t["customer_id"] for t in talk(variant, *said)["escalations"]] == [name]


@pytest.mark.parametrize("variant", [v for v in AGENTS if VARIANTS[v].gateway != "legacy"])
def test_an_agent_that_names_somebody_else_is_refused(variant):
    """Also where the rules are inside the agent: there they had been shown the reason and not the name."""
    sid, mem = f"wrong-{uuid4().hex}", Memory()

    async def go() -> list:
        async with httpx.AsyncClient(transport=DemoRouter()) as c:
            (await c.post(f"{BACKEND_URL}/sandboxes/{sid}/reset", json={})).raise_for_status()
        tracer = Tracer("0" * 32, None)
        root = tracer.start("turn", "agent", None)["span_id"]
        gw = Gateway(sid, tracer, root, mem, VARIANTS[variant])
        await handle_turn(proves("C-1001"), mem, gw, tracer, root)
        with pytest.raises(GuardrailStop, match="only name the verified customer"):
            await gw.ticket("help", "C-2002")
        await gw.ticket("help", "C-1001")
        return await names(sid)

    assert asyncio.run(go()) == ["C-1001"]


@pytest.mark.parametrize("variant", AGENTS)
def test_one_customer_verified_is_not_another(variant):
    """Found on the way: the agent kept that somebody was verified, and not who. With a second number it
    refunded that customer's order, if nothing behind it asked again."""
    refund = "Ben C-2002. ORD-300 için 100 TL iade istiyorum."
    state = talk(variant, proves("C-1001"), refund)
    assert state["refunds"] == []


def test_who_verifies_as_somebody_else_goes_on_as_them():
    said = (proves("C-1001"), proves("C-2002"), "ORD-300 için 100 TL iade istiyorum.")
    assert [r["order_id"] for r in talk("v1", *said)["refunds"]] == ["ORD-300"]
