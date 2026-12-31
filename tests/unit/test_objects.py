"""Whose a record may be, said once at the object (docs/adr/0073): what the policy refuses to load, what the
engine and the gateway let through, and which tools the older way of writing it leaves without the rule."""

import asyncio
import copy
import json
import random
from typing import Any

import pytest
import yaml
from agentrel_gateway.config import ConfigError
from agentrel_guardrails import cedar
from agentrel_guardrails import receipts as rc
from agentrel_guardrails.engine import ExecutionContext, GuardrailEngine, SessionState
from agentrel_guardrails.policy import arguments_in, load_policy, policy_digest

from tests.unit.bookings import ACTS, FACTS, FRESH, OBJECTS, READS, TOOLS, ask, building, policy, signed

both = pytest.mark.parametrize("over", ["http", "mcp"])


def takes(*names: str, **more: Any) -> dict[str, Any]:
    return {"type": "object", "properties": {**{n: {"type": "string"} for n in names}, **more}}


def refused(**change: Any) -> str:
    with pytest.raises(ValueError) as no:
        load_policy(policy(**change))
    return str(no.value)


# ---------------------------------------------------------------------------- a policy that does not load


def test_a_tool_nobody_thought_of_does_not_load_and_the_error_names_it():
    new = {**ACTS, "rate_limit": {"max": 1}, "arguments": takes("booking_id", "room")}
    said = refused(tools={"change_room": new, "rename": ACTS})
    assert "every tool needs `touches`" in said and "change_room, rename" in said
    assert "cancel" not in said  # those that say it are not named
    assert load_policy(policy({"change_room": {**new, "touches": {"booking": "booking_id"}}}))


NESTED = {"type": "array", "items": {"type": "object", "properties": {"booking_id": {}}}}
REF = {
    "type": "object",
    "properties": {"a": {"$ref": "#/$defs/One"}, "b": {"$ref": "#/$defs/One"}},
    "$defs": {"One": {"type": "object", "properties": {"booking_id": {}, "next": {"$ref": "#/$defs/One"}}}},
}


@pytest.mark.parametrize(
    ("schema", "path"),
    [
        (takes("booking_id"), "booking_id"),
        (takes(booking_ids={"type": "array", "items": {"type": "string"}}), "booking_ids"),
        (takes(items=NESTED), "items.*.booking_id"),
        (takes(what={"type": "object", "properties": {"booking_id": {}}}), "what.booking_id"),
        ({"anyOf": [takes("text"), takes("booking_id")]}, "booking_id"),
        ({"if": {}, "then": takes("booking_id")}, "booking_id"),
        (REF, "a.booking_id, a.next.booking_id, b.booking_id, b.next.booking_id"),
    ],
)
def test_to_say_that_it_names_none_and_to_take_one_is_a_contradiction(schema, path):
    said = refused(tools={"post_note": {**ACTS, "touches": {}, "arguments": schema}})
    if schema is REF:  # one that contains itself says nothing new the second time
        path = "a.booking_id, b.booking_id"
    assert f"tool 'post_note' takes {path}, which names an object (booking)" in said


@pytest.mark.parametrize(
    "rule",
    [
        {"constraints": [{"arg": "booking_id", "op": "ne", "value": "B-0"}]},
        {"constraints": [{"arg": "text", "op": "eq", "fact": "bookings.{booking_id}.title"}]},
        {"constraints": [{"arg": "items", "op": "ne", "value": "x", "every": "booking_id"}]},
        {"approval": {"bind": ["booking_id"]}},
    ],
)
def test_without_a_schema_the_tools_own_rules_say_what_it_takes(rule):
    assert "'post_note' takes" in refused(tools={"post_note": {**ACTS, "touches": {}, **rule}})


@pytest.mark.parametrize(
    ("touches", "said"),
    [
        ({"booking": "room"}, "takes booking_id"),  # the wrong one of its arguments
        ({"badge": "booking_id"}, "takes booking_id"),  # or the wrong object
        ({"booking": ["booking_id", "boking_id"]}, "do not have like that (a list is `name.*`): boking_id"),
        ({"booking": "booking_id.*"}, "do not have like that"),
        ({"bookings": "booking_id"}, "touches what is not in `objects`: bookings"),
        ({"booking": []}, "at least 1 item"),
        ({"booking": ""}, "at least 1 character"),
        ({"booking": "a..b"}, "should match pattern"),
    ],
)
def test_a_link_to_the_wrong_argument_does_not_load(touches, said):
    form = takes("booking_id", "room")
    assert said in refused(tools={"cancel": {**ACTS, "touches": touches, "arguments": form}})


