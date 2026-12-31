"""A condition about a fact alone (ADR-0065): "only while the label is not printed". A fact that is not
there, null or of another kind is neither yes nor no, so it never lets a call go."""

import json
from pathlib import Path

import httpx
import pytest
import yaml
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, contract, load_policy
from agentrel_guardrails import policy_digest as digest
from agentrel_guardrails.policy import Constraint

from tests.unit.parcels import OLD, ask, looks, outcomes, parcels, told, words
from tests.unit.test_contract import _copy
from tests.unit.test_gateway import run
from tests.unit.test_gateway_record_decides import slow

BOTH = pytest.mark.parametrize("over", ["http", "mcp"])
F = "shipments.{order_id}.label_printed"
NOT_PRINTED = {"fact": F, "op": "eq", "value": False, "message": "the label is printed"}


def engine(tool: dict) -> GuardrailEngine:
    return GuardrailEngine(load_policy({"id": "p", "tools": {"t": {"authentication": "none", **tool}}}))


def decide(tool: dict, facts: dict, approval: dict | None = None, **args):
    ctx = ExecutionContext(session="s", facts=facts, approval=approval)
    return engine(tool).check_tool("t", {"room": "R1", **args}, ctx, SessionState())


# --------------------------------------------------------------------------------- the engine

GONE = "gone"
ROOM = "rooms.{room}.v"


def room(v) -> dict:
    return {} if v == GONE else {"rooms": {"R1": {"v": v}}}


@pytest.mark.parametrize(
    ("op", "value", "goes", "stops", "unknown"),
    [
        ("eq", False, [False], [True], [None, GONE, 0, "", "false", [], {}]),
        ("ne", True, [False], [True], [None, GONE, 0, 1, "true", "no", []]),  # "true" is not told apart
        ("eq", "open", ["open"], ["closed", ""], [None, GONE, True, ["open"]]),
        ("ne", "closed", ["open", ""], ["closed"], [None, GONE, False, ["closed"], float("nan")]),
        ("lte", 8, [8, 7.5, "8", 0], [8.0001, "9"], [None, GONE, "many", False, [1]]),
        ("in", ["open", "held"], ["open"], ["closed"], [None, GONE, True, ["open"]]),
        ("not_in", ["closed"], ["open"], ["closed"], [None, GONE, True, ["closed"], []]),
        ("all_in", ["a", "b"], [["a"], ["b", "a"]], [["a", "c"]], [None, GONE, [], "a", [True], [None]]),
        ("not_all_in", ["a"], [["c"], ["a", "c"]], [["a"]], [None, GONE, [], "c", [True], [["c"]]]),
    ],
)
def test_yes_no_and_not_known_are_three_answers(op, value, goes, stops, unknown):
    rule = {"fact": ROOM, "op": op, "value": value, "message": "the room is taken"}
    for v in goes:
        assert decide({"constraints": [rule]}, room(v)).allowed, v
    for v in stops:
        d = decide({"constraints": [rule]}, room(v))
        assert (d.outcome, d.rule, d.reason) == ("BLOCK", f"business_constraint:{ROOM}", "the room is taken")
    for v in unknown:
        d = decide({"constraints": [rule]}, room(v))
        assert (d.outcome, d.rule) == ("BLOCK", f"business_constraint:{ROOM}"), v
        assert "cannot verify" in d.reason and "the room is taken" not in d.reason, v
        assert d.missing == (ROOM if v == GONE else None)  # what the gateway then reads
        assert ("not observed" in d.reason) is (v in (None, GONE)), v


def test_the_reason_does_not_tell_what_the_record_says():
    d = decide({"constraints": [{"fact": ROOM, "op": "eq", "value": "open"}]}, room("sealed by the police"))
    assert not d.allowed and "police" not in json.dumps(d.__dict__, default=str)


def test_which_record_is_not_known_without_its_id():
    rule = {"constraints": [{"fact": ROOM, "op": "eq", "value": "open"}]}
    for bad in (None, "", "../R1", ["R1"]):
        assert decide(rule, room("open"), room=bad).outcome == "BLOCK"
    without = engine(rule).check_tool("t", {}, ExecutionContext(session="s", facts=room("open")))
    assert without.outcome == "BLOCK" and "'room' missing" in without.reason


def test_a_person_decides_by_a_fact_alone():
    """Sharing a folder that is marked as private; a freeze of all payments that has no id at all."""
    tool = {
        "escalate_when": [{"fact": "company.frozen", "op": "eq", "value": True}],
        "approval": {"when": [{"fact": ROOM, "op": "eq", "value": "private"}], "bind": ["room"]},
    }
    calm = {"company": {"frozen": False}}
    assert decide(tool, calm | room("public")).allowed
    assert decide(tool, calm | room("private")).outcome == "REQUIRE_APPROVAL"
    assert decide(tool, {"company": {"frozen": True}} | room("public")).outcome == "ESCALATE"
    for facts in (room("public"), calm, calm | room(None), {"company": {"frozen": "no"}} | room("public")):
        assert decide(tool, facts).outcome == "BLOCK"


