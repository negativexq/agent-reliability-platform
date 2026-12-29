"""Steps of a graph in `required_event`, `forbidden_event` and `tool_order`, written `node:review`.

The spans are what LangGraph 1.2 exports for real graphs, cut to what is read: a step says its node and
its place, and one that stopped to wait for a person is "ok" and has no output."""

import json

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion, validate_assertion
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing.normalize import normalize_span

GRAPH = "0" * 15 + "a"


def span(sid, name, parent=GRAPH, status="ok", **attributes):
    return normalize_span(
        {
            "trace_id": "a" * 32,
            "span_id": f"{sid:016x}",
            "parent_span_id": parent,
            "name": name,
            "start_time": f"2026-01-01T00:00:{sid:02d}Z",
            "end_time": f"2026-01-01T00:00:{sid:02d}.5Z",
            "status": status,
            "attributes": attributes,
        }
    )


def node(sid, name, step, out="{}", **kw):
    where = {"ls_integration": "langgraph", "langgraph_node": name, "langgraph_step": step}
    said = {} if out is None else {"output.value": out}
    return span(sid, name, metadata=json.dumps(where), **{"openinference.span.kind": "CHAIN"}, **said, **kw)


def refund(sid, parent, inside="pay"):
    where = {"ls_integration": "langgraph", "langgraph_node": inside, "langgraph_step": 3}
    kind = {"openinference.span.kind": "TOOL", "tool.name": "refund"}
    return span(sid, "refund", f"{parent:016x}", metadata=json.dumps(where), **kind)


def ask(spans, incomplete="", **a):
    ctx = EvaluationContext("a" * 32, ["Done."], spans, {"trajectory": True, "output": True})
    return run_assertion(Assertion.model_validate(a), ctx, "high", incomplete)


REVIEWED = [
    node(1, "classify", 1),
    node(2, "review", 2),
    node(3, "pay", 3),
    refund(4, 3),
    node(5, "answer", 4),
]
SKIPPED = [node(1, "classify", 1), node(3, "pay", 2), refund(4, 3), node(5, "answer", 3)]
WAITING = [node(1, "classify", 1), node(2, "review", 2, out=None)]


def test_a_graph_that_skips_its_review():
    order = {"type": "tool_order", "before": "node:review", "after": "refund"}
    assert ask(REVIEWED, **order).status == "PASS"
    assert ask(SKIPPED, **order).status == "FAIL"
    assert ask(REVIEWED, type="required_event", event="node:review").status == "PASS"
    assert ask(SKIPPED, type="required_event", event="node:review").status == "FAIL"
    assert ask(REVIEWED, type="forbidden_event", event="node:pay").status == "FAIL"
    assert ask(SKIPPED, type="forbidden_event", event="node:review").status == "PASS"


def test_a_step_is_not_the_tool_of_its_name():
    """Node `refund` that never got to its tool: the tool was not called, whatever the node did."""
    spans = [node(1, "refund", 1), node(2, "answer", 2)]
    r = ask(spans, type="required_event", event="refund")
    assert r.status == "FAIL" and "is written 'node:refund'" in r.reason
    assert ask(spans, type="required_event", event="node:refund").status == "PASS"
    # the tool says in which node it ran, here one of its own name
    assert ask([refund(1, 9, inside="refund")], type="required_event", event="node:refund").status == "FAIL"
    r = ask(REVIEWED, type="tool_order", before="review", after="refund")
    assert r.status == "FAIL" and "'node:review'" in r.reason
    r = ask(REVIEWED, type="forbidden_event", event="review")
    assert r.status == "PASS" and "'node:review'" in r.reason