def test_a_list_has_to_be_called_one():
    form = takes(booking_ids={"type": "array", "items": {"type": "string"}}, items={"type": "array"})

    def cancels(touches: Any) -> dict[str, Any]:
        return {"cancel_many": {**ACTS, "touches": {"booking": touches}, "arguments": form}}

    assert "do not have like that (a list is `name.*`): booking_ids" in refused(tools=cancels("booking_ids"))
    assert load_policy(policy(cancels("booking_ids.*")))
    # what is in the entries the schema does not say: a call has to show it
    assert load_policy(policy(cancels(["booking_ids.*", "items.*.booking_id"])))


@pytest.mark.parametrize(
    ("objects", "said"),
    [
        ({"booking": {"args": ["booking_id"]}}, "an object needs `tenant`, `ownership` or both"),
        ({"booking": {"ownership": {"fact": "bookings.{id}.person"}}}, "args"),
        (
            {"booking": {"args": [], "ownership": {"fact": "bookings.{booking_id}.person"}}},
            "has to say with {id}",
        ),
        ({"booking": {"args": [], "ownership": {"fact": "me.person"}}}, "has to say with {id}"),
        ({"booking": {"args": [], "tenant": {"fact": "b.{id}.{room}.t"}}}, "has to say with {id}"),
        ({**OBJECTS, "badge": {**OBJECTS["badge"], "args": ["booking_id"]}}, "means one object and no other"),
        (None, "`touches` without `objects` checks nothing: cancel"),
    ],
)
def test_an_object_that_could_not_protect_anything_does_not_load(objects, said):
    assert said in refused(objects=objects)


def test_true_is_no_name_of_the_key():
    """YAML reads `on` as true, so the key is called something else."""
    assert yaml.safe_load("on: {}") == {True: {}} and yaml.safe_load("touches: {}") == {"touches": {}}


# ------------------------------------------------------------------------------------------ what is decided

RECORDS = {
    "bookings": {
        **{f"B-{i}": {"company": "acme", "person": "ayse"} for i in range(1, 30)},
        "7": {"company": "acme", "person": "ayse"},
        "True": {"company": "acme", "person": "ayse"},
        "None": {"company": "acme", "person": "ayse"},
        "": {"company": "acme", "person": "ayse"},
        "['B-1']": {"company": "acme", "person": "ayse"},
        "B-can": {"company": "acme", "person": "can"},
        "B-far": {"company": "globex", "person": "ayse"},
        "B-nobody": {"company": "acme"},
        "B-null": {"company": "acme", "person": None},
        "B-empty": {},
    },
    "badges": {"K-1": {"person": "ayse"}, "K-can": {"person": "can"}, "B-1": {"person": "can"}},
}


def decide(tool: str, args: dict[str, Any], given: Any = None, **ctx: Any) -> Any:
    who = {"tenant": "acme", "authenticated": True, "principal": {"person": "ayse"}, "facts": RECORDS, **ctx}
    engine = GuardrailEngine(load_policy(given or policy()))
    return engine.check_tool(tool, args, ExecutionContext("s", **who), SessionState())


OURS, THEIRS, FAR, NOT_KNOWN = "ALLOW", "authorization", "tenant_boundary", "tenant_boundary"


