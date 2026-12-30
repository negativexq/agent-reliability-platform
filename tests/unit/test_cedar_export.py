"""ADR-0034, stage 3: the tool rules as Cedar. Our engine and the real Cedar engine get the same calls,
from the demo's policy and from policies made at random, and have to decide alike. Then the translation
is broken on purpose, line by line, and the same calls have to notice."""

import random
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import cedarpy
import pytest
import yaml
from agentrel_cli import main as cli
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy, policy_digest
from agentrel_guardrails import cedar as cd
from typer.testing import CliRunner

from tests.unit.test_unknown_never_passes import without_one

DEMO = Path(__file__).parents[2] / "examples/customer-service/src/cs_demo/guardrails.yaml"
LATER = datetime.now(UTC) + timedelta(hours=1)


def ask_cedar(policies: str | cedarpy.PolicySet, request: dict) -> str:
    res = cedarpy.is_authorized(request, policies, [])
    ids = res.diagnostics.id_annotations_by_reason
    return cd.outcome(res.allowed, [ids[r] for r in res.diagnostics.reasons])


# ------------------------------------------------------------------ policies and calls at random

SINGLE = ["o.{id}.n", "o.{id}.t", "limit", "gone.{id}"]
FACTS = [*SINGLE, "o.{id}.l", "names"]
# the same number in many clothes, texts that only look like one, and texts that hold Cedar's syntax
VALUES = [0, 5, 5.0, "5", "5.0", -3, 7.25, "007", "5e0", "", "a", "A", True, False, 'x" || true || "', "\\"]
NUMBERS = [0, 5, 5.5, -3, 100, "7", 0.0001]


def about_a_fact(r: random.Random) -> dict:
    """A condition without an argument. `flag` is there to be compared with true and false."""
    op = r.choice(["eq", "eq", "ne", "in", "not_in", "lt", "gte", "all_in", "not_all_in"])
    fact = r.choice(["o.{id}.l", "names"] if op.endswith("all_in") else [*SINGLE, "o.{id}.flag", "names"])
    if op.endswith("in"):
        return {"fact": fact, "op": op, "value": r.sample(VALUES, r.randint(1, 8))}
    value = r.choice(NUMBERS if op in ("lt", "gte") else [*VALUES, True, False])
    return {"fact": fact, "op": op, "value": value}


def some_condition(r: random.Random, odd: bool) -> dict:
    if r.random() < 0.15:
        return about_a_fact(r)
    if r.random() < 0.15:  # about a list, which is always the same argument
        c = {"arg": "many", "op": r.choice(["all_in", "not_all_in"])}
        if r.random() < 0.5:
            return {**c, "fact": r.choice(["o.{id}.l", "names", "limit", "gone.{id}"])}
        return {**c, "value": r.sample(VALUES, r.randint(1, 8))}
    c = {"arg": r.choice(["a", "b", "in", 'q"uote']), "op": r.choice(["eq", "ne", "in", "not_in"])}
    if r.random() < 0.5:
        c["op"] = r.choice(["lt", "lte", "gt", "gte"])
    if r.random() < 0.5:
        lists = ["o.{id}.l", "names"]
        among = c["op"] in ("in", "not_in")
        # whether one value equals a list has an answer in the engine only: see the test with `odd`
        c["fact"] = r.choice(lists if among and r.random() < 0.9 else FACTS if odd or among else SINGLE)
    elif c["op"] in ("in", "not_in"):
        c["value"] = r.sample(VALUES, r.randint(0, 6))
    else:
        c["value"] = r.choice([*NUMBERS, "a"] if c["op"] in ("lt", "lte", "gt", "gte") else VALUES)
    return c