def test_an_approval_for_one_record_is_not_one_for_another():
    either = {"when_any": [{"fact": ROOM, "op": "eq", "value": "private"}], "bind": ["room"]}
    facts = {"rooms": {"R1": {"v": "private"}, "R2": {"v": "private"}}}
    asked = decide({"approval": either}, facts).approval_request
    yes = {"id": "a", "status": "APPROVED", "binding_digest": asked["binding_digest"]}
    assert decide({"approval": either}, facts, yes).allowed
    assert not decide({"approval": either}, facts, yes, room="R2").allowed
    for group in ("when", "when_any"):
        loose = {group: either["when_any"], "bind": ["note"]}
        with pytest.raises(ValueError, match="a fact is looked up by: room"):
            engine({"approval": loose})


@pytest.mark.parametrize(
    ("rule", "why"),
    [
        ({"op": "eq", "value": 1}, "needs `arg`, or without it both"),
        ({"fact": ROOM, "op": "eq"}, "needs `arg`, or without it both"),
        ({"fact": ROOM, "op": "eq", "value": None}, "cannot be compared with null"),
        ({"fact": ROOM, "op": "in", "value": ["a", None]}, "cannot be compared with null"),
        ({"fact": ROOM, "op": "eq", "value": 1, "if_given": True}, "they need `arg`"),
        ({"fact": ROOM, "op": "eq", "value": 1, "every": "x"}, "they need `arg`"),
        ({"fact": ROOM, "op": "eq", "value": 1, "some": "x"}, "they need `arg`"),
        ({"fact": ROOM, "op": "eq", "value": 1, "total": "x"}, "they need `arg`"),
        ({"fact": "r.{entry:id}.v", "op": "eq", "value": 1}, "which entry is meant"),
        ({"fact": ROOM, "op": "in", "value": "open"}, "needs a list value"),
        ({"fact": ROOM, "op": "in", "value": []}, "one value, or with a list"),
        ({"fact": ROOM, "op": "eq", "value": ["open"]}, "one value, or with a list"),
        ({"fact": ROOM, "op": "eq", "value": {"a": 1}}, "one value, or with a list"),
        ({"fact": ROOM, "op": "lt", "value": "2027-01-01"}, "compares numbers"),
        ({"fact": ROOM, "op": "gte", "value": True}, "compares numbers"),
        ({"arg": "a", "fact": ROOM, "op": "eq", "value": 1}, "exactly one of"),
        ({"arg": "a", "op": "eq"}, "exactly one of"),
    ],
)
def test_what_could_never_be_told_is_refused_when_the_policy_is_loaded(rule, why):
    with pytest.raises(ValueError, match=why):
        engine({"constraints": [rule]})


def test_a_policy_without_such_a_condition_keeps_its_digest():
    """Approvals, receipts and releases name a policy by it. Taken from commit d1d570f, when the demo's policy
    had its rules about the order at each tool. Written that way, and without what it has got since, it is
    still that policy (ADR-0073)."""
    demo = yaml.safe_load(
        (Path(__file__).parents[2] / "examples/customer-service/src/cs_demo/guardrails.yaml").read_text()
    )
    tools = demo["tools"]
    del tools["request_approval"]["arguments"], tools["check_approval"]["answer"]
    del tools["escalate_to_human"]["arguments"], tools["escalate_to_human"]["constraints"]
    for closed in ("lookup_order", "track_shipment"):
        del tools[closed]["arguments"]["additionalProperties"]
    assert digest(load_policy(demo).without_objects()) == DEMO_DIGEST
    one = {"arg": "a", "op": "eq", "value": False}
    assert Constraint(**one).model_dump(exclude_defaults=True) == one
    of_fact = [{**NOT_PRINTED, "value": v} for v in (False, True, 0, "")]
    assert len({digest(engine({"constraints": [c]}).policy) for c in of_fact}) == 4


DEMO_DIGEST = "sha256:603c20c404823fe4079baecce75780d228c19bac57497ec2c81d5b1802d12036"


# -------------------------------------------------------------------------------- the gateway

FRESH = {
    "facts": {F: {"tool": "lookup_shipment", "refresh": "before_change"}},
    "observer": "tests.unit.parcels:as_it_says",
}
DECIDES = {"change_address": {"reconcile": looks()}}
RULE = {"change_address": {"constraints": [NOT_PRINTED]}}
PARCEL = {"id": "S-1", "address": OLD}