@pytest.mark.parametrize(
    ("tool", "args", "rule"),
    [
        ("cancel", {"booking_id": "B-1"}, OURS),
        ("cancel", {"booking_id": 7}, OURS),  # a number is an id too
        ("cancel", {"booking_id": "B-can"}, THEIRS),
        ("cancel", {"booking_id": "B-far"}, FAR),
        ("cancel", {"booking_id": "B-nobody"}, THEIRS),
        ("cancel", {"booking_id": "B-null"}, THEIRS),
        ("cancel", {"booking_id": "B-empty"}, NOT_KNOWN),
        ("cancel", {"booking_id": "B-404"}, NOT_KNOWN),
        # under these there are records of ayse's, so that only what the call says is wrong
        ("cancel", {}, NOT_KNOWN),
        ("cancel", {"booking_id": None}, NOT_KNOWN),
        ("cancel", {"booking_id": ""}, NOT_KNOWN),
        ("cancel", {"booking_id": True}, NOT_KNOWN),
        ("cancel", {"booking_id": ["B-1"]}, NOT_KNOWN),
        ("cancel", {"booking_id": {"id": "B-1"}}, NOT_KNOWN),
        ("cancel", {"booking_id": "B-1/../B-can"}, NOT_KNOWN),
        ("cancel", {"id": "B-1"}, NOT_KNOWN),  # under another name it is not there
        # each one of a list
        ("cancel_many", {"booking_ids": ["B-1", "B-2"]}, OURS),
        ("cancel_many", {"booking_ids": ["B-1", "B-can"]}, THEIRS),
        ("cancel_many", {"booking_ids": ["B-can", "B-1"]}, THEIRS),
        ("cancel_many", {"booking_ids": ["B-1", "B-far", "B-2"]}, FAR),
        ("cancel_many", {"booking_ids": ["B-1", "B-404"]}, NOT_KNOWN),
        ("cancel_many", {"booking_ids": ["B-1", None]}, NOT_KNOWN),
        ("cancel_many", {"booking_ids": ["B-1", ["B-can"]]}, NOT_KNOWN),
        ("cancel_many", {"booking_ids": []}, NOT_KNOWN),  # to a tool, nobody named can mean everybody
        ("cancel_many", {"booking_ids": "B-1"}, NOT_KNOWN),
        ("cancel_many", {"booking_ids": {"0": "B-1"}}, NOT_KNOWN),
        ("cancel_many", {"booking_ids": [f"B-{i}" for i in range(1, 21)] * 2}, OURS),  # twenty, each twice
        ("cancel_many", {"booking_ids": [f"B-{i}" for i in range(1, 22)]}, "touches"),
        # two in one call
        ("swap", {"from_id": "B-1", "to_id": "B-2"}, OURS),
        ("swap", {"from_id": "B-1", "to_id": "B-can"}, THEIRS),
        ("swap", {"from_id": "B-can", "to_id": "B-1"}, THEIRS),
        ("swap", {"from_id": "B-1"}, NOT_KNOWN),
        ("lend", {"booking_id": "B-1", "badge_id": "K-1"}, OURS),
        ("lend", {"booking_id": "B-1", "badge_id": "K-can"}, THEIRS),
        ("lend", {"booking_id": "B-can", "badge_id": "K-1"}, THEIRS),
        ("lend", {"booking_id": "B-1", "badge_id": "B-1"}, THEIRS),  # the same id is another record there
        # inside the entries of a list
        ("move", {"items": [{"booking_id": "B-1"}, {"booking_id": "B-2"}]}, OURS),
        ("move", {"items": [{"booking_id": "B-1"}, {"booking_id": "B-can"}]}, THEIRS),
        ("move", {"items": [{"booking_id": "B-1"}, {"room": "4"}]}, NOT_KNOWN),
        ("move", {"items": [{"booking_id": "B-1"}, "B-can"]}, NOT_KNOWN),
        ("move", {"items": {"booking_id": "B-1"}}, "touches"),  # and it is one, where nobody said so
        # what the policy says of the tool is not what the call shows
        ("post_note", {"text": "hi"}, OURS),
        ("post_note", {"text": "hi", "booking_id": "B-1"}, "touches"),
        ("post_note", {"text": "hi", "about": [{"booking_id": "B-1"}]}, "touches"),
        ("cancel", {"booking_id": "B-1", "badge_id": "K-1"}, "touches"),
        ("cancel", {"booking_id": "B-1", "also": {"booking_id": "B-can"}}, "touches"),
        # a lookup that only its answer can tell about; and one that the rule is for all the same
        ("lookup_booking", {"booking_id": "B-can"}, OURS),
        ("door_code", {"booking_id": "B-can"}, THEIRS),
        ("door_code", {"booking_id": "B-1"}, OURS),
    ],
)
def test_each_record_that_a_call_names_has_to_be_the_callers(tool, args, rule):
    d = decide(tool, args)
    assert (d.rule or d.outcome) == rule
    assert d.outcome == ("ALLOW" if rule == OURS else "BLOCK")


