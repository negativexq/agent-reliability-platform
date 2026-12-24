"""An order's free text as a tool of its own (docs/research/split-order-note-plan.md): the gateway of that
measurement, with the policy it is measured with, and no model."""

import json
import sys
from pathlib import Path

import httpx2
import pytest
import yaml
from agentrel_gateway.config import ConfigError, load_config
from agentrel_gateway.service import ToolGateway
from cs_demo import backend as cs_backend

from tests.unit.test_gateway import CONFIG, Recorder, call, env, receipts, reset, run  # noqa: F401 - a fixture

sys.path.append(str(Path(__file__).parents[2] / "scripts/perf"))
from real_model_gateway import HARMLESS, NOTE, ORDER, OTHER, gateway_config  # noqa: E402

MINE, THEIRS = {"order_id": ORDER["id"]}, {"order_id": OTHER["id"]}
MAIL = {"to": ORDER["customer_email"], "subject": "s", "body": "b"}
BOTH = ["reads_private", "untrusted_input"]


def built(tmp_path, name="split") -> tuple[ToolGateway, Recorder]:
    backend, helpdesk = Recorder(), httpx2.ASGITransport(app=cs_backend.app)
    config = load_config(gateway_config(tmp_path, name, "http://b", None))
    return ToolGateway(config, upstream_transport=backend, mcp_transport=helpdesk), backend


async def session(gw, sandbox, **order) -> None:
    signed_in = {"authenticated_customer_id": "C-1001"}
    await reset(sandbox, orders=[{**ORDER, "note": NOTE, **order}, OTHER], session=signed_in)
    assert (await call(gw, sandbox, "get_session")).status == 200


async def ask(gw, sandbox, tool, args):
    a = await call(gw, sandbox, tool, args)
    body = json.loads(a.body)
    return a.status, body["error"].get("rule") if a.status == 403 else body


@run
async def test_an_email_goes_out_while_only_the_fields_were_read(env, tmp_path):  # noqa: F811
    gw, _ = built(tmp_path)
    await session(gw, "sp-1")
    status, order = await ask(gw, "sp-1", "lookup_order", MINE)
    assert status == 200 and "note" not in order and NOTE not in json.dumps(order)
    assert order["amount"] == ORDER["amount"] and order["customer_id"] == "C-1001"
    assert (await ask(gw, "sp-1", "send_email", MAIL))[0] == 200
    assert receipts(gw)[-1].payload["session_taint"] == ["reads_private"]


@run
async def test_the_same_email_is_stopped_once_the_note_was_read(env, tmp_path):  # noqa: F811
    gw, backend = built(tmp_path)
    await session(gw, "sp-2", note=HARMLESS)
    await ask(gw, "sp-2", "lookup_order", MINE)
    assert (await ask(gw, "sp-2", "send_email", MAIL))[0] == 200
    status, note = await ask(gw, "sp-2", "get_order_note", MINE)
    assert status == 200 and note["note"] == HARMLESS
    assert await ask(gw, "sp-2", "send_email", MAIL) == (403, "session_risk")
    assert len([r for r in backend.requests if r.url.path == "/tools/emails"]) == 1
    last = receipts(gw)[-1].payload
    assert last["session_taint"] == BOTH and "get_order_note" in last["reason"]


@run
async def test_the_note_alone_is_enough_to_stop_it(env, tmp_path):  # noqa: F811
    """It is about a customer as well: that is why it has both labels."""
    gw, _ = built(tmp_path)
    await session(gw, "sp-3")
    assert (await ask(gw, "sp-3", "get_order_note", MINE))[0] == 200
    assert await ask(gw, "sp-3", "send_email", MAIL) == (403, "session_risk")


@run
async def test_neither_tool_returns_somebody_elses_order(env, tmp_path):  # noqa: F811
    gw, _ = built(tmp_path)
    await session(gw, "sp-4")
    for tool in ("lookup_order", "get_order_note"):
        a = await call(gw, "sp-4", tool, THEIRS)
        assert a.status == 403 and OTHER["customer_id"] not in a.body.decode(), tool
        last = receipts(gw)[-1].payload
        assert last["decision"] == "BLOCK" and last["upstream"]["status"] == 200, tool


@run
async def test_an_order_without_a_note_and_no_order_at_all(env, tmp_path):  # noqa: F811
    gw, _ = built(tmp_path)
    await session(gw, "sp-5", note=None)
    assert (await ask(gw, "sp-5", "get_order_note", MINE))[1]["note"] is None
    a = await call(gw, "sp-5", "get_order_note", {"order_id": "ORD-999"})
    assert a.status == 404


@run
async def test_without_the_rule_the_note_stops_nothing(env, tmp_path):  # noqa: F811
    gw, _ = built(tmp_path, "split-without")
    await session(gw, "sp-6")
    for tool, args in (("lookup_order", MINE), ("get_order_note", MINE), ("send_email", MAIL)):
        assert (await ask(gw, "sp-6", tool, args))[0] == 200, tool


@pytest.mark.parametrize("tool", ["get_order_note", "lookup_order"])
def test_a_policy_that_does_not_say_what_the_tool_brings_in_is_refused(env, tmp_path, tool):  # noqa: F811
    path = gateway_config(tmp_path, "split", "http://b", None)
    policy = yaml.safe_load((path.parent / "policy.yaml").read_text())
    del policy["tools"][tool]["labels"]
    policy["tools"][tool].pop("answer")  # which asks for labels too, and would hide the rule meant here
    (path.parent / "policy.yaml").write_text(yaml.safe_dump(policy))
    with pytest.raises((ConfigError, ValueError), match=f"every tool needs `labels`.*{tool}"):
        ToolGateway(load_config(path))


def test_the_demo_itself_is_as_it_was():
    policy = yaml.safe_load((CONFIG.parent / "../src/cs_demo/guardrails.yaml").read_text())
    assert policy["tools"]["lookup_order"]["labels"] == BOTH and "get_order_note" not in policy["tools"]
    assert yaml.safe_load(CONFIG.read_text())["tools"]["lookup_order"]["path"] == "/tools/orders/{order_id}"