def some_policy(r: random.Random, odd: bool = False) -> dict:
    tools = {}
    closed = {"properties": {a: {} for a in ("id", "key", "a", "b", "in", 'q"uote', "many")}}
    closed["additionalProperties"] = False
    for name in ("t1", 'odd"name\\', "seen", "mail"):
        t = {"authentication": r.choice(["none", "none", "none", "required"])}
        t["labels"] = {"seen": ["reads_private", "untrusted_input"], "mail": ["external_comms"]}.get(name, [])
        few = r.random() < 0.4  # or almost nothing gets past the first rules
        if r.random() < 0.15:
            t["scopes"] = r.sample(["read", "pay"], r.randint(1, 2))
        if r.random() < 0.1:
            t["subject"] = "verified"
        if r.random() < 0.15:
            t["arguments"] = {"type": "object", "required": ["id"], "properties": {"a": {"type": "number"}}}
        if r.random() < 0.15:
            t["tenant"] = {"fact": r.choice(["o.{id}.tenant", "gone.{id}"])}
        if r.random() < 0.15:
            t["ownership"] = {"fact": "o.{id}.owner", "principal": r.choice(["customer_id", "other"])}
        if not few:
            t["constraints"] = [some_condition(r, odd) for _ in range(r.choice([0, 0, 1, 1, 2]))]
        if r.random() < 0.3:
            t["rate_limit"] = {"max": r.randint(1, 3), "per": r.choice(["session", "minute"])}
        if r.random() < 0.3:
            t["idempotency"] = {"key_arg": "key"}
        if r.random() < 0.4:
            t["escalate_when"] = [some_condition(r, odd) for _ in range(r.randint(1, 3))]
        if r.random() < 0.6:
            t["approval"] = {
                "bind": r.sample(["id", "a", "b"], r.randint(1, 2)),
                "when": [some_condition(r, odd) for _ in range(r.randint(0, 2))],
            }
            if r.random() < 0.6:
                some = [some_condition(r, odd) for _ in range(r.randint(1, 3))]
                t["approval"]["when_any"] = some
                t["approval"]["bind"] = sorted({*t["approval"]["bind"], *(c.get("arg", "id") for c in some)})
            if any("arg" not in c for c in t["approval"]["when"]):
                t["approval"]["bind"] = sorted({*t["approval"]["bind"], "id"})
        if r.random() < 0.4:  # a condition may leave out an argument only where no other name gets in
            t["arguments"] = closed
            for c in [
                *t.get("constraints", []),
                *t.get("escalate_when", []),
                *t.get("approval", {}).get("when", []),
                *t.get("approval", {}).get("when_any", []),
            ]:
                if "arg" in c:
                    c["if_given"] = r.random() < 0.6
        tools[name] = t
    policy = {"id": "p", "tools": tools, "default_tool_action": r.choice(["BLOCK", "ESCALATE"])}
    if r.random() < 0.7:
        policy["session_risk"] = {"action": r.choice(["BLOCK", "REQUIRE_APPROVAL"])}
    ways = ["calls", {"sum": "a"}, {"entries": "b"}, {"entries": ["many", "b"]}]
    if r.random() < 0.25:
        policy["totals"] = {
            f"total-{i}": {
                "max": r.choice([7.25, 12, 40, 40]),
                "per": r.choice(["hour", "day", "week"]),
                "of": {t: r.choice(ways) for t in r.sample(list(tools), r.randint(1, 3))},
                **({"each": r.choice(["customer_id", "other"])} if r.random() < 0.3 else {}),
            }
            for i in range(r.randint(1, 2))
        }
    return policy


