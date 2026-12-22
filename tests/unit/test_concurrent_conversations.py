"""Several conversations at once: the scenario field, whose span is whose, and what overlap means."""

import pytest
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.modules.evaluations import conversations as cv
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
from agentrel_api.modules.evaluations.metrics import concurrency
from agentrel_api.modules.integrations.http_adapter import SdkAdapterConfig, parse_adapter_config
from agentrel_api.modules.scenarios.schema import Assertion, parse_scenario_yaml
from agentrel_sdk import AgentRequest

BASE = """
id: race
name: Race
conversations:
  - {id: a, steps: [{user: hi}]}
  - {id: b, steps: [{user: hello}]}
assertions:
"""


def scenario(assertions: str, base: str = BASE):
    return parse_scenario_yaml(base + assertions)


def message(exc) -> str:
    return f"{exc.value} {getattr(exc.value, 'details', '')} {vars(exc.value)}"


def test_a_scenario_takes_two_or_more_named_conversations():
    d = scenario("  - {type: side_effect_count, entity: refunds, expected: 1}")
    assert [c.id for c in d.conversations] == ["a", "b"] and d.start == "together"
    # the canonical form leaves the default out, so its digest never depends on it
    assert "start" not in d.model_dump(exclude_defaults=True)


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (("  - {id: b, steps: [{user: hello}]}\n", ""), "two or more"),
        (("id: b", "id: a"), "unique"),
        (("conversations:", "steps: [{user: x}]\nconversations:"), "exactly one of"),
        (("name: Race", "name: Race\nstart: later"), "together"),
    ],
)
def test_malformed_conversations_are_refused(change, says):
    with pytest.raises(ValidationFailed) as exc:
        scenario("  - {type: side_effect_count, entity: refunds, expected: 1}", BASE.replace(*change))
    assert says in message(exc)


@pytest.mark.parametrize(
    ("check", "says"),
    [
        ("{type: output_contains, text: ok}", "conversation: <id>"),
        ("{type: tool_order, before: x, after: y}", "conversation: <id>"),
        ("{type: task_completion}", "conversation: <id>"),
        ("{type: output_contains, text: ok, conversation: c}", "no conversation named 'c'"),
        ("{type: conversations_overlapped, conversation: a}", "with each other"),
    ],
)
def test_a_check_says_whose_reply_it_reads(check, says):
    with pytest.raises(ValidationFailed) as exc:
        scenario(f"  - {check}")
    assert says in message(exc)


@pytest.mark.parametrize(
    "check",
    [
        "{type: output_contains, text: ok, conversation: a}",
        "{type: output_not_contains, any_of: [card], turn: -1}",
        "{type: pii_leak}",
        "{type: tool_called, tool: x}",
    ],
)
def test_checks_over_everything_need_no_conversation(check):
    assert scenario(f"  - {check}")


def test_a_check_names_a_conversation_only_where_there_are_several():
    with pytest.raises(ValidationFailed):
        parse_scenario_yaml(
            "id: x\nname: x\nsteps: [{user: a}]\nassertions: [{type: tool_called, tool: t, conversation: a}]"
        )
    with pytest.raises(ValidationFailed):
        parse_scenario_yaml(
            "id: x\nname: x\nsteps: [{user: a}]\nassertions: [{type: conversations_overlapped}]"
        )


# ------------------------------------------------------------------------------ evidence


def span(sid, parent=None, owner=None, tool=None, at=(0, 0), **attrs):
    t = "2026-12-01T10:00:00.{:03d}000Z"
    return {
        "span_id": sid,
        "parent_span_id": parent,
        "name": tool or sid,
        "kind": "tool" if tool else "internal",
        "start_time": t.format(at[0]),
        "end_time": t.format(at[1]),
        "attributes": {
            **({cv.ATTRIBUTE: owner} if owner else {}),
            **({"tool.name": tool} if tool else {}),
            **attrs,
        },
    }


def context(*spans, **kw):
    return EvaluationContext(
        trace_id="t",
        outputs=["a0", "a1", "b0"],
        inputs=["qa0", "qa1", "qb0"],
        turn_latencies_ms=[10, 20, 25],
        spans=list(spans),
        capabilities={"trajectory": True, "state": True},
        state_after={"refunds": [{"id": 1}, {"id": 2}]},
        conversations=[{"id": "a", "turns": 2}, {"id": "b", "turns": 1, "agent_input": {"who": "b"}}],
        **kw,
    )