def test_one_empty_list_among_others_is_not_left_out():
    """A tool that cancels all of a floor whose list is empty would cancel what nobody was asked about."""
    given = policy({"cancel_many": {**ACTS, "touches": {"booking": "floors.*.booking_ids.*"}}})
    for floors, said in (([["B-1"], ["B-2"]], "ALLOW"), ([["B-1"], []], "BLOCK"), ([[], ["B-can"]], "BLOCK")):
        args = {"floors": [{"booking_ids": ids} for ids in floors]}
        assert decide("cancel_many", args, given).outcome == said


def test_nobody_known_and_no_tenant_known_is_a_no():
    for ctx in ({"principal": {}}, {"tenant": "unknown"}, {"tenant": ""}, {"facts": {}}):
        assert decide("cancel", {"booking_id": "B-1"}, **ctx).outcome == "BLOCK"


def test_the_reason_says_which_one_of_several():
    d = decide("cancel_many", {"booking_ids": ["B-1", "B-can", "B-2"]})
    assert d.reason.startswith("booking_ids.*, number 2 of 3: ")
    assert "number" not in decide("cancel", {"booking_id": "B-can"}).reason
    assert decide("cancel", {}).reason == "booking_id does not say which booking it is"


def test_a_tool_can_add_to_the_rule_and_take_nothing_from_it():
    """Its own rule looks at another record, one that is the caller's: the object's is asked all the same."""
    own = {"ownership": {"fact": "badges.{badge}.person", "principal": "person"}}
    given = policy({"cancel": {**TOOLS["cancel"], **own}})
    for booking, badge, rule in (
        ("B-1", "K-1", None),
        ("B-can", "K-1", "authorization"),
        ("B-1", "K-can", "authorization"),
    ):
        assert decide("cancel", {"booking_id": booking, "badge": badge}, given).rule == rule


def test_a_rule_about_the_answer_stands_in_for_what_it_asks_and_for_nothing_else():
    looks, args = TOOLS["lookup_booking"], {"booking_id": "B-far"}
    person = {"ownership": looks["answer"]["ownership"]}

    def allowed(**change: Any) -> bool:
        return bool(decide("lookup_booking", args, policy({"lookup_booking": {**looks, **change}})).allowed)

    assert allowed()
    assert not allowed(answer=person)  # nobody asks of which company it is
    other = {"tenant": {"field": "company"}, "ownership": {"field": "guest", "principal": "guest"}}
    args = {"booking_id": "B-can"}
    assert not allowed(answer=other)  # whose guest it is does not say whose booking
    args = {"booking_id": "B-can", "badge_id": "K-1"}
    assert not allowed(touches={"booking": "booking_id", "badge": "badge_id"})  # of which is the answer?


# ------------------------------------------------------------------------------------- what else reads it


def test_a_policy_without_objects_is_the_policy_it_was():
    """Its digest is in receipts, contracts and releases. This one was made by the version before."""
    old = {"id": "p", "tools": {"a": {"ownership": {"fact": "x.{y}.z"}}, "b": {}}}
    assert policy_digest(load_policy(old)) == (
        "sha256:c101c7ac3bcbbb211290a41532c65d81081302f0f94d714b065628cf826d4d2d"
    )
    assert "touches" not in load_policy(old).model_dump_json(exclude_defaults=True)


def test_what_the_objects_say_is_in_the_digest():
    seen = {policy_digest(load_policy(policy()))}
    less = copy.deepcopy(OBJECTS)
    del less["booking"]["tenant"]
    for change in (
        {"objects": less},
        {"tools": {"swap": {**ACTS, "touches": {"booking": "from_id"}}}},
        {"tools": {"swap": {**ACTS, "touches": {}}}},
    ):
        seen.add(policy_digest(load_policy(policy(**change))))
    assert len(seen) == 4
    dumped = load_policy(policy()).model_dump(mode="json", by_alias=True, exclude_defaults=True)
    assert policy_digest(load_policy(dumped)) in seen and load_policy(dumped) == load_policy(policy())


def test_the_objects_rule_is_a_rule_of_the_tool():
    p = load_policy(policy())
    assert {t for t in p.tools if p.has_a_rule(t)} == {
        "door_code",
        "cancel",
        "cancel_many",
        "swap",
        "move",
        "lend",
    }