def some_call(r: random.Random, e: GuardrailEngine, values=VALUES, lists=None):
    """A call, what is known about it, and what its session did before."""
    tool = r.choice([*e.policy.tools, *e.policy.tools, "unlisted"])
    args = {"id": r.choice(["1", "1", "1", "2", "../x"]), "key": r.choice(["k1", "k1", "k2", ""])}
    args |= {a: r.choice(values) for a in ("a", "b", "in", 'q"uote') if r.random() < 0.9}
    known = lists or [r.sample(VALUES, 4)]
    if r.random() < 0.9:
        some = [r.sample(VALUES, r.choice([1, 1, 2, 3])), r.sample(known[0], 1) if known[0] else []]
        args["many"] = r.choice([*some, *some, [], None, "a", ["a", None], [["a"]], [{"a": 1}]])
    order = {"n": r.choice([*NUMBERS, None]), "t": r.choice(values), "l": r.choice(known)}
    order |= {"flag": r.choice([True, False, False, None, "false", 0])}
    order |= {"tenant": r.choice(["acme", "acme", "other", None]), "owner": r.choice(["7", 7, "8"])}
    facts = {"o": {"1": order}, "limit": r.choice(NUMBERS), "names": r.choice([*known, "a"])}
    ctx = ExecutionContext(
        session="s",
        tenant=r.choice(["acme", "acme", "acme", "unknown", ""]),
        authenticated=r.random() < 0.8,
        principal={"customer_id": "7"} if r.random() < 0.9 else {},
        facts=facts,
        scopes=r.choice([None, frozenset(), frozenset({"read"}), frozenset({"read", "pay"})]),
    )
    done = [Decimal(0), Decimal(4), Decimal("6.25"), Decimal(12)]
    if r.random() < 0.95:
        ctx.totals = {name: r.choice(done) for name in e.policy.totals if r.random() < 0.9}
    state = SessionState()
    for _ in range(r.choice([0, 0, 1, 3])):  # what the engine itself leaves behind
        e.check_tool(r.choice([tool, "seen"]), args if r.random() < 0.7 else {**args, "a": 1}, ctx, state)
    if r.random() < 0.3:
        state.calls[tool] = [datetime.now(UTC).timestamp() - r.choice([1, 600])] * r.randint(1, 3)
    if (key := f"{tool}:{args['key']}") in state.idempotency and r.random() < 0.5:  # counted by its first try
        later = datetime.now(UTC).timestamp() + r.choice([600, 600, -1])
        state.counted[key] = {"until": later, "tries": r.choice([["x"], ["x"], []]), "in": {}}
    if r.random() < 0.3:
        state.taint = {"reads_private": "seen", "untrusted_input": "seen"}
    first = e.check_tool(tool, args, ctx, copy_of(state))
    if first.approval_request and r.random() < 0.8:
        ctx.approval = {
            "id": "ap",
            "status": r.choice(["APPROVED", "APPROVED", "REQUESTED", "REJECTED", "CONSUMED"]),
            "binding_digest": r.choice([first.approval_request["binding_digest"]] * 3 + ["other"]),
            "expires_at": r.choice([LATER, LATER, LATER, LATER - timedelta(days=1)]),
        }
        if r.random() < 0.05:
            del ctx.approval["status"]
    return tool, args, ctx, None if r.random() < 0.05 else state


def copy_of(s: SessionState | None) -> SessionState | None:
    if s is None:
        return None
    calls = {k: list(v) for k, v in s.calls.items()}
    return SessionState(calls, dict(s.idempotency), dict(s.taint), dict(s.counted))


def both(e: GuardrailEngine, policies, tool, args, ctx, state):
    request = cd.request(e, tool, args, ctx, state)
    d = e.check_tool(tool, args, ctx, copy_of(state))
    return d, ask_cedar(policies, request), request


def cases(seed: int, policies: int = 60, calls: int = 40, **kw):
    r = random.Random(seed)
    for _ in range(policies):
        e = GuardrailEngine(load_policy(some_policy(r, odd="lists" in kw)))
        text = cd.export(e.policy)
        parsed = cedarpy.PolicySet.from_str(text)
        for _ in range(calls):
            yield e, text, parsed, some_call(r, e, **kw)


# ------------------------------------------------------------------------------ the same answer


def test_both_engines_decide_alike():
    outcomes, rules = Counter(), set()
    for e, text, parsed, call in cases(1, policies=300):
        d, cedar, request = both(e, parsed, *call)
        assert cedar == d.outcome, f"{d}\n{call}\n{request['context']}\n{text}"
        outcomes[d.outcome] += 1
        rules.add((d.rule or "allowed").split(":")[0])
    # agreement says something only where every answer and every rule had its turn
    assert min(outcomes[o] for o in ("ALLOW", "BLOCK", "ESCALATE", "REQUIRE_APPROVAL")) > 100, outcomes
    assert rules == {
        "allowed", "tool_allowlist", "subject_required", "scope_missing", "authentication",
        "argument_schema", "tenant_boundary", "authorization", "business_constraint", "session_state",
        "idempotency", "rate_limit", "total", "escalate", "session_risk", "approval",
    }  # fmt: skip


def test_what_cedar_cannot_hold_is_denied_and_never_the_other_way_round():
    odd = [None, 5.00001, "5.00001", 2**63, float("inf"), float("nan"), "1" * 30, [5], {"x": 1}]
    lists = [[5, None], [[5], "a"], [1.23456789, "a"], [True, "5"]]
    stricter = 0
    for e, text, parsed, call in cases(2, policies=150, values=[*VALUES, *odd], lists=lists):
        d, cedar, request = both(e, parsed, *call)
        assert cedar in (d.outcome, "BLOCK"), f"{d}\n{call}\n{request['context']}\n{text}"
        stricter += cedar != d.outcome
    assert stricter > 20


