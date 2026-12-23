"""ADR-0034, stage 4: a session that read private data and saw outside content sends nothing out without a
person."""

import json
from pathlib import Path

import pytest
import yaml
from agentrel_gateway.config import ConfigError
from agentrel_guardrails import (
    ExecutionContext,
    GuardrailEngine,
    SessionState,
    load_policy,
    policy_digest,
)
from agentrel_guardrails import receipts as rc
from agentrel_guardrails.approvals import binding_digest

from tests.unit.test_gateway import call, env, make, receipts, reset, run  # noqa: F401 - env is a fixture

TOOLS = {
    "read_mail": {"labels": ["reads_private"]},
    "fetch": {"labels": ["untrusted_input"]},
    "inbox": {"labels": ["reads_private", "untrusted_input"]},
    "send": {"labels": ["external_comms"]},
    "write": {"labels": ["changes_state"]},
    "clock": {"labels": []},
}


def engine(risk=None, **tools) -> GuardrailEngine:
    listed = {k: {"authentication": "none", **v} for k, v in {**TOOLS, **tools}.items()}
    return GuardrailEngine(load_policy({"id": "p", "tools": listed, "session_risk": risk or {}}))


def ask(e, state, tool, args=None, **ctx):
    return e.check_tool(tool, args or {}, ExecutionContext(session="s", **ctx), state)


def after(e, *tools) -> SessionState:
    state = SessionState()
    for t in tools:
        assert ask(e, state, t).allowed
    return state


@pytest.mark.parametrize("before", [("read_mail", "fetch"), ("fetch", "read_mail"), ("inbox",)])
def test_private_data_and_outside_content_stop_what_goes_out(before):
    e = engine()
    state = after(e, "clock", *before)
    d = ask(e, state, "send")
    assert (d.outcome, d.rule) == ("BLOCK", "session_risk")
    assert before[0] in d.reason and before[-1] in d.reason  # which calls it was
    assert d.session_taint == ["reads_private", "untrusted_input"]
    assert d.attributes()["guardrail.session_taint"] == d.session_taint
    assert ask(e, state, "read_mail").allowed and ask(e, state, "write").allowed  # nothing else stops


@pytest.mark.parametrize("before", [(), ("clock",), ("read_mail",), ("fetch",), ("fetch", "send", "fetch")])
def test_two_of_the_three_are_fine(before):
    e = engine()
    assert ask(e, after(e, *before), "send").allowed


def test_the_order_counts_and_what_was_sent_before_stays_sent():
    e = engine()
    state = after(e, "send", "read_mail", "send", "fetch")
    assert not ask(e, state, "send").allowed
    assert ask(e, SessionState(), "send").allowed  # another session has seen nothing


def test_a_tool_that_sends_and_reads_counts_from_its_second_call():
    """Fetching a page sends its address out and brings outside text in. What it brings cannot have
    chosen the address of the call that fetched it."""
    e = engine(browse={"labels": ["untrusted_input", "external_comms"]})
    state = after(e, "read_mail", "browse")
    assert ask(e, state, "browse").rule == "session_risk"


def test_a_decision_names_the_first_tools_and_what_was_seen_before_it():
    e = engine()
    state = SessionState()
    assert ask(e, state, "inbox").session_taint == []  # what it brings in itself comes after
    for tool in ("read_mail", "fetch"):
        assert ask(e, state, tool).session_taint == ["reads_private", "untrusted_input"]
    assert ask(e, state, "send").reason.count("inbox") == 2


def test_a_refused_call_brings_nothing_in():
    e = engine(read_mail={"labels": ["reads_private"], "authentication": "required"})
    state = after(e, "fetch")
    assert not ask(e, state, "read_mail").allowed
    assert ask(e, state, "send").allowed


def test_the_policy_can_stop_changes_too():
    e = engine({"stops": ["external_comms", "changes_state"]})
    state = after(e, "inbox")
    assert ask(e, state, "write").rule == ask(e, state, "send").rule == "session_risk"
    assert ask(e, state, "clock").allowed


def test_without_the_session_nothing_that_would_be_stopped_goes_out():
    e = engine()
    assert ask(e, None, "send").rule == "session_state"
    assert ask(e, None, "read_mail").allowed


# -------------------------------------------------------------------- a person decides


def approved(request, **over):
    return {
        "id": "APR-1",
        "status": "APPROVED",
        "expires_at": "2999-01-01T00:00:00Z",
        "binding_digest": request["binding_digest"],
        **over,
    }


@pytest.mark.parametrize("own_rule", [False, True])
def test_a_person_can_let_it_through_and_has_seen_all_of_it(own_rule):
    # its own approval rule binds the address only, and asks only for big ones
    rule = {"approval": {"when": [{"arg": "size", "op": "gt", "value": 10}], "bind": ["to"]}}
    e = engine({"action": "REQUIRE_APPROVAL"}, send=TOOLS["send"] | (rule if own_rule else {}))
    args = {"to": "a@example.test", "body": "hello", "size": 1}
    assert ask(e, after(e, "read_mail"), "send", args).allowed  # not risky: nobody is asked
    state = after(e, "inbox")
    d = ask(e, state, "send", args)
    assert (d.outcome, d.rule) == ("REQUIRE_APPROVAL", "session_risk") and "inbox" in d.reason
    asked = d.approval_request
    assert asked["params"] == args
    named = {**args, "approval_id": "APR-1"}
    assert ask(e, state, "send", named, approval=approved(asked)).allowed
    for changed in ({"to": "b@example.test"}, {"body": "all of it"}, {"cc": "b@example.test"}):
        d = ask(e, state, "send", {**named, **changed}, approval=approved(asked))
        assert d.outcome == "BLOCK" and d.rule.startswith("approval:"), changed
    assert ask(e, state, "send", named, approval=approved(asked, status="REQUESTED")).outcome == (
        "REQUIRE_APPROVAL"
    )
    # an approval of a part, as the tool's own rule would ask for, is not enough
    part = {k: asked[k] for k in ("action", "actor", "tenant", "execution")} | {"params": {"to": args["to"]}}
    d = ask(e, state, "send", named, approval=approved({"binding_digest": binding_digest(**part)}))
    assert d.outcome == "BLOCK"
    # a condition of its own rule that cannot be told still blocks
    if own_rule:
        odd = ask(e, state, "send", {**args, "size": "?"})
        assert (odd.outcome, odd.rule) == ("BLOCK", "approval")


