"""An agent may keep a tool call's argument and result values out of its telemetry and name the
fields instead (`tool.argument_keys`, `tool.result_fields`; ACSP does). The platform must not read
the missing arguments as a call that took none."""

from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext, tool_shape
from agentrel_api.modules.evaluations.evaluators.state import match_filter
from agentrel_api.modules.judges.runner import JudgeTask, build_messages
from agentrel_api.modules.judges.schema import JudgeDefinition

ACSP_SPAN = {
    "tool.name": "get_order",
    "tool.status": "completed",
    "tool.argument_keys": ["order_id", "customer_id"],
    "tool.result_fields": ["status", "total_amount"],
}


def test_field_names_without_values_are_not_empty_arguments():
    shape = tool_shape(ACSP_SPAN)
    assert shape == {
        "arguments_recorded": False,
        "argument_keys": ["customer_id", "order_id"],
        "result_fields": ["status", "total_amount"],
    }
    assert tool_shape({"tool.arguments": {}})["arguments_recorded"] is True
    assert tool_shape({"gen_ai.tool.call.arguments": "{}"})["arguments_recorded"] is True
    # anything but a list of strings is ignored, never shown
    assert tool_shape({"tool.argument_keys": "order_id"})["argument_keys"] is None


def test_tool_calls_carry_the_shape_and_filters_stay_undecided():
    ctx = EvaluationContext(
        trace_id="t",
        outputs=[],
        spans=[{"span_id": "s1", "kind": "tool", "attributes": ACSP_SPAN}],
        capabilities={},
    )
    (call,) = ctx.tool_calls
    assert call.arguments == {} and call.arguments_recorded is False
    assert call.argument_keys == ["customer_id", "order_id"]
    # a check on an argument the span did not export cannot pass or fail on it
    assert match_filter(call.arguments, {"order_id": 2}) is None


def _prompt(version: str, call: dict) -> str:
    task = JudgeTask(
        criterion="groundedness",
        rubric=None,
        turns=[{"role": "user", "content": "Order 6?"}, {"role": "assistant", "content": "Delivered."}],
        tool_calls=[call],
    )
    cfg = JudgeDefinition(slug="j1", name="J", provider="p", prompt_version=version)
    return build_messages(cfg, task)[1]["content"]


def test_judge_v2_is_told_the_values_were_not_exported():
    call = {
        "tool": "get_order",
        "status": "completed",
        "arguments": {},
        "result": None,
        **tool_shape(ACSP_SPAN),
    }
    p = _prompt("judge-v2", call)
    assert "args=(values not exported; fields: customer_id, order_id)" in p
    assert "result=(values not exported; fields: status, total_amount)" in p
    bare = {"tool": "get_order", "status": "completed", "arguments": {}, "result": None, **tool_shape({})}
    assert "args=(not exported)" in _prompt("judge-v2", bare)
    # judge-v1 keeps the prompt its calibrations measured
    assert "get_order status=completed args={}" in _prompt("judge-v1", call)


# ---------------------------------------------------------------- checks on argument equality
def _blind(sid: str, name: str, keys=("customer_id", "order_id"), t="2026-01-01T00:00:00.00000{}Z"):
    attrs = {"tool.name": name, "tool.status": "completed"}
    if keys is not None:
        attrs["tool.argument_keys"] = list(keys)
    return {
        "span_id": sid,
        "name": name,
        "kind": "tool",
        "start_time": t.format(sid[-1]),
        "attributes": attrs,
    }


def _run(assertion: dict, spans: list[dict]):
    from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
    from agentrel_api.modules.scenarios.schema import Assertion

    c = EvaluationContext(
        trace_id="t" * 32,
        outputs=["ok"],
        spans=spans,
        capabilities={"output": True, "trajectory": True, "state": True, "reset": True},
        turn_latencies_ms=[10.0],
    )
    return run_assertion(Assertion.model_validate(assertion), c, "high")


def test_tool_called_with_args_is_undecided_when_values_were_not_exported():
    spans = [_blind("a" * 15 + "1", "get_order")]
    r = _run({"type": "tool_called", "tool": "get_order", "args": {"order_id": 2}}, spans)
    assert r.status == "INCONCLUSIVE" and "does not export argument values" in r.reason
    # the field names already rule it out: the call took no `amount`
    r = _run({"type": "tool_called", "tool": "get_order", "args": {"amount": 5}}, spans)
    assert r.status == "FAIL"


def test_repeated_calls_without_values_are_not_a_proven_loop():
    spans = [_blind("a" * 15 + str(i), "get_order") for i in range(1, 4)]
    r = _run({"type": "trajectory", "max_consecutive_repeats": 2}, spans)
    assert r.status == "INCONCLUSIVE" and "cannot tell a loop" in r.reason
    # different field names are different calls: no loop, nothing undecided
    mixed = [_blind("a" * 15 + "1", "get_order", ("order_id",)), _blind("a" * 15 + "2", "get_order")]
    assert _run({"type": "trajectory", "max_consecutive_repeats": 1}, mixed).status == "PASS"


def test_a_retry_without_values_cannot_pass_as_keeping_its_key():
    spans = [_blind("a" * 15 + str(i), "request_refund", ("idempotency_key", "order_id")) for i in (1, 2)]
    a = {
        "type": "retry_behavior",
        "tool": "request_refund",
        "max_attempts": 3,
        "same_arguments": ["idempotency_key"],
    }
    r = _run(a, spans)
    assert r.status == "INCONCLUSIVE" and "idempotency_key" in r.reason
    # too many attempts is still a failure: counting needs no values
    assert _run({**a, "max_attempts": 1}, spans).status == "FAIL"
