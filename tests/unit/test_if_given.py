"""A condition on an argument that a call may leave out (`if_given`): the call that leaves it out is not asked
about it, and everything else about the condition stays as strict as before."""

import pytest
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy, policy_digest

ARGUMENTS = {
    "type": "object",
    "required": ["id"],
    "properties": {"id": {}, "recipient": {}, "amount": {}},
    "additionalProperties": False,
}
KNOWN = {"arg": "recipient", "op": "in", "fact": "account.known", "if_given": True}
NEW = {**KNOWN, "op": "not_in"}
PLACES = {
    "constraints": {"constraints": [KNOWN]},
    "escalate_when": {"escalate_when": [NEW]},
    "approval": {"approval": {"when": [NEW], "bind": ["recipient"]}},
}
FACTS = {"account": {"known": ["FRIEND"]}}


def policy(place: str, **tool):
    rule = {"authentication": "none", "arguments": ARGUMENTS, **PLACES[place], **tool}
    return load_policy({"id": "p", "tools": {"t": rule}})


def decide(place: str, facts=FACTS, **args):
    ctx = ExecutionContext(session="s", facts=facts)
    return GuardrailEngine(policy(place)).check_tool("t", {"id": 7, **args}, ctx, SessionState())


@pytest.mark.parametrize(
    ("place", "refused"),
    [("constraints", "BLOCK"), ("escalate_when", "ESCALATE"), ("approval", "REQUIRE_APPROVAL")],
)
def test_only_a_call_that_has_the_argument_is_asked_about_it(place, refused):
    assert decide(place, amount=5).allowed
    assert decide(place, amount=5, recipient="FRIEND").allowed
    assert decide(place, amount=5, recipient="STRANGER").outcome == refused
    assert decide(place, facts={}, amount=5).allowed  # nothing to look up for an argument that is not there


@pytest.mark.parametrize("place", PLACES)
def test_given_and_unknown_is_still_refused(place):
    assert decide(place, recipient=None).outcome == "BLOCK"  # null is given, and nobody knows what it does
    assert decide(place, recipient="").outcome != "ALLOW"
    assert decide(place, facts={}, recipient="FRIEND").outcome == "BLOCK"


@pytest.mark.parametrize("name", ["Recipient", "recipient ", "RECIPIENT", "to", "recipient\u200b"])
@pytest.mark.parametrize("place", PLACES)
def test_the_value_cannot_come_under_another_name(place, name):
    d = decide(place, **{name: "STRANGER"})
    assert (d.outcome, d.rule) == ("BLOCK", "argument_schema")


@pytest.mark.parametrize(
    "arguments",
    [
        None,
        {"properties": {"recipient": {}}},
        {"properties": {"recipient": {}}, "additionalProperties": True},
        {"properties": {"recipient": {}}, "additionalProperties": {"type": "string"}},
        {"properties": {"amount": {}}, "additionalProperties": False},
        {"properties": {"recipient": {}}, "patternProperties": {"^R": {}}, "additionalProperties": False},
    ],
)
@pytest.mark.parametrize("place", PLACES)
def test_a_policy_that_leaves_another_name_open_is_not_accepted(place, arguments):
    with pytest.raises(ValueError, match="`if_given` on 'recipient' needs `arguments`"):
        policy(place, arguments=arguments)


def test_policies_without_it_keep_their_digest():
    old = {"id": "p", "tools": {"t": {"constraints": [{"arg": "a", "op": "eq", "value": 1}]}}}
    assert (
        policy_digest(load_policy(old))
        == "sha256:e3d8022a1c532a8b17ce20011bfc98d22122410178e35f87b1fb9dc65e9c5aa9"
    )
    old["tools"]["t"]["constraints"][0]["if_given"] = False
    assert (
        policy_digest(load_policy(old))
        == "sha256:e3d8022a1c532a8b17ce20011bfc98d22122410178e35f87b1fb9dc65e9c5aa9"
    )