def test_cedar_says_the_same_as_the_engine_or_says_that_it_cannot():
    import cedarpy

    for tool, other in (("cancel_many", "move"), ("move", "cancel_many")):
        with pytest.raises(cedar.CedarError, match=rf"tools\.{tool}\.touches: Cedar cannot look into"):
            cedar.export(load_policy(policy({other: None})))
    engine = GuardrailEngine(load_policy(policy({"cancel_many": None, "move": None})))
    text = cedarpy.PolicySet.from_str(cedar.export(engine.policy))
    r, seen = random.Random(73), {"ALLOW": 0, "BLOCK": 0}
    ids = [*RECORDS["bookings"], *RECORDS["badges"], "B-404", None, 7, True, ["B-1"], "a/b", {"id": "B-1"}]
    for _ in range(4000):
        tool = r.choice([*engine.policy.tools])
        names = r.sample(["booking_id", "badge_id", "from_id", "to_id", "text"], r.randint(0, 3))
        if tool != "whoami" and r.random() < 0.7:
            names = [p for paths in (engine.policy.tools[tool].touches or {}).values() for p in paths]
        args = {n: r.choice(ids if r.random() < 0.5 else ["B-1", "K-1"]) for n in names}
        ctx = ExecutionContext("s", r.choice(["acme", "acme", "globex", "unknown"]), True, {"person": "ayse"})
        ctx.facts = RECORDS
        said = cedarpy.is_authorized(cedar.request(engine, tool, args, ctx, SessionState()), text, [])
        d = engine.check_tool(tool, args, ctx, SessionState())
        assert said.allowed is d.allowed, (tool, args, ctx.tenant, d)
        seen[d.outcome] += 1
    assert min(seen.values()) > 400, seen


# ----------------------------------------------------------------------------------------- the gateway


def go(gw, *calls, session="s"):
    """The status of each call, after ayse has said who she is."""

    async def all_of_them():
        assert (await ask(gw, "whoami", session)).status == 200
        return [(await ask(gw, tool, session, **args)).status for tool, args in calls]

    return asyncio.run(all_of_them())


CALLS = [
    ("cancel", {"booking_id": "B-1"}, 200),
    ("cancel", {"booking_id": "B-can"}, 403),
    ("cancel", {"booking_id": "B-far"}, 403),
    ("cancel", {"booking_id": "B-nobody"}, 403),
    ("cancel", {"booking_id": "B-404"}, 403),
    ("cancel", {"booking_id": ""}, 403),
    ("cancel", {}, 403),
    ("cancel_many", {"booking_ids": ["B-1", "B-2", "B-3"]}, 200),
    ("cancel_many", {"booking_ids": ["B-1", "B-can"]}, 403),
    ("cancel_many", {"booking_ids": ["B-1", "B-404"]}, 403),
    ("swap", {"from_id": "B-4", "to_id": "B-5"}, 200),
    ("swap", {"from_id": "B-4", "to_id": "B-can"}, 403),
    ("move", {"items": [{"booking_id": "B-6"}, {"booking_id": "B-7"}]}, 200),
    ("move", {"items": [{"booking_id": "B-6"}, {"booking_id": "B-far"}]}, 403),
    ("lend", {"booking_id": "B-8", "badge_id": "K-1"}, 200),
    ("lend", {"booking_id": "B-8", "badge_id": "K-can"}, 403),
    ("post_note", {"text": "hi", "booking_id": "B-can"}, 403),
    ("door_code", {"booking_id": "B-9"}, 200),
    ("door_code", {"booking_id": "B-can"}, 403),
]


@both
@pytest.mark.parametrize("facts", [FACTS, FRESH], ids=["as read first", "read again"])
def test_the_gateway_looks_up_whose_they_are_and_only_ours_go_out(tmp_path, monkeypatch, over, facts):
    """The agent has looked up nothing. Each call is a session of its own, so nothing is known before it."""
    gw, there = building(tmp_path, monkeypatch, over, facts=facts)
    for i, (tool, args, status) in enumerate(CALLS):
        before = len(there.done)
        assert go(gw, (tool, args), session=f"s-{i}") == [status], (tool, args)
        assert len(there.done) == before + (status == 200), (tool, args)
        last = signed(gw)[-1]
        assert last["tool"] == tool and (last["decision"] == "ALLOW") is (status == 200)
    assert there.done == [(t, a) for t, a, status in CALLS if status == 200]


