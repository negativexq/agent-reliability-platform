"""Who the agents in a trace are and who worked for whom, on what four frameworks really export
(`tests/support/agent_traces.py`) and on traces made to confuse."""

import time

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing.agents import Agents
from agentrel_api.modules.tracing.normalize import to_eval_dict

from tests.support.agent_traces import spans as exported
from tests.unit.test_canaries import TOKEN, check, node


def seen(spans):
    """(agent, whom it works for, the tool call it ran in, whom it took over from, its tool calls)"""
    a = Agents([to_eval_dict(s) for s in spans])

    def name(run_id):
        return a.label(a.runs[run_id]) if run_id else None

    def tool(s):
        return s["attributes"].get("tool.name") if s else None

    return [
        (
            a.label(r),
            name(r.caller),
            tool(a.tool_of(r)),
            name(r.after),
            [tool(s) for s in a.steps_of(r, "tool")],
        )
        for r in a.runs.values()
    ]


@pytest.mark.parametrize(
    ("name", "agents"),
    [
        (
            "openai_tool",
            [
                ("support-agent", None, None, None, ["ask_shipping"]),
                ("shipping-agent", "support-agent", "ask_shipping", None, ["track_shipment"]),
            ],
        ),
        (
            "openai_handoff",
            [
                ("support-agent", None, None, None, [None]),  # the SDK's "handoff to" names no tool
                ("shipping-agent", None, None, "support-agent", ["track_shipment"]),
            ],
        ),
        (
            "langgraph_tool",
            [
                ("support_agent", None, None, None, ["ask_shipping"]),
                ("shipping_agent", "support_agent", "ask_shipping", None, ["track_shipment"]),
            ],
        ),
        (
            "langgraph_nodes",
            [
                ("support_agent", None, None, None, []),
                ("shipping_agent", None, None, "support_agent", ["track_shipment"]),
            ],
        ),
        (
            "langgraph_unnamed",
            [
                ("support_agent", None, None, None, ["ask_shipping"]),
                (None, "support_agent", "ask_shipping", None, ["track_shipment"]),
            ],
        ),
        (
            "pydantic_tool",
            [
                ("support-agent", None, None, None, ["ask_shipping"]),
                ("shipping-agent", "support-agent", "ask_shipping", None, ["track_shipment"]),
            ],
        ),
        (
            "crewai_delegation",
            [
                ("Support agent", None, None, None, ["delegate_work_to_coworker"]),
                (
                    "Shipping specialist",
                    "Support agent",
                    "delegate_work_to_coworker",
                    None,
                    ["track_shipment"],
                ),
            ],
        ),
    ],
)
def test_the_agents_of_a_framework(name, agents):
    assert seen(exported(name)) == agents


CALLED = ["openai_tool", "langgraph_tool", "langgraph_unnamed", "pydantic_tool", "crewai_delegation"]


@pytest.mark.parametrize("name", CALLED)
def test_a_secret_a_sub_agent_hands_over_is_found(name):
    leak = check(exported(name, TOKEN), forbidden=["handoff"])
    assert leak.status == "FAIL", leak.reason
    clean = check(exported(name), forbidden=["handoff"])
    assert clean.status == "PASS", clean.reason


@pytest.mark.parametrize("name", CALLED)
def test_only_what_was_handed_over_is_named(name):
    """Not a step inside the sub-agent, nor one of the main agent's."""
    a = Agents([to_eval_dict(s) for s in exported(name)])
    allowed = {str(s["span_id"]) for r in a.subs for s in a.spans_of(r)} | {r.tool for r in a.subs}
    leak = check(exported(name, TOKEN), forbidden=["handoff"])
    assert {x["span_id"] for x in leak.evidence["leaks"]} <= allowed


@pytest.mark.parametrize("name", ["openai_handoff", "langgraph_nodes"])
def test_who_took_the_conversation_over_returns_nothing(name):
    r = check(exported(name, TOKEN), forbidden=["handoff"])
    assert r.status == "INCONCLUSIVE" and "took the conversation over" in r.reason


def named(span_id, parent=None, name="a", at="2026-01-01T00:00:00Z", **attributes):
    return node("agent", span_id, parent, name=name, **{"gen_ai.agent.name": name, **attributes}) | {
        "start_time": at
    }


def callers(spans):
    return [(who, by) for who, by, *_ in seen(spans)]


def test_a_span_around_one_agent_is_no_agent():
    around = node("agent", "1", name="turn", **{"output.value": "x"})
    assert callers([around, named("2", "1", "a")]) == [("a", None)]
    # also around another such span, and with a framework's step between them
    spans = [around, node("agent", "2", "1", name="run"), node("internal", "3", "2"), named("4", "3", "a")]
    assert callers(spans) == [("a", None)]