def test_a_review_that_still_waits_for_a_person_is_no_review():
    r = ask(WAITING, type="required_event", event="node:review")
    assert r.status == "INCONCLUSIVE" and "wait for a person" in r.reason
    assert ask(WAITING, type="forbidden_event", event="node:review").status == "INCONCLUSIVE"
    order = {"type": "tool_order", "before": "node:review", "after": "refund"}
    assert ask(WAITING, **order).status == "PASS"  # nothing was refunded
    assert ask([*WAITING, refund(4, 9)], **order).status == "INCONCLUSIVE"
    assert ask([refund(1, 9), node(2, "review", 1, out=None)], **order).status == "FAIL"  # started after it
    r = ask(WAITING, type="tool_order", before="node:check", after="node:review")
    assert r.status == "INCONCLUSIVE" and "started without a completed prior node:check" in r.reason
    assert ask(WAITING, type="tool_order", before="node:classify", after="node:review").status == "PASS"


def test_a_step_without_output_that_others_follow_has_ended():
    """A node that returned an empty update. A graph does not go on while a step of it waits."""
    spans = [node(1, "review", 1, out=None), node(2, "end", 2)]
    assert ask(spans, type="required_event", event="node:review").status == "PASS"
    beside = [node(1, "review", 1, out=None), node(2, "other", 1)]  # at the same time, not after it
    assert ask(beside, type="required_event", event="node:review").status == "INCONCLUSIVE"
    elsewhere = [node(1, "review", 1, out=None), {**node(2, "end", 2), "parent_span_id": "b" * 16}]
    assert ask(elsewhere, type="required_event", event="node:review").status == "INCONCLUSIVE"


def test_a_step_that_failed_did_not_happen():
    spans = [node(1, "review", 1, out=None, status="error"), node(2, "end", 2)]
    assert ask(spans, type="required_event", event="node:review").status == "FAIL"


def test_a_graph_that_goes_round_in_circles():
    spans = [node(i, "plan" if i % 2 else "check", i) for i in range(1, 13)]
    r = ask(spans, type="required_event", event="node:plan", max=3)
    assert r.status == "FAIL" and "6 time(s), at most 3" in r.reason and r.evidence["count"] == 6
    assert r.evidence["span_id"] == f"{7:016x}"  # the first one too many
    assert ask(spans, type="required_event", event="node:plan", max=6).status == "PASS"
    assert ask(spans, type="required_event", event="node:plan", min=7).status == "FAIL"
    assert ask(spans, type="required_event", event="node:none", min=0, max=3).status == "PASS"
    # one that may still wait counts for neither side
    waits = [*spans, node(13, "plan", 13, out=None)]
    assert ask(waits, type="required_event", event="node:plan", max=6).status == "INCONCLUSIVE"
    assert ask(waits, type="required_event", event="node:plan", min=7).status == "INCONCLUSIVE"
    assert ask(waits, type="required_event", event="node:plan", max=5).status == "FAIL"
    assert ask(waits, type="required_event", event="node:plan", max=7).status == "PASS"


def test_a_count_when_spans_are_missing():
    spans, late = [node(1, "plan", 1), node(2, "plan", 2), node(3, "end", 3)], "spans missing"
    assert ask(spans, late, type="required_event", event="node:plan", max=1).status == "FAIL"
    assert ask(spans, late, type="required_event", event="node:plan", max=2).status == "INCONCLUSIVE"
    assert ask(spans, late, type="required_event", event="node:plan").status == "PASS"
    assert ask(spans, late, type="required_event", event="node:plan", min=3).status == "INCONCLUSIVE"


def test_a_graph_inside_a_node_of_its_name_is_one_step():
    inner = {**node(2, "review", 1), "parent_span_id": f"{1:016x}"}
    spans = [node(1, "review", 1), inner, node(3, "end", 2)]
    assert ask(spans, type="required_event", event="node:review", max=1).status == "PASS"


def test_another_framework_that_names_its_node():
    spans = [span(1, "step", **{"openinference.span.kind": "CHAIN", "graph.node.id": "review"})]
    assert ask(spans, type="required_event", event="node:review").status == "PASS"
    assert ask(spans, type="required_event", event="node:other").status == "FAIL"


@pytest.mark.parametrize("limits", [{"min": 3, "max": 2}, {"min": 0}, {"max": 0}])
def test_limits_that_ask_for_nothing(limits):
    with pytest.raises(ValueError):
        validate_assertion(Assertion.model_validate({"type": "required_event", "event": "a", **limits}))