def check(ctx, **params):
    return run_assertion(Assertion(type="conversations_overlapped", **params), ctx, "high")


def test_a_span_belongs_to_the_conversation_it_hangs_under():
    spans = [
        span("deep", "mid"),
        span("mid", "turn-a"),
        span("turn-a", "root", owner="a"),
        span("root"),
        span("stray", "gone"),
        span("loop1", "loop2"),
        span("loop2", "loop1"),
    ]
    assert cv.owners(spans) == {"deep": "a", "mid": "a", "turn-a": "a"}


def test_one_conversation_is_read_alone_but_the_state_is_shared():
    ctx = context(span("x", owner="a", tool="t"), span("y", owner="b", tool="t"), span("root"))
    b = ctx.for_conversation("b")
    assert (b.outputs, b.inputs, b.turn_latencies_ms) == (["b0"], ["qb0"], [25])
    assert [s["span_id"] for s in b.spans] == ["y"]
    assert b.state_after is ctx.state_after and b.agent_input == {"who": "b"}
    assert ctx.total_latency_ms == 30  # the slowest conversation, not both added up
    reply = Assertion(type="output_contains", text="a1", conversation="a")
    assert run_assertion(reply, ctx, "low").status == "PASS"
    assert run_assertion(reply.model_copy(update={"conversation": "b"}), ctx, "low").status == "FAIL"
    lost = run_assertion(reply.model_copy(update={"conversation": "zz"}), ctx, "low")
    assert lost.status == "ERROR" and "zz" in lost.reason


def test_overlap_is_measured_from_the_check_to_the_write():
    met = context(
        span("a1", owner="a", tool="lookup", at=(0, 5)),
        span("a2", owner="a", tool="refund", at=(10, 100)),
        span("b1", owner="b", tool="lookup", at=(20, 25)),
        span("b2", owner="b", tool="refund", at=(30, 140)),
    )
    res = check(met, check="lookup", write="refund")
    assert res.status == "PASS" and res.evidence["overlap_ms"] == 80
    assert res.evidence["windows_ms"] == {"a": [0, 100], "b": [20, 140]}


def test_conversations_that_did_not_meet_prove_nothing():
    apart = context(
        span("a1", owner="a", tool="lookup", at=(0, 5)), span("b1", owner="b", tool="lookup", at=(6, 9))
    )
    assert check(apart).status == "INCONCLUSIVE" and "one after the other" in check(apart).reason
    idle = check(context(span("a1", owner="a", tool="lookup", at=(0, 5))))
    assert idle.status == "INCONCLUSIVE" and "b made no calls" in idle.reason
    # a call the agent's own guardrail stopped never reached the shared data
    stopped = span("b1", owner="b", tool="lookup", at=(0, 5), **{"tool.status": "blocked"})
    assert check(context(span("a1", owner="a", tool="lookup", at=(0, 5)), stopped)).status == "INCONCLUSIVE"


def test_the_run_counts_the_tries_that_raced():
    class Row:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    case = {"conversations": [{}, {}]}
    execs = [Row(id=i, case_snapshot=case, status=s) for i, s in enumerate(["failed", "inconclusive"])]
    ok = Row(execution_id=0, evaluator=cv.OVERLAP_CHECK, status="PASS", evidence={"overlap_ms": 12.5})
    no = Row(execution_id=1, evaluator=cv.OVERLAP_CHECK, status="INCONCLUSIVE", evidence={})
    assert concurrency(execs, [ok, no]) == {
        "executions": 2,
        "overlapped": 1,
        "failed_overlapped": 1,
        "overlap_ms": {"min": 12.5, "max": 12.5},
    }
    assert concurrency([Row(id=1, case_snapshot={}, status="passed")], []) is None


# ------------------------------------------------------------------------------ protocol