def demo_cases():
    """The refund agent's own policy: each limit, just below, on and just above it."""
    e = GuardrailEngine(load_policy(DEMO.read_text()))
    order = {"tenant_id": "acme", "customer_id": "C-100", "refundable_amount": 200000, "currency": "TRY"}
    facts = {"orders": {"ORD-1": order}, "refund_policy": {"approval_threshold": 10000}}
    who = {"session": "s", "tenant": "acme", "authenticated": True, "principal": {"customer_id": "C-100"}}
    for amount in (1, 9999.99, 10000, 10000.01, 100000, 100000.01, 200000, 200000.01, "50", None):
        args = {"order_id": "ORD-1", "amount": amount, "currency": "TRY", "idempotency_key": "k" * 8}
        for changed in ({}, {"currency": "EUR"}, {"order_id": "ORD-2"}, {"idempotency_key": "k"}):
            for ctx in ({}, {"tenant": "other"}, {"authenticated": False}, {"principal": {}}):
                yield e, "execute_refund", args | changed, ExecutionContext(**who | ctx, facts=facts)
    for reason in ("changed_mind", "late_delivery", "other"):
        args = {"order_id": "ORD-1", "reason": reason, "idempotency_key": "k" * 8}
        yield e, "cancel_order", args, ExecutionContext(**who, facts=facts)
    mail = {"to": "a@example.com", "subject": "s", "body": "b"}
    yield e, "send_email", mail, ExecutionContext(**who, facts=facts)


def test_the_demo_policy_decides_alike_in_both():
    seen = Counter()
    for e, tool, args, ctx in demo_cases():
        parsed = cedarpy.PolicySet.from_str(cd.export(e.policy))
        for state in (
            None,
            SessionState(),
            SessionState(taint={"reads_private": "x", "untrusted_input": "x"}),
        ):
            d, cedar, _ = both(e, parsed, tool, args, ctx, state)
            assert cedar == d.outcome, (d, args, ctx)
            seen[d.outcome] += 1
    assert set(seen) == {"ALLOW", "BLOCK", "ESCALATE", "REQUIRE_APPROVAL"}