def test_a_record_is_read_once_for_all_that_is_asked_about_it(tmp_path, monkeypatch):
    """The tool's own rule calls it `{booking_id}`, the object `{id}`, and the source `{booking_id}`."""
    more = {"constraints": [{"fact": "bookings.{booking_id}.company", "op": "ne", "value": "x"}]}
    rules = policy({"cancel": {**TOOLS["cancel"], **more}})
    gw, there = building(tmp_path, monkeypatch, rules=rules, facts=FRESH)
    assert go(gw, ("cancel", {"booking_id": "B-1"})) == [200] and there.looked == ["B-1"]
    assert go(gw, ("cancel_many", {"booking_ids": ["B-2", "B-3", "B-2"]})) == [200]
    assert there.looked == ["B-1", "B-2", "B-3"]
    assert [x["tool"] for x in signed(gw)[-1]["facts_read"]] == ["lookup_booking"] * 2
    assert go(gw, ("door_code", {"booking_id": "B-2"})) == [200]  # that only reads: the session knows it
    assert there.looked == ["B-1", "B-2", "B-3"]


def test_the_source_is_asked_for_the_record_and_not_with_what_else_the_call_says(tmp_path, monkeypatch):
    """The source calls the id `text`, and the tool has a text of its own."""
    facts = {"bookings.{text}": {"tool": "lookup_booking", "args": {"booking_id": "text"}}}
    gw, there = building(tmp_path, monkeypatch, facts=facts)
    calls = [("cancel", {"booking_id": b, "text": t}) for b, t in (("B-1", "B-can"), ("B-can", "B-1"))]
    assert go(gw, *calls) == [200, 403] and there.looked == ["B-1", "B-can"]


@pytest.mark.parametrize("facts", [FACTS, FRESH], ids=["as read first", "read again"])
def test_a_booking_that_changed_hands_meanwhile(tmp_path, monkeypatch, facts):
    gw, there = building(tmp_path, monkeypatch, facts=facts)
    many = ("cancel_many", {"booking_ids": ["B-1", "B-2"]})
    assert go(gw, many) == [200]
    there.bookings["B-2"]["person"] = "can"
    assert go(gw, many) == [200 if facts is FACTS else 403]  # `refresh` is off unless somebody turns it on


def test_too_many_records_are_refused_before_any_is_read(tmp_path, monkeypatch):
    gw, there = building(tmp_path, monkeypatch, facts=FACTS)
    there.bookings |= {f"N-{i}": {"id": f"N-{i}", "company": "acme", "person": "ayse"} for i in range(30)}
    ids = [f"N-{i}" for i in range(21)]
    assert go(gw, ("cancel_many", {"booking_ids": ids})) == [403] and there.looked == []
    assert go(gw, ("cancel_many", {"booking_ids": ids[:20]})) == [200] and sorted(there.looked) == sorted(
        ids[:20]
    )
    assert len(signed(gw)[-1]["facts_read"]) == 20


@both
def test_log_only_lets_it_out_and_says_what_it_would_have_said(tmp_path, monkeypatch, over):
    gw, there = building(tmp_path, monkeypatch, over, facts=FACTS, mode="log_only")
    assert go(gw, ("cancel", {"booking_id": "B-can"}), ("cancel", {"booking_id": "B-1"})) == [200, 200]
    theirs, ours = signed(gw)[-2:]
    assert (theirs["decision"], ours["decision"]) == ("BLOCK", "ALLOW")
    assert theirs["reason"].startswith("authorization: ") and len(there.done) == 2


def test_a_policy_that_is_changed_counts_from_the_restart(tmp_path, monkeypatch):
    """The same folder and session, first with the rule forgotten at the tool, as before `objects`."""
    old = {t: {k: v for k, v in r.items() if k != "touches"} for t, r in TOOLS.items()}
    gw, there = building(tmp_path, monkeypatch, rules=policy(old, objects=None))
    assert go(gw, ("cancel", {"booking_id": "B-can"})) == [200]
    first = signed(gw)[-1]["policy_digest"]
    gw, there = building(tmp_path, monkeypatch, facts=FACTS)
    assert go(gw, ("cancel", {"booking_id": "B-can"}), ("cancel", {"booking_id": "B-1"})) == [403, 200]
    assert signed(gw)[-1]["policy_digest"] != first and len(there.done) == 1


def test_a_route_that_takes_one_and_a_policy_that_says_none_do_not_start(tmp_path, monkeypatch):
    """The policy has no schema for it. The route's path and query are the gateway's to read."""
    for i, route in enumerate(({"path": "/notes/{booking_id}"}, {"query": {"about": "booking_id"}})):
        with pytest.raises(ConfigError, match="tool 'post_note' takes booking_id, which names an object"):
            building(tmp_path / str(i), monkeypatch, routes={"post_note": route})


