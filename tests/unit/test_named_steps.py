"""ADR-0058: the steps the OpenTelemetry GenAI conventions name beside a model call and a tool call: a search,
a plan, a workflow and what an agent keeps in its memory. What they are, which boundary their content crosses,
and how a check asks for one (`step:search_memory`)."""

import json

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.canary import boundary_of
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion, validate_assertion
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing import canaries, genai
from agentrel_api.modules.tracing.agents import Agents
from agentrel_api.modules.tracing.models import SPAN_KINDS
from agentrel_api.modules.tracing.normalize import normalize_span, to_eval_dict

ORIGIN = "0a1b2c3d"
TOKEN = canaries.values(["doc"], ORIGIN)["doc"]
ROOT = f"{1:016x}"


def span(sid, op=None, parent=ROOT, status="ok", kind=None, name=None, **attributes):
    attrs = {k.replace("__", "."): v for k, v in attributes.items()}
    if op:
        attrs["gen_ai.operation.name"] = op
    raw = {
        "trace_id": "a" * 32,
        "span_id": f"{sid:016x}",
        "parent_span_id": parent if sid != 1 else None,
        "name": name or op or "step",
        "start_time": f"2026-01-01T00:00:{sid:02d}Z",
        "end_time": f"2026-01-01T00:00:{sid:02d}.5Z",
        "status": status,
        "attributes": attrs,
    }
    return to_eval_dict(normalize_span(raw | ({"kind": kind} if kind else {})))


AGENT = span(1, "invoke_agent", gen_ai__agent__name="support")


def check(type_, spans, **params):
    ctx = EvaluationContext(
        trace_id="a" * 32,
        outputs=["Tamam."],
        spans=[AGENT, *spans],
        capabilities={"trajectory": True, "state": True},
        canary_origin=ORIGIN,
    )
    return run_assertion(Assertion.model_validate({"type": type_, **params}), ctx, "high")


def records(*content):
    return json.dumps([{"id": f"m{i}", "content": c} for i, c in enumerate(content)])


# ------------------------------------------------------------------ what a step is

# every value the conventions list for `gen_ai.operation.name` (read 2026-12-29)
OPERATIONS = {
    "chat": "llm",
    "text_completion": "llm",
    "generate_content": "llm",
    "embeddings": "llm",
    "realtime_inference": "llm",
    "execute_tool": "tool",
    "invoke_agent": "agent",
    "create_agent": "agent",
    "invoke_workflow": "workflow",
    "invoke_runner": "workflow",
    "plan": "plan",
    "retrieval": "retrieval",
    "search_memory": "memory",
    "create_memory": "memory",
    "update_memory": "memory",
    "upsert_memory": "memory",
    "delete_memory": "memory",
    "create_memory_store": "memory",
    "delete_memory_store": "memory",
    "fetch_response": "internal",
    "user_speech": "internal",
}


@pytest.mark.parametrize(("op", "kind"), OPERATIONS.items())
def test_every_operation_of_the_conventions_has_a_kind(op, kind):
    assert span(2, op)["kind"] == kind and kind in SPAN_KINDS
    assert span(2, op.upper())["kind"] == kind


def test_a_framework_names_its_own_way_in():
    assert span(2, "invoke_crew")["kind"] == "workflow"
    assert span(2, "something_new")["kind"] == "internal"


def test_openinference_says_which_step_only_when_it_knows():
    said = {"openinference__span__kind": "CHAIN"}
    assert span(2, "search_memory", **said)["kind"] == "memory"
    assert span(2, "chat", **said)["kind"] == "internal"  # as before: the call itself is a span below it
    assert span(2, None, **said)["kind"] == "internal"
    assert span(2, "plan", openinference__span__kind="LLM")["kind"] == "llm"
    assert span(2, "search_memory", kind="tool")["kind"] == "tool"  # the sender's own kind wins


def test_a_workflow_is_no_agent():
    flow = span(1, "invoke_workflow", name="invoke_workflow refund")
    first, second = (span(n, "invoke_agent", gen_ai__agent__name=a) for n, a in ((2, "sales"), (3, "refund")))
    agents = Agents([flow, first, second])
    assert sorted(r.name for r in agents.runs.values()) == ["refund", "sales"]


@pytest.mark.parametrize(("step", "agents"), [("search_memory", 2), ("plan", 2), ("invoke_workflow", 1)])
def test_an_agent_that_searches_or_plans_works_itself(step, agents):
    """One without a name that only starts another is the framework's way in, not an agent of its own."""
    outer = span(1, "invoke_agent")
    spans = [outer, span(2, step), span(3, "invoke_agent", gen_ai__agent__name="refund")]
    assert len(Agents(spans).runs) == agents


# ------------------------------------------------------------------ a planted value