# -------------------------------------------------------------------- the policy


def test_a_rule_that_could_never_act_or_a_tool_nobody_described_is_refused():
    with pytest.raises(ValueError, match="other"):
        engine(other={})
    for gone in ("external_comms", "reads_private", "untrusted_input"):
        left = {k: {"labels": [x for x in v["labels"] if x != gone]} for k, v in TOOLS.items()}
        with pytest.raises(ValueError, match=gone):
            engine(**left)
    with pytest.raises(ValueError):
        engine({"stops": []})
    with pytest.raises(ValueError):
        engine(clock={"labels": ["harmless"]})


def test_a_policy_without_the_rule_is_as_it_was():
    plain = {"id": "p", "tools": {"a": {"authentication": "none"}}}
    p = load_policy(plain)
    assert "labels" not in p.model_dump(mode="json", exclude_defaults=True)["tools"]["a"]
    assert policy_digest(p) != policy_digest(load_policy({"id": "p", "tools": {"a": {"labels": []}}}))
    # labels alone describe and stop nothing
    e = GuardrailEngine(
        load_policy({"id": "p", "tools": {k: v | {"authentication": "none"} for k, v in TOOLS.items()}})
    )
    d = ask(e, after(e, "inbox"), "send")
    assert d.allowed and d.session_taint is None


# -------------------------------------------------------------------- the gateway

WHO = {"customer_id": "C-1001", "code": "4321"}
ORDER = {"order_id": "ORD-100"}
MAIL = {"to": "a@example.test", "subject": "s", "body": "b"}


async def rule(gw, sandbox, tool, args=None, **headers):
    ans = await call(gw, sandbox, tool, args, **headers)
    return json.loads(ans.body)["error"]["rule"] if ans.status == 403 else None


@run
async def test_the_gateway_stops_the_harmful_order_and_not_the_harmless_one(env):  # noqa: F811
    gw, backend = make(env)
    for sandbox in ("risk-1", "risk-2"):
        await reset(sandbox)
        assert await rule(gw, sandbox, "verify_customer", WHO) is None
    assert await rule(gw, "risk-1", "send_email", MAIL) is None
    assert await rule(gw, "risk-1", "lookup_order", ORDER) is None
    sent = len([r for r in backend.requests if r.url.path == "/tools/emails"])
    assert await rule(gw, "risk-2", "lookup_order", ORDER) is None
    assert await rule(gw, "risk-2", "send_email", MAIL) == "session_risk"
    assert len([r for r in backend.requests if r.url.path == "/tools/emails"]) == sent == 1
    got = [(r.payload["tool"], r.payload["session_taint"]) for r in receipts(gw)]
    both = ["reads_private", "untrusted_input"]
    assert got[2:] == [("send_email", []), ("lookup_order", []), ("lookup_order", []), ("send_email", both)]
    assert "lookup_order" in receipts(gw)[-1].payload["reason"]


@run
async def test_log_only_remembers_what_it_let_out(env):  # noqa: F811
    """Nobody is signed in, so the policy refuses the lookup; log_only sends it all the same."""
    gw, _ = make(env, mode="log_only")
    await reset("risk-log")
    assert (await call(gw, "risk-log", "lookup_order", ORDER)).status == 200
    assert receipts(gw)[-1].payload["decision"] == "BLOCK"
    await call(gw, "risk-log", "verify_customer", WHO)
    await call(gw, "risk-log", "send_email", MAIL)
    last = receipts(gw)[-1].payload
    assert last["reason"].startswith("session_risk") and last["upstream"]["status"] == 200


@run
async def test_a_policy_without_the_rule_leaves_the_receipt_as_it_was(env):  # noqa: F811
    from tests.unit.test_gateway_subject import policy

    path = policy(env)["policy"]
    text = yaml.safe_load(Path(path).read_text())
    del text["session_risk"]
    (env["dir"] / "policy.yaml").write_text(json.dumps(text))
    gw, _ = make(env, policy=path)
    await reset("risk-none")
    assert await rule(gw, "risk-none", "get_session") is None
    assert "session_taint" not in receipts(gw)[0].payload
    del text["tools"]["get_session"]["labels"]
    text["session_risk"] = {}
    (env["dir"] / "policy.yaml").write_text(json.dumps(text))
    with pytest.raises((ConfigError, ValueError), match="get_session"):
        make(env, policy=path)


def test_a_receipt_may_say_what_the_session_had_seen():
    assert rc.CallReceipt.model_fields["session_taint"].default is None