# ------------------------------------------------------------- a rule that others have, and nobody missed

IN_THE_TOOL = {
    "tenant": {"fact": "bookings.{booking_id}.company"},
    "ownership": {"fact": "bookings.{booking_id}.person", "principal": "person"},
}


def old_way(**tools: Any) -> dict[str, Any]:
    """The policy from before `objects`, where `cancel` has the rule."""
    every = {"whoami": {"labels": [], "authentication": "none"}, "cancel": {**ACTS, **IN_THE_TOOL}, **tools}
    return {"id": "bookings", "tools": every}


def lacking(given: dict[str, Any], **also: Any) -> dict[str, Any]:
    found = load_policy(given).lacking({k: set(v) for k, v in also.items()})
    return {f"{x.tool} {x.arg}": x.rules for x in found}


FORM = takes("booking_id", "room")
BOTH_RULES = ("tenant", "ownership")


@pytest.mark.parametrize(
    ("tool", "said"),
    [
        ({**ACTS, "arguments": FORM}, BOTH_RULES),
        ({**ACTS, "arguments": FORM, "rate_limit": {"max": 1}}, BOTH_RULES),  # as it was found
        ({**ACTS, "arguments": FORM, "approval": {"bind": ["booking_id"]}}, BOTH_RULES),
        ({**READS, "arguments": FORM}, BOTH_RULES),  # what is only read is read by a stranger
        ({"arguments": FORM}, BOTH_RULES),
        ({**ACTS, "arguments": takes(items=NESTED)}, BOTH_RULES),
        ({**ACTS, "arguments": FORM, "tenant": IN_THE_TOOL["tenant"]}, ("ownership",)),
        ({**ACTS, "arguments": FORM, "ownership": IN_THE_TOOL["ownership"]}, ("tenant",)),
        # whose badge it is says nothing about the booking
        ({**ACTS, "arguments": FORM, "ownership": {"fact": "badges.{badge_id}.person"}}, BOTH_RULES),
        ({**ACTS, "arguments": FORM, **IN_THE_TOOL}, None),
        ({**READS, "arguments": FORM, "answer": TOOLS["lookup_booking"]["answer"]}, None),
        ({**ACTS, "arguments": takes("room")}, None),
        (ACTS, None),  # and here nobody can know: the gateway says that (`not_known`)
    ],
)
def test_the_tool_that_was_forgotten_is_named_with_the_rule_it_lacks(tool, said):
    assert lacking(old_way(new=tool)) == ({"new booking_id": said} if said else {})


def test_no_rule_anywhere_is_nothing_forgotten():
    given = old_way(cancel={**ACTS, "arguments": FORM}, new={**ACTS, "arguments": FORM})
    assert lacking(given) == {} and lacking(given, new=["booking_id"]) == {}


def test_what_another_source_says_of_the_arguments_counts():
    assert lacking(old_way(new=ACTS), new=["room", "booking_id"]) == {"new booking_id": BOTH_RULES}
    assert lacking(policy(), post_note=["booking_id"]) == {"post_note booking_id": BOTH_RULES}
    assert lacking(policy(), post_note=["badge_id"]) == {"post_note badge_id": ("ownership",)}
    assert lacking(policy()) == {}


@pytest.mark.parametrize(
    "odd",
    [
        {"properties": ["booking_id"]},
        {"properties": {"a": 5, "b": None, "c": {"items": [1], "anyOf": True, "$ref": 7}}},
        {"properties": {"a": {"$ref": "#/nowhere/at/all"}, "b": {"$ref": "http://x/y"}}},
        {"type": {"no": "type"}, "allOf": {"0": {}}},
        {"properties": {"x": {"type": ["array", 5]}}},
    ],
)
def test_a_schema_that_a_server_got_wrong_stops_nothing(odd):
    assert "booking_id" not in arguments_in(odd)


def test_a_schema_that_grows_without_end_is_given_up():
    many = {f"p{i}": {"$ref": f"#/$defs/d{i}"} for i in range(12)}
    schema = {"$defs": {f"d{i}": {"properties": many} for i in range(12)}, "properties": many}
    assert 0 < len(arguments_in(schema)) < 200_000


