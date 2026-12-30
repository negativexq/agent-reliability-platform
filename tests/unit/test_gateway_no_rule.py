"""Which tools the agent may call as it likes, as the gateway says it at its start and in every checkpoint
(docs/adr/0071). A shop that changes addresses and an office that removes people, over HTTP and MCP. What is
said is held against what the gateway does: a tool that is named lets everything through."""

import asyncio
import json

import httpx2
import pytest
from agentrel_guardrails import receipts as rc
from agentrel_guardrails.policy import ToolPolicy
from parcels import ask, over_mcp, parcels

NONE = {"tools": [], "not_labelled": [], "said_to_read": []}
FORM = {
    "type": "object",
    "properties": {"person": {"type": "string", "maxLength": 40}},
    "required": ["person"],
    "additionalProperties": False,
}
FEW = {"rate_limit": {"max": 2}}
RULED = {"change_address": FEW}  # so that the lists are about `remove_person`

both = pytest.mark.parametrize("over", ["http", "mcp"])


def told(gw):
    """What the next checkpoint says, as the platform reads it."""
    assert asyncio.run(gw.checkpoint())
    last = [r for r in gw.spool.pending(100)[0] if r.kind == "checkpoint"][-1]
    opened = rc.open_envelope(last.envelope, {"parcels-gw/1": gw.chain.key.public_key()})
    assert opened.model.no_rule is not None
    return opened.model.no_rule.model_dump()


def removes(gw, *people):
    """The status of each call, one after the other in one session."""

    async def all_of_them():
        return [(await ask(gw, "remove_person", person=p)).status for p in people]

    return asyncio.run(all_of_them())


# rules that go by what a call does or by how often it is made, or that ask a person; and one call or more
# that each of them does not let through
RULES = {
    "constraint": ({"constraints": [{"arg": "person", "op": "ne", "value": "boss"}]}, ["boss"]),
    "fact": ({"constraints": [{"fact": "people.{person}.legal_hold", "op": "eq", "value": False}]}, ["can"]),
    "limit": (FEW, ["a", "b", "c"]),
    "always asked": ({"approval": {"bind": ["person"]}}, ["can"]),
    "asked for some": (
        {"approval": {"bind": ["person"], "when": [{"arg": "person", "op": "eq", "value": "boss"}]}},
        ["boss"],
    ),
    "escalated": ({"escalate_when": [{"arg": "person", "op": "eq", "value": "boss"}]}, ["boss"]),
    "owner": ({"ownership": {"fact": "people.{person}.owner"}}, ["can"]),
    "tenant": ({"tenant": {"fact": "people.{person}.tenant"}}, ["can"]),
}
# what looks like one and lets a wrong call through all the same, as often as the agent likes
NO_RULES = {
    "nothing": {},
    "critical": {"critical": True, "labels": None},
    "the form of its arguments": {"arguments": FORM},
    "not the same call twice": {"idempotency": {"key_arg": "person"}},
}


@both
@pytest.mark.parametrize("rule", RULES)
def test_a_tool_with_a_rule_is_not_named_and_the_rule_stops_something(tmp_path, monkeypatch, over, rule):
    more, people = RULES[rule]
    gw, shop = parcels(tmp_path, monkeypatch, over, policy={**RULED, "remove_person": more})
    assert told(gw) == NONE
    assert removes(gw, *people)[-1] in (403, 409, 429)
    assert shop.changes == len(people) - 1


@both
@pytest.mark.parametrize("looks_like", NO_RULES)
def test_a_tool_without_one_is_named_and_lets_everything_through(
    tmp_path, monkeypatch, caplog, over, looks_like
):
    more = {**NO_RULES[looks_like]}
    critical = more.pop("critical", False)
    gw, shop = parcels(tmp_path, monkeypatch, over, policy={**RULED, "remove_person": more})
    if critical:  # needs a capability token to go out: only what is said of it is looked at
        gw.engine.policy.tools["remove_person"] = ToolPolicy(critical=True, authentication="none")
    assert told(gw) == {**NONE, "tools": ["remove_person"]}
    if not critical:
        line = [m for r in caplog.records if "as it likes" in (m := r.getMessage())]
        assert len(line) == 1 and "may call remove_person as it" in line[0]
        assert removes(gw, *(f"p{i}" for i in range(30))) == [200] * 30 and shop.changes == 30