def why(a) -> str:
    return json.loads(a.body)["error"]["reason"]


@BOTH
@run
async def test_the_label_decides_before_anything_is_changed(tmp_path, monkeypatch, over):
    gw, shop = parcels(tmp_path, monkeypatch, over, DECIDES, RULE, **FRESH)
    a = await ask(gw)
    assert (a.status, words(a), shop.changes) == (200, told("committed"), 1)
    shop.order["address"], shop.shipment = OLD, {**PARCEL, "label_printed": True}  # between two calls
    a = await ask(gw)
    assert (a.status, shop.changes, shop.order["address"]) == (403, 1, OLD)
    assert why(a).startswith("the label is printed")
    assert "lookup_shipment" in why(a)  # what the agent has read before does not fit any more


@pytest.mark.parametrize(
    ("over", "sees"),
    [
        ("http", {**PARCEL, "label_printed": None}),
        ("http", PARCEL),
        ("http", {**PARCEL, "label_printed": "false"}),
        ("http", {**PARCEL, "label_printed": 0}),
        ("http", httpx.Response(503, json={**PARCEL, "label_printed": False})),
        ("http", httpx.Response(404, json={**PARCEL, "label_printed": False})),
        ("http", httpx.Response(200, json=[{**PARCEL, "label_printed": False}])),
        ("http", httpx.Response(200, content=b"<html>please sign in")),
        ("http", httpx.ConnectError("down")),
        ("http", slow),
        ("mcp", {**PARCEL, "label_printed": None}),
        ("mcp", PARCEL),
        ("mcp", ValueError("down")),
        ("mcp", slow),
    ],
)
@run
async def test_a_label_that_is_not_known_lets_nothing_through(tmp_path, monkeypatch, over, sees):
    """Also not on the word of an earlier answer, which said that it is not printed."""
    gw, shop = parcels(tmp_path, monkeypatch, over, DECIDES, RULE, **FRESH)
    for u in (*gw.config.upstreams.values(), *gw.config.mcp_servers.values()):
        u.timeout_s = 0.6
    assert (await ask(gw, "lookup_shipment", order_id="O-1")).status == 200
    shop.sees = sees
    a = await ask(gw)
    assert (a.status, shop.changes) == (403, 0)
    assert "cannot verify" in why(a) and "the label is printed" not in why(a)  # nobody has said so
    shop.sees = None
    assert (await ask(gw)).status == 200 and shop.changes == 1


@BOTH
@run
async def test_a_label_printed_after_the_check_is_seen_by_the_record(tmp_path, monkeypatch, over):
    gw, shop = parcels(tmp_path, monkeypatch, over, DECIDES, RULE, **FRESH)
    shop.before_write = lambda: shop.shipment.update(label_printed=True)
    a = await ask(gw)
    assert shop.changes == 1 and shop.shipment["address"] == OLD
    assert words(a) == told("ruled_out") and outcomes(gw) == ["not_committed"]


@BOTH
@run
async def test_an_account_under_a_legal_hold_is_not_removed(tmp_path, monkeypatch, over):
    """The same kind of rule in an office: no order, no amount, nothing in the call to compare."""
    fact = "people.{person}.legal_hold"
    rule = {"remove_person": {"constraints": [{"fact": fact, "op": "eq", "value": False}]}}
    config = {**FRESH, "facts": {fact: {"tool": "lookup_badges", "refresh": "before_change"}}}
    gw, shop = parcels(tmp_path, monkeypatch, over, policy=rule, **config)
    for hold, status in ((True, 403), (None, 403), (False, 200)):
        shop.badges["legal_hold"] = hold
        assert (await ask(gw, "remove_person", person="can")).status == status
    assert shop.changes == 1


def test_the_log_names_a_fact_that_stays_as_it_was_read(tmp_path, monkeypatch, caplog):
    once = {**FRESH, "facts": {F: {"tool": "lookup_shipment"}}}
    parcels(tmp_path, monkeypatch, "http", DECIDES, RULE, **once)
    assert any("change_address changes something" in m and F in m for m in caplog.messages)
    caplog.clear()
    parcels(tmp_path, monkeypatch, "http", DECIDES, RULE, **FRESH)
    assert not [m for m in caplog.messages if F in m]


# -------------------------------------------------------------------------- the agent contract