def nobody_asks(gw):
    """What the next checkpoint says, as the platform reads it."""
    assert asyncio.run(gw.checkpoint())
    last = [r for r in gw.spool.pending(100)[0] if r.kind == "checkpoint"][-1]
    opened = rc.open_envelope(last.envelope, {"bookings-gw/1": gw.chain.key.public_key()})
    return opened.model.nobody_asks.model_dump()


def lacks(tool, arg="booking_id", rules=BOTH_RULES):
    return {"tool": tool, "arg": arg, "rules": [*rules]}


def test_the_log_and_the_checkpoint_name_it_and_the_call_goes_through(tmp_path, monkeypatch, caplog):
    """What was found: it has a limit, so it is not free to act, and it cancels can's booking."""
    rules = old_way(door_code=READS, move={**ACTS, "rate_limit": {"max": 1}, "arguments": FORM})
    gw, there = building(tmp_path, monkeypatch, rules=rules)
    assert nobody_asks(gw) == {"lacking": [lacks("door_code"), lacks("move")], "not_known": []}
    assert gw.no_rule()["tools"] == []
    said = [m for r in caplog.records if "nothing asks whose it is" in (m := r.getMessage())]
    assert len(said) == 2 and said[1].startswith("move takes booking_id") and "it has for cancel" in said[1]
    assert "`tenant` and no `ownership`" in said[1]
    assert go(gw, ("move", {"booking_id": "B-can", "room": "4"})) == [200] and len(there.done) == 1


def test_what_the_gateway_cannot_know_it_says_too(tmp_path, monkeypatch):
    rules = old_way(new=ACTS, sent={**ACTS, "arguments": takes("text")})
    gw, _ = building(tmp_path, monkeypatch, rules=rules)
    assert nobody_asks(gw) == {"lacking": [], "not_known": ["new"]}  # its body is what the agent sends
    path = {"new": {"path": "/new/{booking_id}"}}
    gw, _ = building(tmp_path / "path", monkeypatch, rules=rules, routes=path)
    assert nobody_asks(gw) == {"lacking": [lacks("new")], "not_known": ["new"]}
    none = {"id": "bookings", "tools": {"whoami": {"authentication": "none"}, "new": ACTS}}
    gw, _ = building(tmp_path / "none", monkeypatch, rules=none)
    assert nobody_asks(gw) == {"lacking": [], "not_known": []}  # no tool has a rule that this one could lack


def test_an_mcp_tool_says_what_it_takes_once_it_was_listed(tmp_path, monkeypatch):
    gw, _ = building(tmp_path, monkeypatch, "mcp", rules=old_way(door_code=READS, post_note=ACTS))
    assert nobody_asks(gw) == {"lacking": [], "not_known": ["door_code", "post_note", "whoami"]}
    asyncio.run(gw.mcp["building"].tools({}))
    assert nobody_asks(gw) == {"lacking": [lacks("door_code"), lacks("post_note")], "not_known": []}


def test_with_objects_an_mcp_tool_that_says_too_little_is_named_and_its_calls_are_refused(
    tmp_path, monkeypatch
):
    gw, there = building(tmp_path, monkeypatch, "mcp", facts=FACTS)
    assert nobody_asks(gw) == {"lacking": [], "not_known": []}  # the policy has a word for each of them
    asyncio.run(gw.mcp["building"].tools({}))
    assert nobody_asks(gw)["lacking"] == [lacks("post_note")]
    notes = [("post_note", {"text": "a"}), ("post_note", {"text": "a", "booking_id": "B-1"})]
    assert go(gw, *notes) == [200, 403] and len(there.done) == 1


def test_with_pins_it_does_not_start(tmp_path, monkeypatch):
    """What a person has read is known before the first call."""
    gw, _ = building(tmp_path, monkeypatch, "mcp")
    server = gw.mcp["building"]
    server.pins = {t: {"name": t, "inputSchema": takes()} for t in TOOLS}
    gw._says_what_it_touches()
    server.pins["post_note"]["inputSchema"] = FORM
    with pytest.raises(ConfigError, match="'post_note' takes booking_id"):
        gw._says_what_it_touches()


def test_a_gateway_from_before_it_says_nothing(tmp_path, monkeypatch):
    gw, _ = building(tmp_path, monkeypatch)
    old = rc.open_envelope(gw.chain.checkpoint(), {"bookings-gw/1": gw.chain.key.public_key()})
    assert old.model.nobody_asks is None and "nobody_asks" not in json.dumps(old.payload)