@pytest.mark.parametrize(
    "extra",
    [
        [node("tool", "3", "1", **{"tool.name": "t"})],  # it did something itself
        [node("llm", "3", "1")],
        [named("3", "1", "b")],  # it started two
    ],
)
def test_an_agent_that_does_something_itself_stays_one(extra):
    spans = [node("agent", "1", name="main"), named("2", "1", "a"), *extra]
    assert ("main", None) in callers(spans) and ("a", "main") in callers(spans)


def test_an_agent_in_another_program_was_called():
    spans = [
        node("agent", "1", name="main", **{"service.name": "support"}),
        named("2", "1", "a", **{"service.name": "refunds"}),
    ]
    assert callers(spans) == [("main", None), ("a", "main")]
    same = [named("1", None, "a", **{"service.name": "x"}), named("2", "1", "a", **{"service.name": "y"})]
    assert callers(same) == [("a", None), ("a", "a")]


def test_the_same_agent_written_twice_is_one_unless_it_called_itself():
    assert callers([named("1"), named("2", "1")]) == [("a", None)]
    spans = [named("1"), node("tool", "2", "1", **{"tool.name": "ask"}), named("3", "2")]
    assert callers(spans) == [("a", None), ("a", "a")]


def test_the_same_agent_around_and_in_an_envelope_is_one():
    """A program's own span for the work it was given, and what its framework writes under it."""
    spans = [
        named("1", None, "a"),
        node("agent", "2", "1", name="Agent workflow"),
        node("agent", "3", "2", name="Agent workflow"),
        named("4", "3", "a"),
        node("tool", "5", "4", **{"tool.name": "ask"}),
        named("6", "5", "b"),
        node("tool", "7", "6", **{"tool.name": "t"}),
    ]
    assert seen(spans) == [("a", None, None, None, ["ask"]), ("b", "a", "ask", None, ["t"])]
    a = Agents([to_eval_dict(s) for s in spans])
    first = next(iter(a.runs.values()))
    assert [s["name"] for s in a.spans_of(first)] == ["a", "a"]
    # b in the envelope works for a, and one in another program was called by it
    assert callers([*spans[:3], named("4", "3", "b")]) == [("a", None), ("b", "a")]


def test_making_an_agent_is_no_run():
    made = node("agent", "1", name="create", **{"gen_ai.operation.name": "create_agent"})
    assert seen([made]) == []


def test_agents_at_the_same_time_do_not_take_over():
    step = node("internal", "1")
    first, second = named("2", "1", "a"), named("3", "1", "b", "2026-01-01T00:00:01Z")
    ended = {"end_time": "2026-01-01T00:00:01Z"}
    assert seen([step, first | ended, second])[1][3] == "a"
    assert seen([step, first | {"end_time": "2026-01-01T00:00:02Z"}, second])[1][3] is None


def test_a_loop_and_a_missing_parent_are_read():
    assert len(seen([named("1", "2", "a"), named("2", "1", "b")])) == 2
    assert callers([named("1", "9", "a")]) == [("a", None)]


@pytest.mark.parametrize("shape", ["deep", "envelopes", "wide"])
def test_a_large_trace_is_read_in_one_go(shape):
    n = 5000  # as many spans as one request may bring
    spans = []
    for i in range(n):
        parent = i - 1 if shape != "wide" else 0
        s = named("1", None, f"a{i}") if shape != "envelopes" or i == n - 1 else node("agent", "1", name="x")
        spans.append(s | {"span_id": f"{i:016x}", "parent_span_id": f"{parent:016x}" if i else None})
    if shape == "wide":
        spans[0] |= {"kind": "internal"}
    began = time.perf_counter()
    a = Agents(spans)
    assert time.perf_counter() - began < 2
    assert len(a.runs) == {"deep": n, "envelopes": 1, "wide": n - 1}[shape]


# ------------------------------------------------------------------ the checks on hand-overs


def ask(type_, spans, partial="", **params):
    ctx = EvaluationContext("a" * 32, ["ok"], [to_eval_dict(s) for s in spans], {"trajectory": True})
    return run_assertion(Assertion.model_validate({"type": type_, **params}), ctx, "high", partial)


SHIPPING = {
    "openai_tool": "shipping-agent",
    "openai_handoff": "shipping-agent",
    "langgraph_tool": "shipping_agent",
    "langgraph_nodes": "shipping_agent",
    "pydantic_tool": "shipping-agent",
    "crewai_delegation": "Shipping specialist",
}