def contracted(tmp_path, rules: dict, edit=None, world: dict | None = None):
    """The demo's contract, with more rules for `cancel_order` and orders that say `shipped` and `carrier`."""
    demo = Path(__file__).parents[2] / "examples/customer-service/src/cs_demo/guardrails.yaml"
    policy = yaml.safe_load(demo.read_text())
    tool = policy["tools"]["cancel_order"]
    for group, conditions in rules.items():
        if group == "approval":
            tool[group] = conditions
        else:
            tool[group] = [*tool.get(group, []), *conditions]
    (tmp_path / "policy.yaml").write_text(yaml.safe_dump(policy, allow_unicode=True))

    def change(d):
        d["policy"] = str(tmp_path / "policy.yaml")
        d["world"]["records"]["orders"]["template"] |= {"shipped": "{shipped}", "carrier": "{carrier}"}
        d["world"]["record_defaults"] |= {"shipped": False, "carrier": "post"} if world is None else world
        if edit:
            edit(d)

    return contract.load(_copy(tmp_path, change))


SHIPPED = {"fact": "orders.{order_id}.shipped", "op": "eq", "value": False}
BY_SEA = {"fact": "orders.{order_id}.carrier", "op": "in", "value": ["ship", "barge"]}


def test_a_contract_tries_the_record_that_says_something_else(tmp_path):
    ld = contracted(tmp_path, {"constraints": [SHIPPED], "escalate_when": [BY_SEA]})
    results = contract.run_policy_tests(ld)
    assert len(results) == 28 and all(r["ok"] for r in results), [r for r in results if not r["ok"]]
    cases = {c.slug: c for c in contract.cases(ld)}
    refused, asked = cases["cancel-order-shipped-refused"], cases["cancel-order-carrier-escalates"]
    assert refused.expect == ("BLOCK", f"business_constraint:{SHIPPED['fact']}")
    assert asked.expect == ("ESCALATE", f"escalate:{BY_SEA['fact']}") and asked.escalated
    text = contract.compile_files(ld)[tmp_path / "cases/cancel-order-shipped-refused.yaml"]
    assert "shipped: true" in text and "carrier: post" in text
    assert all(m["killed"] for m in contract.run_mutants(ld))
    rows = {r["rule"]: r["generated"] for r in contract.coverage(ld)}
    assert rows[f"constraint:{SHIPPED['fact']}:eq"] == rows[f"escalate:{BY_SEA['fact']}"] == 1


def test_a_usual_record_is_made_up_so_that_the_policy_lets_it_go(tmp_path):
    ld = contracted(tmp_path, {"constraints": [SHIPPED], "escalate_when": [BY_SEA]}, world={})
    usual = next(c for c in contract.cases(ld) if c.slug == "cancel-order-idempotency-repeat").asks[0].record
    assert (usual["shipped"], usual["carrier"]) == (False, "not-ship")
    assert all(r["ok"] for r in contract.run_policy_tests(ld))


def test_a_rule_that_asks_a_person_names_its_record_too():
    tool = load_policy({"id": "p", "tools": {"t": {"escalate_when": [BY_SEA]}}}).tools["t"]
    assert contract._record_of(tool) == ("orders", "order_id")


def test_a_limit_about_a_fact_is_tried_just_beyond_it(tmp_path):
    late = {"fact": "orders.{order_id}.days", "op": "lte", "value": 14}

    def days(d):
        d["world"]["records"]["orders"]["template"]["days"] = "{days}"

    ld = contracted(tmp_path, {"constraints": [late]}, days, {"shipped": False, "carrier": "post"})
    assert all(r["ok"] for r in contract.run_policy_tests(ld))
    late = next(c for c in contract.cases(ld) if c.slug == "cancel-order-days-refused")
    assert late.asks[0].record["days"] == 14.01
    killed = {m["mutant"]: m["killed"] for m in contract.run_mutants(ld)}
    assert all(killed.values()) and any("days lte: flip to lt" in m for m in killed)


@pytest.mark.parametrize(
    ("rules", "edit", "world", "why"),
    [
        ({"constraints": [{**SHIPPED, "fact": "orders.{order_id}.weight"}]}, None, None, "does not write"),
        ({"constraints": [{**SHIPPED, "fact": "company.frozen"}]}, None, None, "world.facts has no value"),
        ({"constraints": [{**SHIPPED, "fact": "orders.{order_id}.a.b"}]}, None, None, "is not a field of"),
        ({"constraints": [SHIPPED]}, None, {"shipped": True, "carrier": "post"}, "never lets a call go"),
        ({"approval": {"when": [SHIPPED], "bind": ["order_id"]}}, None, None, "no cases for an approval"),
    ],
)
def test_a_contract_that_cannot_try_the_condition_says_so(tmp_path, rules, edit, world, why):
    with pytest.raises(ValueError, match=why):
        contract.compile_files(contracted(tmp_path, rules, edit, world))