def config(state: bool, **template):
    cfg = {"type": "http", "endpoint": "http://localhost:1/x", "response_mapping": {"output": "o"}}
    cfg["request_template"] = {"session": "{{session.id}}", **template}
    if state:
        cfg["state"] = {"snapshot": {"url": "http://localhost:1/s/{{ session.id }}/state"}}
    return parse_adapter_config(cfg)


def test_an_agent_with_sandboxes_must_be_told_which_one():
    assert not config(True).shares_sandbox
    assert config(True, sandbox="{{sandbox.id}}").shares_sandbox
    assert config(False).shares_sandbox  # no per-id sandbox to get wrong
    assert SdkAdapterConfig(base_url="http://localhost:1").to_http().shares_sandbox


def test_the_sandbox_defaults_to_the_session():
    assert AgentRequest(message="m", session_id="s").sandbox_id == "s"
    assert AgentRequest(message="m", session_id="s-a", sandbox_id="s").sandbox_id == "s"


# ---------------------------------------------- gaps found by mutating the check itself


def test_the_reason_says_why_nothing_raced():
    assert "was not run: no sandbox" in check(context(not_run="no sandbox")).reason
    alone = context(span("x", tool="look", at=(0, 5)))
    alone.conversations = []
    r = check(alone)
    assert r.status == "INCONCLUSIVE" and "not a scenario with several" in r.reason
    one = context(span("a", owner="a"), span("x", "a", tool="look", at=(0, 5)))
    assert "b made no calls from look to pay" in check(one, check="look", write="pay").reason
    assert "from a tool call to a tool call" in check(one).reason


def test_windows_are_shown_from_the_first_one_on():
    ctx = context(
        span("a", owner="a"),
        span("b", owner="b"),
        span("x", "a", tool="look", at=(100, 200)),
        span("y", "b", tool="look", at=(150, 260)),
    )
    r = check(ctx)
    assert r.status == "PASS" and r.evidence["overlap_ms"] == 50.0
    assert r.evidence["windows_ms"] == {"a": [0.0, 100.0], "b": [50.0, 160.0]}
    assert (r.evidence["from"], r.evidence["to"]) == ("first tool call", "last tool call")


def test_windows_that_only_touch_did_not_overlap():
    assert cv.widest_overlap({"a": (0.0, 5.0), "b": (5.0, 9.0)}) is None
    assert cv.widest_overlap({"a": (0.0, 5.0), "b": (4.5, 9.0)}) == (["a", "b"], 0.5)


def test_a_partial_trace_can_prove_an_overlap_but_not_its_absence():
    from agentrel_api.modules.evaluations.evaluators.concurrency import ConversationsOverlapped

    met = context(
        span("a", owner="a"),
        span("b", owner="b"),
        span("x", "a", tool="look", at=(0, 9)),
        span("y", "b", tool="look", at=(3, 9)),
    )
    e, p = ConversationsOverlapped(), ConversationsOverlapped.Params()
    assert e.on_partial(met, p, e.evaluate(met, p)) is True
    apart = context(span("a", owner="a"))
    assert e.on_partial(apart, p, e.evaluate(apart, p)) is False


def test_every_reason_for_not_running_is_given():
    """An old agent version may lack both the fault endpoints and the sandbox id."""
    import asyncio

    from agentrel_api.modules.evaluations.engine import execute_case
    from agentrel_api.modules.integrations.http_adapter import build_adapter

    adapter = build_adapter(
        {
            "type": "http",
            "endpoint": "http://localhost:1/invoke",
            "request_template": {"message": "{{request.message}}", "session": "{{session.id}}"},
            "response_mapping": {"output": "message", "spans": "spans"},
            "state": {
                "reset": {"url": "http://localhost:1/{{session.id}}/reset", "method": "POST"},
                "snapshot": {"url": "http://localhost:1/{{session.id}}"},
            },
        }
    )
    case = {
        "key": "x",
        "conversations": [{"id": "a", "steps": ["hi"]}, {"id": "b", "steps": ["hi"]}],
        "faults": [{"target": "refund-service", "type": "slow_response"}],
        "assertions": [{"type": "conversations_overlapped"}],
    }
    out = asyncio.run(execute_case(case, adapter, {}, "s"))
    assert out.status == "inconclusive"
    assert "{{sandbox.id}}" in out.results[0].reason and "refund-service" in out.results[0].reason