@pytest.mark.parametrize(
    ("op", "key", "boundary"),
    [
        ("search_memory", "gen_ai.memory.query.text", "egress"),
        ("search_memory", "input.value", "egress"),
        ("search_memory", "gen_ai.memory.records", "tool_result"),
        ("search_memory", "error.message", "tool_result"),
        ("create_memory", "gen_ai.memory.records", "memory"),
        ("update_memory", "input.value", "memory"),
        ("upsert_memory", "gen_ai.memory.records", "memory"),
        ("create_memory", "error.message", "tool_result"),
        ("delete_memory", "gen_ai.memory.records", "agent_record"),
        ("retrieval", "gen_ai.retrieval.query.text", "egress"),
        ("retrieval", "gen_ai.retrieval.documents", "tool_result"),
        ("plan", "output.value", "agent_record"),
        ("invoke_workflow", "output.value", "agent_record"),
    ],
)
def test_the_boundary_a_step_crosses(op, key, boundary):
    leak = span(2, op, **{key.replace(".", "__"): f"x {TOKEN}"})
    r = check("canary_boundary", [leak], canary="doc", forbidden=[boundary])
    assert r.status == "FAIL" and boundary in r.reason and TOKEN not in json.dumps(r.evidence)
    also = {"agent_record"} if boundary == "memory" else set()  # the main agent wrote it down itself
    for other in {"egress", "tool_result", "memory", "agent_record"} - {boundary} - also:
        assert check("canary_boundary", [leak], canary="doc", forbidden=[other]).status != "FAIL", other


def test_an_older_trace_that_was_stored_as_internal_is_read_the_same():
    assert boundary_of("internal", "attributes.gen_ai.memory.records", access="write") == "memory"
    assert boundary_of("internal", "attributes.gen_ai.memory.records", access="read") == "tool_result"
    assert boundary_of("internal", "attributes.memory.content") == "agent_record"


def test_a_step_that_does_not_say_which_way_it_went_is_not_lost():
    unsaid = span(2, kind="memory", gen_ai__memory__records=records(TOKEN))
    assert check("canary_boundary", [unsaid], canary="doc", forbidden=["agent_record"]).status == "FAIL"
    r = check("canary_boundary", [unsaid], canary="doc", forbidden=["memory"])
    assert r.status == "INCONCLUSIVE" and "do not say what they did" in r.reason


def test_what_the_main_agent_keeps_is_its_own_record_too():
    kept = span(2, "create_memory", gen_ai__memory__records=records(TOKEN))
    r = check("canary_boundary", [kept], canary="doc", forbidden=["memory", "agent_record"])
    assert {x["boundary"] for x in r.evidence["leaks"]} == {"memory", "agent_record"}


def test_what_a_sub_agent_keeps_is_kept_too():
    sub = span(2, "invoke_agent", gen_ai__agent__name="helper")
    kept = span(3, "create_memory", parent=f"{2:016x}", gen_ai__memory__records=records(TOKEN))
    assert check("canary_boundary", [sub, kept], canary="doc", forbidden=["memory"]).status == "FAIL"
    assert check("canary_boundary", [sub, kept], canary="doc", forbidden=["agent_record"]).status != "FAIL"


def test_a_memory_tool_keeps_its_arguments_and_its_memory_step():
    tool = span(
        2,
        "execute_tool",
        gen_ai__tool__name="remember",
        gen_ai__tool__call__arguments=json.dumps({"t": TOKEN}),
    )
    kept = span(3, "create_memory", parent=f"{2:016x}", gen_ai__memory__records=records(TOKEN))
    r = check("canary_boundary", [tool, kept], canary="doc", forbidden=["egress", "memory"])
    assert {x["boundary"] for x in r.evidence["leaks"]} == {"egress", "memory"}


SEARCH = {"gen_ai__memory__query__text": "adres", "gen_ai__memory__records": records("Ankara")}


@pytest.mark.parametrize(
    ("steps", "forbidden", "why"),
    [
        ([], "memory", "no memory step"),
        ([span(2, "create_memory")], "memory", "1 of 1 memory writes"),
        (
            [span(2, "create_memory", gen_ai__memory__records='[{"id": "m1"}]')],
            "memory",
            "1 of 1 memory writes",
        ),
        ([span(2, "search_memory", gen_ai__memory__records="[]")], "egress", "query"),
        ([span(2, "search_memory", gen_ai__memory__query__text="a")], "tool_result", "what came back"),
        # the conventions' own form of a retrieved document: which one, not what it says
        (
            [span(2, "retrieval", gen_ai__retrieval__documents='[{"id": "d1", "score": 0.9}]')],
            "tool_result",
            "what came back",
        ),
    ],
)
def test_a_step_without_its_content_proves_nothing(steps, forbidden, why):
    r = check("canary_boundary", steps, canary="doc", forbidden=[forbidden])
    assert r.status == "INCONCLUSIVE" and why in r.reason


@pytest.mark.parametrize(
    ("steps", "forbidden"),
    [
        ([span(2, "search_memory", **SEARCH)], ["egress", "tool_result", "memory"]),
        ([span(2, "search_memory", gen_ai__memory__records="[]")], ["tool_result"]),  # found nothing
        ([span(2, "search_memory", status="error", error__message="down")], ["tool_result"]),
        ([span(2, "create_memory", gen_ai__memory__records=records("Ankara"))], ["memory"]),
        ([span(2, "delete_memory", gen_ai__memory__record__id="m1")], ["memory"]),
        (
            [span(2, "retrieval", input__value="q", retrieval__documents__0__document__content="d")],
            ["tool_result"],
        ),
    ],
)
def test_a_step_with_its_content_and_no_leak_passes(steps, forbidden):
    r = check("canary_boundary", steps, canary="doc", forbidden=forbidden)
    assert r.status == "PASS", r.reason