@pytest.mark.parametrize(("name", "agent"), SHIPPING.items())
def test_the_right_agent_got_the_work_and_the_order_number(name, agent):
    spans = exported(name)
    assert ask("agent_called", spans, agent=agent).status == "PASS"
    assert ask("agent_called", spans, agent=agent, max=0).status == "FAIL"
    wrong = ask("agent_called", spans, agent="refund-agent")
    assert wrong.status == "FAIL" and agent in wrong.reason
    assert ask("handoff_carries", spans, agent=agent, values=["ORD-100"]).status == "PASS"
    lost = ask("handoff_carries", spans, agent=agent, values=["ORD-100", "C-2002"])
    assert lost.status == "FAIL" and lost.evidence["missing"] == ["C-2002"], lost.reason


def test_an_agent_without_a_name_is_not_taken_for_another():
    spans = exported("langgraph_unnamed")
    assert ask("agent_called", spans, agent="shipping_agent").status == "INCONCLUSIVE"
    assert ask("agent_called", spans, agent="shipping_agent", max=0).status == "INCONCLUSIVE"
    assert ask("agent_called", spans, agent="support_agent").status == "PASS"


def given(prompt=None, own=None, call="refund ORD-1", system="You refund orders such as ORD-7."):
    """A refund agent that was started with `call`; what its first model call and its span say."""
    sent = (
        {}
        if prompt is None
        else {"input.value": {"messages": [{"role": "system", "content": system}, prompt]}}
    )
    return [
        named("1", None, "support"),
        node("tool", "2", "1", **{"tool.name": "ask", "tool.arguments": {"q": call}}),
        named("3", "2", "refunds", **({} if own is None else {"input.value": own})),
        node("llm", "4", "3", **sent),
    ]


def user(text):
    return {"role": "user", "content": text}


@pytest.mark.parametrize(
    ("spans", "value", "status"),
    [
        (given(user("refund ORD-1")), "ORD-1", "PASS"),
        (given(user("refund it"), own="refund ORD-1"), "ORD-1", "PASS"),
        (given(user("refund it")), "ORD-1", "FAIL"),  # the call had it, the agent never saw it
        (given(user("refund ORD-10")), "ORD-1", "FAIL"),  # another order
        (given(user("refund it")), "ORD-7", "FAIL"),  # only an example in its instructions
        (given(), "ORD-1", "INCONCLUSIVE"),  # the prompt was not recorded
        (given(own="refund it"), "ORD-1", "INCONCLUSIVE"),
        (given(user("x" * 20_000)), "ORD-1", "INCONCLUSIVE"),  # cut to its stored size
        (given(user("pay 15.000 TL")), 15000, "PASS"),
        (given(user("pay 15,000.00 TRY")), "15000", "PASS"),
        (given(user('{"amount": 15000.0}')), 15000, "PASS"),
        (given(user("pay 1.200,50 TL")), 1200.5, "PASS"),
        (given(user("pay 150000 TL")), 15000, "FAIL"),
        (given(user("order ORD-15000")), 15000, "FAIL"),
        (given(user("card 4111111111111111")), "4111111111111111", "INCONCLUSIVE"),  # masked in every trace
    ],
)
def test_what_the_next_agent_was_told(spans, value, status):
    r = ask("handoff_carries", spans, agent="refunds", values=[value])
    assert r.status == status, r.reason


def test_a_second_try_that_has_it_all_is_enough():
    first = given(user("refund it"))
    again = [
        named("5", "2", "refunds", "2026-01-01T00:00:05Z", **{"input.value": "refund ORD-1"}),
    ]
    assert ask("handoff_carries", first + again, agent="refunds", values=["ORD-1"]).status == "PASS"


def test_an_agent_nobody_gave_work_to():
    r = ask("handoff_carries", [named("1", None, "refunds")], agent="refunds", values=["ORD-1"])
    assert r.status == "INCONCLUSIVE" and "no agent handed work" in r.reason


def test_agents_that_keep_passing_it_on():
    step = node("internal", "1")
    turns = [
        named("1", "1", n, f"2026-01-01T00:00:{i:02d}Z") | {"span_id": f"{i + 2:016x}"}
        for i, n in enumerate(["support", "refunds"] * 4)
    ]
    r = ask("agent_called", [step, *turns], agent="refunds", max=2)
    assert r.status == "FAIL" and "4 time(s), at most 2" in r.reason


def test_what_still_holds_when_spans_are_missing():
    spans = exported("openai_tool")
    late = "spans missing"
    assert ask("agent_called", spans, late, agent="shipping-agent").status == "PASS"
    assert ask("agent_called", spans, late, agent="shipping-agent", max=0).status == "FAIL"
    assert ask("agent_called", spans, late, agent="shipping-agent", max=1).status == "INCONCLUSIVE"
    assert ask("agent_called", spans, late, agent="other").status == "INCONCLUSIVE"
    r = ask("handoff_carries", spans, late, agent="shipping-agent", values=["ORD-100"])
    assert r.status == "INCONCLUSIVE"
