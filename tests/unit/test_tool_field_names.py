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
