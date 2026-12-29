"""What a tool's answer shows when the work is done (`answer`, ADR-0054), said once, in the tool's definition.
The agent, the receipt and the platform's checks all go by it."""

import json

import httpx
import pytest
import yaml
from agentrel_gateway.config import ConfigError

from tests.unit.test_gateway import CONFIG, call, chain_ok, run
from tests.unit.test_gateway_accepted import NOTHING, Bank, later
from tests.unit.test_gateway_mcp import agent, env, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import last, refund, start


def shows(field: str = "status", done=("completed",), failed=(), reconcile: bool = False) -> dict:
    tools = yaml.safe_load(CONFIG.read_text())["tools"]
    tools["execute_refund"]["answer"] = {"field": field, "done": list(done), "failed": list(failed)}
    if not reconcile:
        del tools["execute_refund"]["reconcile"]
    return tools


async def answered(env, sid: str, answer: httpx.Response, tools: dict):  # noqa: F811
    gw, _ = make(env, tools=tools)
    await start(gw, sid)
    bank = Bank(gw, answer)
    return gw, bank, await call(gw, sid, "execute_refund", refund())


OK = {"field": "ok", "done": ["true"], "failed": ["false"]}
EACH = {"field": "orders.status", "done": ["cancelled"], "failed": ["shipped"]}
ECHO = {"field": "refund.amount", "done": ["{amount}"]}


def each(*states):
    return {"orders": [{"status": s} for s in states]}


@pytest.mark.parametrize(
    ("rule", "body", "status"),
    [
        (OK, {"ok": True}, 200),
        (OK, {"ok": False, "reason": "a photo is needed"}, 422),
        (OK, {}, 202),
        (OK, [], 202),
        (OK, None, 202),
        (OK, {"ok": "maybe"}, 202),
        (OK, {"okay": True}, 202),  # renamed
        (EACH, each("cancelled", "cancelled"), 200),
        (EACH, each("cancelled", "shipped"), 202),  # a part: neither done nor refused
        (EACH, each("shipped", "shipped"), 422),
        (EACH, each(), 202),
        (EACH, {"orders": [{"status": "cancelled"}, {}]}, 202),
        (ECHO, {"refund": {"amount": 1000.0}}, 200),  # what the call asked for
        (ECHO, {"refund": {"amount": 1000}}, 200),
        (ECHO, {"refund": {"amount": "1000.00"}}, 200),  # some write amounts as text
        (ECHO, {"refund": {"amount": 10.0}}, 202),
        (ECHO, {"refund": {"amount": None}}, 202),
        ({**ECHO, "done": ["{no_such_argument}"]}, {"refund": {"amount": None}}, 202),
    ],
)
@run
async def test_the_agent_the_receipt_and_the_record_say_the_same(env, rule, body, status):  # noqa: F811
    said = httpx.Response(200, json=body)
    gw, _, a = await answered(env, f"shows-{status}", said, shows(**rule))
    assert a.status == status and a.body == said.content  # the tool's own words stay
    up = last(gw)["upstream"]
    assert up["status"] == 200  # what the tool really answered
    assert (up.get("unknown", False), up.get("tool_error", False)) == (status == 202, status == 422)
    session = next(iter(gw.sessions.values()))
    # a refused call was not carried out: the agent may try again
    assert session.carried_out == ({} if status == 422 else {"execute_refund:idem-0001": status == 200})
    chain_ok(gw)


@pytest.mark.parametrize(
    "answer", [httpx.Response(204), httpx.Response(200, content=b"OK"), httpx.Response(200, content=b"")]
)
@run
async def test_an_answer_that_says_nothing_shows_nothing(env, answer):  # noqa: F811
    gw, _, a = await answered(env, "shows-empty", answer, shows())
    assert a.status == 202 and last(gw)["upstream"]["unknown"] is True


@run
async def test_without_a_lookup_nobody_is_asked_and_the_call_stays_open(env):  # noqa: F811
    """The platform asks a person after a day, as for every call nobody could decide."""
    gw, _, _ = await answered(env, "shows-open", later(200), shows())
    first = last(gw)
    assert "does not show that the work is done" in first["reason"]
    assert gw.health()["unresolved"] == 0 and await gw.reconcile() == NOTHING


@run
async def test_what_a_tool_refused_is_an_error_whatever_code_it_had(env):  # noqa: F811
    gw, _, a = await answered(env, "shows-code", later(200, status="failed"), shows(failed=["failed"]))
    assert a.status == 422 and "says that it did not do it" in last(gw)["reason"]
    # a code that says it already is passed on as it is
    gw, _, a = await answered(env, "shows-409", later(409, status="completed"), shows())
    assert a.status == 409 and "tool_error" not in last(gw)["upstream"]


@pytest.mark.parametrize(("body", "blocks", "error"), [({}, 2, False), ({"status": "completed"}, 1, False),
                                                       ({"status": "failed"}, 1, True)])  # fmt: skip
@run
async def test_over_mcp_it_is_said_in_words(env, body, blocks, error):  # noqa: F811
    gw, _ = make(env, tools=shows(failed=["failed"]))
    await start(gw, "shows-mcp")
    Bank(gw, httpx.Response(200, json=body))
    async with agent(gw, "shows-mcp") as client:
        got = await client.call_tool("execute_refund", refund())
    assert json.loads(got.content[0].text) == got.structured_content == body
    assert len(got.content) == blocks and bool(got.is_error) is error
    if blocks == 2:
        assert "does not show that the work is done" in got.content[1].text


@pytest.mark.parametrize("done", [["KB-1", "KB-2", "KB-3", "KB-4", "KB-5"], ["other"]])
@pytest.mark.parametrize("failed", [False, True])
@run
async def test_the_result_of_an_mcp_server_too(env, done, failed):  # noqa: F811
    servers = yaml.safe_load(CONFIG.read_text())["mcp_servers"]
    rule = {"field": "documents.id", "done": ["x"] if failed else done, "failed": done if failed else []}
    servers["helpdesk"]["tools"]["search_knowledge_base"] = {"answer": rule}
    gw, _ = make(env, mcp_servers=servers)
    await start(gw, "shows-srv", look=False)
    async with agent(gw, "shows-srv") as client:
        got = await client.call_tool("search_knowledge_base", {"query": "iade kosullari"})
    known = done != ["other"]
    assert bool(got.is_error) is (known and failed)
    assert ("does not show" in got.content[-1].text) is (not known)
    up = last(gw)["upstream"]
    assert (up.get("unknown", False), up.get("tool_error", False)) == (not known, known and failed)


@pytest.mark.parametrize("declared", [False, True])
def test_the_log_names_the_tools_whose_answer_says_nothing(env, caplog, declared):  # noqa: F811
    tools = shows()
    if not declared:
        del tools["execute_refund"]["answer"]
    make(env, tools=tools)
    (line,) = [r.getMessage() for r in caplog.records if "any good answer counts" in r.getMessage()]
    assert ("execute_refund" in line) is not declared
    assert "cancel_order" in line and "lookup_order" not in line  # one line for all that change something


def test_a_rule_that_cannot_be_meant_is_refused(env):  # noqa: F811
    both = shows(failed=["completed"])
    with pytest.raises((ConfigError, ValueError), match="cannot be done and failed"):
        make(env, tools=both)
    reads = shows()
    reads["lookup_order"]["answer"] = {"field": "status", "done": ["x"]}
    with pytest.raises((ConfigError, ValueError), match="answer is for tools that change something"):
        make(env, tools=reads)
