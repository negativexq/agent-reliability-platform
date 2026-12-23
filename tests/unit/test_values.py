"""When two values of a tool call are the same. Found on 2026-12-23, while the policy was translated to
Cedar: numbers were compared as floats, and a text was a number whenever Python could read it as one."""

import random
from decimal import Decimal
from fractions import Fraction

import pytest
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, binding_digest, load_policy
from agentrel_guardrails.tokens import args_digest
from agentrel_guardrails.values import number, same_as

ACCOUNT, NEXT = 12345678901234567890, 12345678901234567891  # one float, two accounts


def decides(op, value, arg) -> str:
    rule = {"arg": "a", "op": op, "value": value}
    tools = {"t": {"authentication": "none", "constraints": [rule]}}
    e = GuardrailEngine(load_policy({"id": "p", "tools": tools}))
    return e.check_tool("t", {"a": arg}, ExecutionContext("s"), SessionState()).outcome


OLD = "sha256:e4db0918a3e34832e7fe7249c28461066d0475f4fd0f8f829e359066b9650348"  # before the change
SAME = [
    (5, 5.0),
    (5, "5"),
    (5, "5.0"),
    (100, "100.00"),
    (0, -0.0),
    (0, "-0"),
    (0.3, 0.1 + 0.2),
    (1e22, 10**22),
]
SAME += [(ACCOUNT, str(ACCOUNT)), ("a", "a"), (True, True), ([5, "a"], [5.0, "a"]), ({"x": 5}, {"x": "5"})]
DIFFERENT = [(ACCOUNT, NEXT), (str(ACCOUNT), str(NEXT)), (5, 5.0001), (1, True), (0, False), ([1], [True])]
DIFFERENT += [
    ("7", "007"),
    ("5", " 5"),
    ("905", "+905"),
    ("0e12", "0e34"),
    ("100000", "1e5"),
    ("1000", "1_000"),
]
DIFFERENT += [
    ("a", "A"),
    ("", 0),
    ([1, 2], [2, 1]),
    ({"x": 1}, {"y": 1}),
    ("true", True),
    ("٥", 5),
    (1e-9, 0),
]


@pytest.mark.parametrize(("left", "right"), SAME)
def test_the_same_value_in_other_clothes(left, right):
    for a, b in ((left, right), (right, left)):
        assert decides("eq", a, b) == decides("in", [a], b) == "ALLOW"
        assert decides("ne", a, b) == decides("not_in", [a], b) == "BLOCK"  # no list of what is forbidden


@pytest.mark.parametrize(("left", "right"), DIFFERENT)
def test_two_values_are_not_the_same_because_they_look_alike(left, right):
    for a, b in ((left, right), (right, left)):
        assert decides("eq", a, b) == decides("in", [a], b) == "BLOCK"
        assert decides("ne", a, b) == decides("not_in", [a], b) == "ALLOW"


def test_a_large_number_is_compared_digit_by_digit():
    assert decides("lte", ACCOUNT, ACCOUNT) == "ALLOW" and decides("lte", ACCOUNT, NEXT) == "BLOCK"
    assert decides("lt", ACCOUNT, ACCOUNT) == "BLOCK" and decides("gt", ACCOUNT, NEXT) == "ALLOW"


@pytest.mark.parametrize(
    "arg", [float("inf"), float("-inf"), float("nan"), "-inf", "nan", "Infinity", "", True, "1e3"]
)
@pytest.mark.parametrize("op", ["lt", "lte", "gt", "gte"])
def test_what_is_not_a_finite_number_is_neither_above_nor_below(op, arg):
    assert decides(op, 500, arg) == "BLOCK"


@pytest.mark.parametrize("arg", [float("inf"), float("nan")])
def test_a_number_without_a_value_is_not_known_to_differ(arg):
    assert {decides(op, v, arg) for op, v in (("eq", 5), ("ne", 5), ("in", [5]), ("not_in", [5]))} == {
        "BLOCK"
    }


def test_an_approval_for_one_account_is_not_an_approval_for_the_next():
    pay = {"authentication": "none", "approval": {"bind": ["to"]}}
    e = GuardrailEngine(load_policy({"id": "p", "tools": {"pay": pay}}))
    asked = e.check_tool("pay", {"to": ACCOUNT}, ExecutionContext("s"), SessionState()).approval_request
    given = {"id": "ap", "status": "APPROVED", "binding_digest": asked["binding_digest"]}
    outcomes = [
        e.check_tool("pay", {"to": to}, ExecutionContext("s", approval=given), SessionState()).rule
        for to in (ACCOUNT, NEXT)
    ]
    assert outcomes == [None, "approval:binding_mismatch"]


def test_digests_of_ordinary_numbers_did_not_change():
    bound = {"actor": "a", "tenant": "t", "execution": "e", "action": "refund"}
    params = {"n": 100, "x": 100.5, "z": 0, "big": 2**53, "neg": -7, "ok": True, "none": None}
    assert binding_digest(**bound, params=params) == OLD
    assert args_digest({"n": 100.0}) == args_digest({"n": 100}) != args_digest({"n": "100"})
    assert args_digest({"n": ACCOUNT}) != args_digest({"n": NEXT})


def test_same_and_order_agree_with_exact_arithmetic():
    r = random.Random(1)
    seen = set()
    for _ in range(20_000):
        digits = r.choice([2, 5, 20, 40])
        places = r.choice([0, 1, 4, 8])
        n = r.randint(-(10**digits), 10**digits)
        m = n + r.choice([0, 0, 1, -1, 10])
        a, b = Decimal((n < 0, tuple(map(int, str(abs(n)))), -places)), Decimal(f"{m}e-{places}")
        left, right = format(a, "f"), format(b, "f") + ("0" if places else r.choice(["", ".0"]))
        equal = Fraction(a) == Fraction(b)
        assert (same_as(left) == same_as(right)) is equal, (left, right)
        assert (number(left) < number(right)) is (Fraction(a) < Fraction(b))
        seen.add((digits, equal))
    assert len(seen) == 8