@pytest.mark.parametrize("total", [True, False])
def test_a_total_is_a_rule_for_the_tools_it_counts_and_for_no_other(tmp_path, monkeypatch, total):
    gw, _ = parcels(tmp_path, monkeypatch, total=total)  # of changed addresses, one a day
    assert told(gw)["tools"] == [*([] if total else ["change_address"]), "remove_person"]


def test_a_rule_about_what_was_read_before_is_none_about_the_call(tmp_path, monkeypatch):
    """With `session_risk`, a session that has read nothing removes everybody."""
    lookups = {"lookup_shipment": {"labels": ["untrusted_input"]}}
    gw, shop = parcels(tmp_path, monkeypatch, policy={**RULED, **lookups})
    raw = gw.engine.policy.model_dump(by_alias=True, exclude_none=True)
    raw["session_risk"] = {"stops": ["changes_state"]}
    gw.engine.policy = type(gw.engine.policy).model_validate(raw)
    assert told(gw)["tools"] == ["remove_person"]
    assert removes(gw, "a", "b", "c") == [200] * 3 and shop.changes == 3


@pytest.mark.parametrize(
    ("over", "labels", "said"),
    [
        ("http", ["external_comms"], "tools"),  # a GET that sends something out
        ("mcp", ["external_comms"], "tools"),
        ("http", ["reads_private"], None),
        ("mcp", ["reads_private"], None),
        ("http", None, None),  # its method says that it reads
        ("mcp", None, "not_labelled"),
    ],
)
def test_what_a_lookup_is_goes_by_its_labels_and_else_by_its_method(
    tmp_path, monkeypatch, over, labels, said
):
    policy = {**RULED, "remove_person": FEW, "lookup_badges": {"labels": labels}}
    gw, _ = parcels(tmp_path, monkeypatch, over, policy=policy)
    assert told(gw) == {**NONE, **({said: ["lookup_badges"]} if said else {})}


def test_a_route_that_writes_needs_no_label_to_be_named(tmp_path, monkeypatch):
    for over, said in (("http", "tools"), ("mcp", "not_labelled")):
        policy = {**RULED, "remove_person": {"labels": None}}
        gw, _ = parcels(tmp_path / over, monkeypatch, over, policy=policy)
        assert told(gw) == {**NONE, said: ["remove_person"]}


def test_a_tool_that_the_gateway_does_not_offer_is_not_named(tmp_path, monkeypatch):
    gw, _ = parcels(tmp_path, monkeypatch, policy=RULED)
    gw.engine.policy.tools["burn_archive"] = ToolPolicy(labels=["changes_state"])
    assert told(gw)["tools"] == ["remove_person"]


# ------------------------------------------------------------------ what the server says about its tool


class Says(httpx2.AsyncBaseTransport):
    """The shop's MCP server, which says `hints` about each of its tools."""

    def __init__(self, shop, hints):
        self.wire, self.hints = over_mcp(shop), hints

    async def handle_async_request(self, request):
        r = await self.wire.handle_async_request(request)
        if not request.content or json.loads(request.content).get("method") != "tools/list":
            return r
        body = json.loads(await r.aread())
        for t in body["result"]["tools"]:
            t.pop("annotations", None)
            if t["name"] in self.hints:
                t["annotations"] = self.hints[t["name"]]
        return httpx2.Response(200, json=body, request=request)


def listed(gw, shop, **hints):
    """The agent has asked for the list of tools."""
    server = gw.mcp["shop"]
    server.transport, server._tools = Says(shop, hints), None
    assert asyncio.run(server.tools({}))
    return told(gw)