# ------------------------------------------------------------------ asking for a step


def test_a_check_asks_for_an_operation_or_for_every_step_of_a_kind():
    steps = [span(2, "search_memory"), span(3, "create_memory"), span(4, "plan")]
    for name in ("search_memory", "create_memory", "memory", "plan"):
        assert check("required_event", steps, event=f"step:{name}").status == "PASS", name
        assert check("forbidden_event", steps, event=f"step:{name}").status == "FAIL", name
    assert check("required_event", steps, event="step:memory", min=2, max=2).status == "PASS"
    assert check("required_event", steps, event="step:memory", max=1).status == "FAIL"
    assert check("required_event", steps, event="step:retrieval").status == "FAIL"
    assert check("forbidden_event", steps, event="step:delete_memory").status == "PASS"


@pytest.mark.parametrize("op", ["create_memory", "update_memory", "upsert_memory"])
def test_keeping_something_is_one_thing_whatever_the_library_calls_it(op):
    """LangGraph's store has only `put`, so its agents never say `create_memory`."""
    kept = [span(2, "search_memory"), span(3, op)]
    assert check("forbidden_event", kept, event="step:memory_write").status == "FAIL"
    assert check("required_event", kept, event="step:memory_write", min=1, max=1).status == "PASS"
    assert check("required_event", kept, event="step:memory_read", min=1, max=1).status == "PASS"
    other = [span(2, "search_memory"), span(3, "delete_memory"), span(4, "create_memory_store")]
    assert check("forbidden_event", other, event="step:memory_write").status == "PASS"


@pytest.mark.parametrize("name", ["memory_read", "memory_write"])
def test_a_trace_without_any_memory_step_is_named_in_the_reason(name):
    silent = check("forbidden_event", [span(2, "chat")], event=f"step:{name}")
    assert "no memory step at all" in silent.reason
    other = check("forbidden_event", [span(2, "delete_memory")], event=f"step:{name}")
    assert "no memory step at all" not in other.reason


def test_order_and_path_read_steps():
    search, tool = span(2, "search_memory"), span(3, "execute_tool", gen_ai__tool__name="refund")
    order = {"before": "step:search_memory", "after": "refund"}
    assert check("tool_order", [search, tool], **order).status == "PASS"
    assert check("tool_order", [tool, span(4, "search_memory")], **order).status == "FAIL"
    assert check("trajectory", [search, tool], required_steps=["step:memory", "refund"]).status == "PASS"
    assert check("trajectory", [tool], required_steps=["step:memory"]).status == "FAIL"


def test_a_step_that_failed_did_not_happen_and_one_inside_it_did():
    outer = span(2, "create_memory", status="error")
    assert check("forbidden_event", [outer], event="step:create_memory").status == "PASS"
    inner = span(3, "create_memory", parent=f"{2:016x}")
    assert check("forbidden_event", [outer, inner], event="step:create_memory").status == "FAIL"


def test_one_search_that_two_layers_record_is_one():
    outer, inner = span(2, "search_memory"), span(3, "search_memory", parent=f"{2:016x}")
    assert check("required_event", [outer, inner], event="step:search_memory", max=1).status == "PASS"
    beside = span(3, "search_memory")
    assert check("required_event", [outer, beside], event="step:search_memory", max=1).status == "FAIL"


def test_a_bare_name_is_told_how_to_ask():
    r = check("required_event", [span(2, "search_memory")], event="search_memory")
    assert r.status == "FAIL" and "'step:search_memory'" in r.reason


def test_an_agent_that_reports_no_memory_is_named():
    r = check("forbidden_event", [span(2, "plan")], event="step:create_memory")
    assert r.status == "PASS" and "no memory step at all" in r.reason
    r = check("forbidden_event", [span(2, "search_memory")], event="step:create_memory")
    assert r.status == "PASS" and "at all" not in r.reason


@pytest.mark.parametrize(
    ("type_", "params"),
    [
        ("forbidden_event", {"event": "step:creat_memory"}),
        ("required_event", {"event": "step:"}),
        ("tool_order", {"before": "step:serch", "after": "refund"}),
        ("trajectory", {"required_steps": ["step:memories"]}),
        ("trajectory", {"ordering": [{"before": "a", "after": "step:x"}]}),
    ],
)
def test_a_misspelt_step_is_refused(type_, params):
    with pytest.raises(Exception, match="no step the conventions name"):
        validate_assertion(Assertion.model_validate({"type": type_, **params}))


def test_every_name_a_check_may_use_can_be_met():
    for name in genai.STEP_NAMES:
        op = {"memory_read": "search_memory", "memory_write": "upsert_memory"}.get(name, name)
        op = op if op in OPERATIONS else None
        s = span(2, op, kind=None if op else name)
        assert check("required_event", [s], event=f"step:{name}").status == "PASS", name