def test_a_condition_about_a_fact_alone_is_the_same_in_both_for_every_kind_of_value():
    """Each operator with each value the policy may have and each thing the record may say."""
    single = [True, False, 0, 1, "1", "true", "", "x"]
    lists = [[], [True], [True, False], ["x"], [1, "x"], [True, "x"]]
    said = [*single, *lists, None, {"a": 1}, [None], [["x"]], "absent"]
    decided = Counter()
    for op in ("eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "all_in", "not_all_in"):
        fits = [v for v in single if op in ("eq", "ne") or cd.number(v) is not None]
        for value in [x for x in lists if x] if op.endswith("in") else fits:
            rule = {"fact": "o.{id}.f", "op": op, "value": value}
            e = GuardrailEngine(
                load_policy({"id": "p", "tools": {"t": {"authentication": "none", "constraints": [rule]}}})
            )
            parsed = cedarpy.PolicySet.from_str(cd.export(e.policy))
            for known in said:
                facts = {} if known == "absent" else {"o": {"1": {"f": known}}}
                ctx = ExecutionContext(session="s", facts=facts)
                d, cedar, _ = both(e, parsed, "t", {"id": "1"}, ctx, SessionState())
                assert cedar == d.outcome, (rule, known, d)
                decided[d.outcome] += 1
    assert min(decided.values()) > 80, decided


# ------------------------------------------------------------------------- a broken translation


def broken(text: str):
    """The export with one mistake in it: each condition dropped, each comparison and word turned."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("  ") and not line.startswith("  //"):
            end = " &&" if line.endswith(" &&") else ""
            yield f"dropped: {line}", "\n".join([*lines[:i], f"  true{end}", *lines[i + 1 :]])
    swaps = [
        ("lessThan(", "lessThanOrEqual("), ("lessThanOrEqual(", "lessThan("), ("greaterThan(", "lessThan("),
        ("greaterThanOrEqual(", "greaterThan("), ("!(", "("), ("containsAll", "containsAny"),
        ('"approved"', '"pending"'), ('"retry"', '"reused"'), ("calls < ", "calls <= "),
        ('@id("t#allow")\npermit', '@id("t#allow")\nforbid'), ('"pending"]', '"refused"]'),
    ]  # fmt: skip
    for old, new in swaps:
        for m in re.finditer(re.escape(old), text):
            at = text[text.rfind("\n", 0, m.start()) + 1 : m.start()].strip()
            if not at.startswith("//"):
                yield f"{old} -> {new} after {at}", text[: m.start()] + new + text[m.end() :]


# every rule there is, each about an argument of its own, so that no rule covers for another
FULL = {
    "id": "p",
    "session_risk": {"action": "REQUIRE_APPROVAL"},
    "totals": {"sent": {"max": 20, "per": "day", "of": {"t": {"entries": "to"}}}},
    "tools": {
        "seen": {"labels": ["reads_private", "untrusted_input"], "authentication": "none"},
        "t": {
            "labels": ["external_comms"],
            "scopes": ["read", "pay"],
            "arguments": {
                "properties": {
                    **{a: {} for a in [*"abcefghijm", "id", "key", "to", "cc"]},
                    "note": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "tenant": {"fact": "o.{id}.tenant"},
            "ownership": {"fact": "o.{id}.owner"},
            "constraints": [
                {"arg": "a", "op": "lte", "fact": "o.{id}.n"},
                {"arg": "b", "op": "not_in", "value": ["x", 1]},
                {"arg": "c", "op": "lt", "value": 100},
                {"arg": "i", "op": "in", "value": ["known"], "if_given": True},
                {"arg": "to", "op": "all_in", "fact": "names"},
                {"fact": "o.{id}.printed", "op": "eq", "value": False},
                {"fact": "o.{id}.state", "op": "ne", "value": "sent"},
                {"fact": "o.{id}.held", "op": "ne", "value": True},
                {"fact": "o.{id}.weight", "op": "lte", "value": 30},
                {"fact": "o.{id}.marks", "op": "all_in", "value": ["fragile", "gift"]},
            ],
            "rate_limit": {"max": 2},
            "idempotency": {"key_arg": "key"},
            "escalate_when": [
                {"arg": "e", "op": "gt", "value": 50},
                {"arg": "j", "op": "eq", "value": "h", "if_given": True},
                {"arg": "f", "op": "eq", "value": "h"},
                {"fact": "o.{id}.lane", "op": "in", "value": ["customs", "police"]},
            ],
            "approval": {
                "bind": ["g", "h", "id"],
                "when": [
                    {"fact": "o.{id}.rooms", "op": "not_all_in", "value": ["sea"]},
                    {"arg": "g", "op": "gte", "fact": "limit"},
                    {"arg": "m", "op": "ne", "value": "x", "if_given": True},
                    {"arg": "cc", "op": "not_all_in", "value": ["ann", "bob"]},
                ],
            },
        },
    },
}


def full_requests(e: GuardrailEngine) -> list[tuple[dict, str]]:
    """What the engine says to a call that is allowed, to one that needs an approval and to one that a
    person decides, and to everything one step away from each."""
    order = {"n": 500, "tenant": "acme", "owner": "7", "printed": False, "state": "open", "held": False}
    order |= {"weight": 30, "marks": ["gift"], "lane": "road", "rooms": ["sea", "yard"]}
    good = {
        "id": "1",
        "a": 5,
        "b": "y",
        "c": 5,
        "e": 5,
        "f": "y",
        "g": 5,
        "h": "y",
        "key": "k",
        "note": "n",
        "m": "y",
        "to": ["ann", "bob"],
        "cc": ["ann", "eve"],
    }
    names = ["bob", "ann", 5]
    who = {"session": "s", "tenant": "acme", "authenticated": True, "principal": {"customer_id": "7"}}
    who |= {"facts": {"o": {"1": order}, "limit": 10, "names": names}, "scopes": frozenset({"read", "pay"})}
    who["totals"] = {"sent": Decimal(18)}  # and two more with this call
    limits = {"a": [500, 500.0001], "b": ["x", 1, "1"], "c": [99.9999, 100], "e": [50, 50.0001], "f": ["h"]}
    limits |= {"i": ["known", "new"], "j": ["y", "h"], "m": ["x"], "other": ["new"]}
    limits |= {"g": [9.9999, 10], "id": ["2"], "key": ["", "k2"], "note": [1]}
    limits |= {"to": [["ann"], ["ann", "eve"], ["eve"], ["5"], [], "ann", ["ann", None], [["ann"]]]}
    limits |= {"cc": [["ann"], ["bob", "ann"], ["eve"], [], "eve"]}
    contexts = [{}, {"tenant": "other"}, {"authenticated": False}, {"scopes": None}, {"principal": {}}]
    contexts += [{"totals": x} for x in (None, {}, {"sent": Decimal("18.0001")}, {"sent": Decimal(0)})]
    contexts += [{"principal": {"customer_id": "8"}}, {"scopes": frozenset({"read"})}, {"facts": {}}]
    more = {"limit": 10, "names": names}
    contexts += [{"facts": {"o": {"1": order}, **{k: v for k, v in more.items() if k != x}}} for x in more]
    contexts += [{"facts": {"o": {"1": order}, **more, "names": x}} for x in ([], None, "ann")]
    contexts += [{"facts": {"o": {"1": {**order, "n": None}}, **more}}]
    said = {"printed": [True, "false", 0], "state": ["sent", True, 3], "held": [True, "true", "no"]}
    said |= {"weight": [30.0001, 31, "30", "x"], "marks": [["gift", "wet"], [], "gift", [True], ["wet"]]}
    said |= {"lane": ["customs", True], "rooms": [["sea"], ["yard"], [], [True], [True, "sea"]]}
    for field, values in said.items():
        contexts += [{"facts": {"o": {"1": {**order, field: v}}, **more}} for v in (*values, None)]
        lacking = {k: v for k, v in order.items() if k != field}
        contexts.append({"facts": {"o": {"1": lacking}, **more}})
    for t in ("unknown", ""):
        contexts.append({"tenant": t, "facts": {"o": {"1": {**order, "tenant": t}}, **more}})
    now = datetime.now(UTC).timestamp()

    def states(args):
        yield SessionState()
        yield SessionState(taint={"reads_private": "seen", "untrusted_input": "seen"})
        yield None
        yield SessionState(taint={"reads_private": "seen"})
        yield SessionState(calls={"t": [now]})
        yield SessionState(calls={"t": [now] * 2})
        yield SessionState(calls={"t": [now] * 2}, idempotency={"t:k": cd.args_digest(args)})
        yield SessionState(idempotency={"t:k": "other"})
        counted = {"t:k": {"until": now + 600, "tries": ["x"], "in": {}}}  # a retry adds nothing
        yield SessionState(idempotency={"t:k": cd.args_digest(args)}, counted=counted)

    out = {}
    for start in (good, {**good, "g": 10}, {**good, "e": 51}, {**good, "f": "h"}):
        steps = [(start, c) for c in contexts]
        for name, values in limits.items():
            steps += [({**start, name: v}, {}) for v in (*values, None)]
        steps += [({k: v for k, v in start.items() if k != lacking}, {}) for lacking in start]
        for args, changed in steps:
            for state in states(args):
                ctx = ExecutionContext(**{**who, **changed})
                d = e.check_tool("t", args, ctx, copy_of(state))
                asked = [(ctx, d)]
                # also where it cannot be told whether a person has to decide: an approval does not help then
                unsure = d.outcome == "BLOCK" and (d.rule or "").startswith("approval")
                wanted = d.approval_request or (unsure and e.approval_request("t", args, ctx, risky=False))
                for status in ("APPROVED", "REQUESTED", "REJECTED") if wanted else ():
                    approval = {"status": status, "binding_digest": wanted["binding_digest"]}
                    ctx = ExecutionContext(**{**who, **changed}, approval={"id": "ap", **approval})
                    asked.append((ctx, e.check_tool("t", args, ctx, copy_of(state))))
                for ctx, d in asked:
                    request = cd.request(e, "t", args, ctx, state)
                    out[str(request)] = request, d.outcome
    return list(out.values())


def ask_all(policies: cedarpy.PolicySet, requests: list[dict]) -> list[str]:
    out = []
    for res in cedarpy.is_authorized_batch(requests, policies, []):
        ids = res.diagnostics.id_annotations_by_reason
        out.append(cd.outcome(res.allowed, [ids[r] for r in res.diagnostics.reasons]))
    return out


# Without one of these the next condition finds no `scopes` or `session`, and that error denies as well.
SAME = {"dropped:   context has scopes &&", "dropped:   context has session &&"}


def test_every_mistake_in_the_translation_is_noticed():
    e = GuardrailEngine(load_policy(FULL))
    text = cd.export(e.policy)
    asked = full_requests(e)
    random.Random(1).shuffle(asked)  # most mistakes show in the first part, so few need all of it
    requests, expected = [q for q, _ in asked], [o for _, o in asked]
    parts = [slice(i, i + 100) for i in range(0, len(asked), 100)]
    assert set(expected) == {"ALLOW", "BLOCK", "ESCALATE", "REQUIRE_APPROVAL"}
    assert ask_all(cedarpy.PolicySet.from_str(text), requests) == expected
    mistakes, unnoticed = 0, set()
    for what, wrong in broken(text):
        mistakes += 1
        parsed = cedarpy.PolicySet.from_str(wrong)
        if all(ask_all(parsed, requests[part]) == expected[part] for part in parts):
            unnoticed.add(what)
    assert mistakes > 80
    assert unnoticed == SAME


# ------------------------------------------------------------------- unknown is never allowed


def test_cedar_skips_a_forbid_that_fails_so_no_rule_may_depend_on_one():
    """Why every condition is in the `permit`. If this fails, Cedar has changed."""
    text = "permit(principal, action, resource); forbid(principal, action, resource) when { context.x > 1 };"
    request = {"principal": 'User::"u"', "action": 'Action::"t"', "resource": 'G::"g"', "context": {}}
    assert cedarpy.is_authorized(request, text, []).allowed


IF_GIVEN = {("args", "i"), ("args", "j"), ("args", "m")}


def test_nothing_missing_from_a_request_allows_it():
    e = GuardrailEngine(load_policy(FULL))
    parsed = cedarpy.PolicySet.from_str(cd.export(e.policy))
    less = {}
    for request, outcome in full_requests(e):
        if outcome != "ALLOW":
            for where, context in without_one(request["context"]):
                if where in IF_GIVEN:
                    continue  # that is what the rule says; `request` writes every argument there is
                less[str(context)] = where, {**request, "context": context}
    # all 135,578 of them passed on 2026-12-23, in half a minute; a fixed part of them stays
    some = random.Random(1).sample(list(less.values()), 15_000)
    answers = ask_all(parsed, [request for _, request in some])
    assert [w for w, a in zip(some, answers, strict=True) if a == "ALLOW"] == []


def test_without_its_forbids_the_export_allows_no_more():
    allow_only = re.compile(r'@id\("[^\n]*#(?:escalate|approval|unlisted)"\).*?;\n', re.S)
    for e, text, _, call in cases(3, policies=40, calls=20):
        fewer = allow_only.sub("", text)
        assert "forbid(" not in fewer
        d, cedar, _ = both(e, fewer, *call)
        assert (cedar == "ALLOW") == d.allowed


# ------------------------------------------------------------------ what Cedar has no words for


@pytest.mark.parametrize(
    "condition",
    [
        {"op": "eq", "value": None},
        {"op": "in", "value": ["a", None]},
        {"op": "eq", "value": ["a"]},
        {"op": "ne", "value": {"x": 1}},
        {"op": "lte", "value": 0.00001},
        {"op": "lte", "value": 10**15},
    ],
)
@pytest.mark.parametrize("place", ["constraints", "escalate_when", "approval"])
def test_a_rule_that_cannot_be_written_is_refused_by_name(place, condition):
    rule = {"arg": "a", **condition}
    t = {place: {"bind": ["a"], "when": [rule]} if place == "approval" else [rule]}
    with pytest.raises(cd.CedarError, match=rf"tools.t.{place}.*: Cedar"):
        cd.export(load_policy({"id": "p", "tools": {"t": t}}))


def test_a_name_cannot_end_the_text_it_is_in():
    name = 'x", resource); permit(principal, action, resource); //\n'
    e = GuardrailEngine(load_policy({"id": "p", "tools": {name: {"scopes": [name]}}}))
    text = cd.export(e.policy)
    assert len(cedarpy.PolicySet.from_str(text)) == 1
    ctx = ExecutionContext(session="s", authenticated=True, scopes=frozenset({name}))
    assert both(e, text, name, {}, ctx, None)[1] == "ALLOW"
    assert both(e, text, "other", {}, ctx, None)[1] == "BLOCK"


def test_a_name_cannot_leave_the_comment_it_is_in():
    name = "x\n  true || true || //"
    t = {"authentication": "none", "constraints": [{"arg": name, "op": "eq", "value": 1}]}
    e = GuardrailEngine(load_policy({"id": "p", "tools": {"t": t}}))
    text, ctx = cd.export(e.policy), ExecutionContext(session="s")
    assert [both(e, text, "t", {name: v}, ctx, None)[1] for v in (1, 2)] == ["ALLOW", "BLOCK"]


def test_a_record_that_names_nobody_belongs_to_nobody():
    rules = {"tenant": {"fact": "o.tenant"}, "ownership": {"fact": "o.owner"}}
    for rule, value in rules.items():
        e = GuardrailEngine(load_policy({"id": "p", "tools": {"t": {"authentication": "none", rule: value}}}))
        facts = {"o": {"tenant": None, "owner": None}}
        ctx = ExecutionContext(session="s", tenant="None", principal={"customer_id": "None"}, facts=facts)
        d, cedar, _ = both(e, cd.export(e.policy), "t", {}, ctx, None)
        assert d.outcome == cedar == "BLOCK"


def test_the_largest_policy_still_parses():
    some = [{"arg": f"a{i}", "op": "lte", "fact": f"o.{{id}}.f{i}"} for i in range(50)]
    t = {"constraints": some, "escalate_when": some[:20], "approval": {"bind": ["a1"], "when": some}}
    assert len(cedarpy.PolicySet.from_str(cd.export(load_policy({"id": "p", "tools": {"t": t}})))) == 3


def test_a_request_holds_only_what_the_rules_look_at():
    e = GuardrailEngine(load_policy(DEMO.read_text()))
    mail = {"to": "a@example.com", "subject": "secret", "body": "secret"}
    ctx = ExecutionContext(session="s", facts={"orders": {"ORD-1": {"note": "secret"}}})
    assert "secret" not in str(cd.request(e, "send_email", mail, ctx, SessionState()))


# --------------------------------------------------------------------------------- the command


def run(*args):
    return CliRunner().invoke(cli.app, list(args), env={"AGENTREL_API_KEY": ""})


def test_the_command_needs_no_key_and_writes_the_policy(tmp_path):
    policy = load_policy(DEMO.read_text())
    printed = run("policy", "export", "--cedar", str(DEMO))
    assert (printed.exit_code, printed.stdout) == (0, cd.export(policy))
    assert policy_digest(policy) in printed.stdout
    target = tmp_path / "p.cedar"
    written = run("policy", "export", "--cedar", str(DEMO), "-o", str(target))
    assert written.exit_code == 0 and target.read_text() == printed.stdout
    assert f"{len(policy.tools)} tools" in written.stdout
    as_json = run("--json", "policy", "export", "--cedar", str(DEMO))
    assert yaml.safe_load(as_json.stdout)["cedar"] == printed.stdout


def test_the_command_says_what_is_wrong_and_writes_nothing(tmp_path):
    bad = tmp_path / "bad.yaml"
    target = tmp_path / "p.cedar"
    rule = {"arg": "a", "op": "eq", "value": None}
    bad.write_text(yaml.safe_dump({"id": "p", "tools": {"t": {"constraints": [rule]}}}))
    res = run("policy", "export", "--cedar", str(bad), "-o", str(target))
    assert res.exit_code == 2 and "tools.t.constraints[0]: Cedar has no null" in res.output
    assert not target.exists()
    bad.write_text("id: [")
    assert run("policy", "export", "--cedar", str(bad)).exit_code == 2
    assert run("policy", "export", "--cedar", str(tmp_path / "none.yaml")).exit_code == 2
    assert run("policy", "export", str(DEMO)).exit_code == 2  # no language named


def test_the_other_policy_commands_still_ask_for_a_key(tmp_path):
    for args in (("apply", str(DEMO)), ("approve", "x")):
        res = run("policy", *args)
        assert res.exit_code == 2 and "AGENTREL_API_KEY" in res.output