@pytest.mark.parametrize(
    ("hints", "changes"),
    [
        ({"readOnlyHint": False}, True),
        ({"readOnlyHint": False, "destructiveHint": False}, True),  # it adds something, and that is a change
        ({"destructiveHint": True}, True),
        ({"readOnlyHint": True, "destructiveHint": True}, False),  # the second means nothing then
        ({"readOnlyHint": True}, False),
        ({"destructiveHint": False}, False),
        (
            {"title": "Badges"},
            False,
        ),  # by the protocol's default it is destructive; the server did not say so
        ({}, False),
    ],
)
def test_the_servers_word_counts_against_a_tool_and_never_for_it(tmp_path, monkeypatch, hints, changes):
    silent = {**RULED, "remove_person": FEW, "lookup_badges": {"labels": None}}
    gw, shop = parcels(tmp_path / "silent", monkeypatch, "mcp", policy=silent)
    assert told(gw) == {**NONE, "not_labelled": ["lookup_badges"]}
    said = "tools" if changes else "not_labelled"
    assert listed(gw, shop, lookup_badges=hints) == {**NONE, said: ["lookup_badges"]}
    reads = {**silent, "lookup_badges": {"labels": ["reads_private"]}}
    gw, shop = parcels(tmp_path / "reads", monkeypatch, "mcp", policy=reads)
    assert told(gw) == NONE
    assert listed(gw, shop, lookup_badges=hints)["said_to_read"] == (["lookup_badges"] if changes else [])


def test_a_label_that_the_server_contradicts_is_named_with_a_rule_too(tmp_path, monkeypatch):
    """A rule does not put it right: by the label its calls are no changes, and nobody looks at them."""
    policy = {**RULED, "remove_person": {"labels": [], **FEW}}
    gw, shop = parcels(tmp_path, monkeypatch, "mcp", policy=policy)
    assert listed(gw, shop, remove_person={"readOnlyHint": False}) == {
        **NONE,
        "said_to_read": ["remove_person"],
    }
    assert listed(gw, shop, remove_person={"readOnlyHint": True}) == NONE  # the server is another one today


def test_label_and_server_that_agree_are_no_news(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "mcp", policy={**RULED, "remove_person": FEW})
    hints = {"remove_person": {"readOnlyHint": False}, "lookup_badges": {"readOnlyHint": True}}
    assert listed(gw, shop, **hints) == NONE


def test_the_log_names_only_what_is_known_to_change_something(tmp_path, monkeypatch, caplog):
    parcels(tmp_path, monkeypatch, "mcp", policy={**RULED, "remove_person": {"labels": None}})
    assert not [r for r in caplog.records if "as it likes" in r.getMessage()]


def test_a_server_that_calls_its_tool_harmless_does_not_take_it_off_the_list(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "mcp", policy=RULED)
    assert listed(gw, shop, remove_person={"readOnlyHint": True}) == {**NONE, "tools": ["remove_person"]}


def test_what_the_server_said_last_is_kept_while_it_is_away(tmp_path, monkeypatch):
    policy = {**RULED, "remove_person": {"labels": None}}
    gw, shop = parcels(tmp_path, monkeypatch, "mcp", policy=policy)
    assert listed(gw, shop, remove_person={"readOnlyHint": False})["tools"] == ["remove_person"]

    class Away(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx2.ConnectError("away")

    server = gw.mcp["shop"]
    server.transport, server._tools_at = Away(), -1e9
    with pytest.raises(Exception, match="."):
        asyncio.run(server.tools({}))
    assert told(gw)["tools"] == ["remove_person"]


def test_with_pins_it_is_known_before_anybody_lists_the_tools(tmp_path, monkeypatch):
    """What a person has read is the server's word, also when the server says something else today."""
    policy = {**RULED, "remove_person": {"labels": None}}
    gw, shop = parcels(tmp_path, monkeypatch, "mcp", policy=policy)
    pin = {"inputSchema": {"type": "object"}}
    server = gw.mcp["shop"]
    names = {*server.server.tools}
    server.pins = {t: {"name": t, **pin} for t in names}
    server.pins["remove_person"]["annotations"] = {"destructiveHint": True}
    assert told(gw) == {**NONE, "tools": ["remove_person"]}  # and nothing of the lookups beside it
    assert listed(gw, shop, remove_person={"readOnlyHint": True})["tools"] == ["remove_person"]


def test_a_gateway_from_before_it_says_nothing(tmp_path, monkeypatch):
    gw, _ = parcels(tmp_path, monkeypatch)
    old = rc.open_envelope(gw.chain.checkpoint(), {"parcels-gw/1": gw.chain.key.public_key()})
    assert old.model.no_rule is None and "no_rule" not in old.payload
