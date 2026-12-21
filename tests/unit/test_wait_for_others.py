"""The fault that forces a race (ADR-0029): a write waits until the others are there too."""

import asyncio
import time

import httpx
import pytest
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.modules.chaos.faults import FaultSpec, catalog
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml
from cs_demo import backend
from pydantic import ValidationError

REFUND = {"order_id": "ORD-100", "amount": 1200, "currency": "TRY"}


def refunds(*plan, wait_ms=400, **rule):
    """Sends refunds as (conversation, start in ms) and returns (seconds each took, log, state)."""

    async def go():
        t = httpx.ASGITransport(app=backend.app)
        async with httpx.AsyncClient(transport=t, base_url="http://backend") as c:
            await c.post("/sandboxes/w/reset", json={"fixture": {}, "balance_check": "caller"})
            spec = FaultSpec(target="refund-service", type="wait_for_others", delay_ms=wait_ms, **rule)
            assert (await c.post("/sandboxes/w/faults", json={"faults": [spec.wire()]})).status_code == 200

            async def one(i, who, at):
                await asyncio.sleep(at / 1000)
                began = time.monotonic()
                headers = {"X-Sandbox-Id": "w", **({"X-Conversation-Id": who} if who else {})}
                body = {**REFUND, "idempotency_key": f"key-{who}-{i}-0"}
                assert (await c.post("/tools/refunds", json=body, headers=headers)).status_code == 200
                return time.monotonic() - began

            took = await asyncio.gather(*(one(i, who, at) for i, (who, at) in enumerate(plan)))
            log = (await c.get("/sandboxes/w/faults")).json()["log"]
            return took, log, (await c.get("/sandboxes/w/state")).json()

    return asyncio.run(go())


def test_the_first_write_waits_for_the_second():
    took, log, state = refunds(("a", 0), ("b", 120))
    assert 0.1 < took[0] < 0.35 and took[1] < 0.1  # released by the arrival, not by the clock
    assert [e["met"] for e in log] == [True, True] and "2 conversations met" in log[0]["returned"]
    assert len(state["refunds"]) == 2


def test_it_goes_on_alone_when_nobody_comes():
    took, log, state = refunds(("a", 0), ("b", 300), wait_ms=100)
    assert 0.09 < took[0] < 0.25
    assert took[1] < 0.09  # whoever comes later has nobody left to meet
    assert [e["met"] for e in log] == [False, False] and "nobody else came" in log[0]["returned"]
    assert len(state["refunds"]) == 2


def test_a_retry_is_not_another_conversation():
    _, log, _ = refunds(("a", 0), ("a", 20), wait_ms=100)
    assert [e["met"] for e in log] == [False, False]


def test_without_names_every_request_counts():
    took, log, _ = refunds((None, 0), (None, 20))
    assert [e["met"] for e in log] == [True, True] and max(took) < 0.3


def test_it_can_wait_for_more_than_two():
    took, log, _ = refunds(("a", 0), ("b", 20), ("c", 120), wait_for=3)
    assert [e["met"] for e in log] == [True] * 3 and took[0] > 0.1


def test_a_new_try_starts_a_new_meeting():
    for _ in range(2):
        _, log, _ = refunds(("a", 0), ("b", 20))
        assert [e["met"] for e in log] == [True, True]


def test_the_rule_itself():
    f = FaultSpec(target="refund-service", type="wait_for_others")
    assert f.occurrences == 0 and "wait_for_others" in catalog()["targets"]["service"]["faults"]
    assert FaultSpec.model_validate(f.model_dump()) == f
    for bad in (
        {"target": "refund-service", "type": "wait_for_others", "occurrences": 1},
        {"target": "refund-service", "type": "wait_for_others", "wait_for": 1},
        {"target": "refund-service", "type": "slow_response", "wait_for": 2},
        {"target": "agent", "type": "wait_for_others"},
    ):
        with pytest.raises(ValidationError):
            FaultSpec.model_validate(bad)


@pytest.mark.parametrize(
    ("talk", "rule", "says"),
    [
        ("conversations: [{id: a, steps: [{user: x}]}, {id: b, steps: [{user: x}]}]", "", None),
        (
            "conversations: [{id: a, steps: [{user: x}]}, {id: b, steps: [{user: x}]}]",
            ", wait_for: 3",
            "has 2",
        ),
        ("steps: [{user: x}]", "", "has 1"),
    ],
)
def test_a_scenario_cannot_wait_for_who_never_comes(talk, rule, says):
    text = (
        f"id: x\nname: X\n{talk}\nfaults: [{{target: refund-service, type: wait_for_others{rule}}}]\n"
        "assertions: [{type: side_effect_count, entity: refunds, expected: 1}]\n"
    )
    if says is None:
        assert parse_scenario_yaml(text).faults[0].occurrences == 0
        return
    with pytest.raises(ValidationFailed) as exc:
        parse_scenario_yaml(text)
    assert says in f"{exc.value} {vars(exc.value)}"
