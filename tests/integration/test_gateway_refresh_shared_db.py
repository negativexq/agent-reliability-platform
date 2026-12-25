"""ADR-0049 with ADR-0046: facts read again before a change, at gateways that share a session in PostgreSQL.
What a session did is shared, its facts are not."""

import asyncio
import json

import pytest

from tests.conftest import DB_OK
from tests.integration.test_gateway_shared_db import empty, pair  # noqa: F401 - fixtures
from tests.unit.test_gateway import call, reset, run
from tests.unit.test_gateway_mcp import env, helpdesk  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import (
    BOTH,
    FRESH,
    ORDER,
    VERIFY,
    elsewhere,
    last,
    looked_up,
    lose_the_answer,
    refund,
    refunded,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DB_OK, reason="PostgreSQL not reachable (run `make db`)"),
]


async def two(pair, sid: str, look: bool = True):  # noqa: F811
    both = pair(facts=FRESH)
    await reset(sid, "legacy", balance_check="caller")
    for gw in both:
        assert (await call(gw, sid, "verify_customer", VERIFY)).status == 200
        if look:
            assert (await call(gw, sid, "lookup_order", ORDER)).status == 200
            assert (await call(gw, sid, "get_refund_policy")).status == 200
    return both


@run
async def test_neither_gateway_decides_with_what_it_read_before(pair):  # noqa: F811
    a, b = await two(pair, "rdb-1")
    await elsewhere("rdb-1")
    for gw in (a, b):
        assert (await call(gw, "rdb-1", "execute_refund", refund())).status == 403
        assert "exceeds the refundable remainder" in last(gw)["reason"] and looked_up(gw) == BOTH
    assert await refunded("rdb-1") == 1000.0


@pytest.mark.parametrize("answered", [True, False])
@run
async def test_a_retry_at_the_other_gateway(pair, answered):  # noqa: F811
    a, b = await two(pair, "rdb-2")
    if not answered:
        lose_the_answer(a, happens=True)
    first = await call(a, "rdb-2", "execute_refund", refund())
    assert first.status == (200 if answered else 504)
    again = await call(b, "rdb-2", "execute_refund", refund())
    assert again.status == 200 and json.loads(again.body)["duplicate"] is True
    assert looked_up(b) == ["find_refund"] and await refunded("rdb-2") == 1000.0


@run
async def test_a_retry_at_a_gateway_that_never_saw_the_order(pair):  # noqa: F811
    """It cannot know what the first try was decided with. It refuses, and says that the refund was made."""
    a, b = await two(pair, "rdb-3", look=False)
    assert (await call(a, "rdb-3", "execute_refund", refund())).status == 200
    assert (await call(b, "rdb-3", "execute_refund", refund())).status == 403
    assert last(b)["reason"].endswith("an earlier call with this idempotency key was carried out")
    assert await refunded("rdb-3") == 1000.0


@run
async def test_a_retry_at_the_other_gateway_of_a_refund_that_never_arrived(pair):  # noqa: F811
    a, b = await two(pair, "rdb-4")
    lose_the_answer(a, happens=False)
    assert (await call(a, "rdb-4", "execute_refund", refund())).status == 504
    await elsewhere("rdb-4")
    assert (await call(b, "rdb-4", "execute_refund", refund())).status == 403
    assert looked_up(b) == ["find_refund", *BOTH] and await refunded("rdb-4") == 1000.0


@run
async def test_the_same_and_other_refunds_at_both_gateways_at_once(pair):  # noqa: F811
    a, b = await two(pair, "rdb-5")
    keys = ["idem-0001", "idem-0001", "idem-0002", "idem-0003"]
    calls = [call(gw, "rdb-5", "execute_refund", refund(key=k)) for gw in (a, b) for k in keys]
    said = [r.status for r in await asyncio.gather(*calls)]
    assert set(said) <= {200, 403} and 200 in said and await refunded("rdb-5") == 1000.0
