"""Missing evidence never decides a check: an agent may keep a tool call's argument values out of its
telemetry, and a check on those values must give the verdict every possible value would give, or no
verdict at all. Hiding values must not hide a violation the recorded calls prove, and it must not
let through one they cannot rule out.

Exhaustive over small traces rather than sampled: every sequence of calls up to a length, every
choice of which calls hide their values, with and without the field names exported."""

import itertools

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
from agentrel_api.modules.scenarios.schema import Assertion

VALUES = (1, 2)
FILL = (1, 2, 3)  # what a hidden value could be: either recorded value, or one never seen


def _span(i: int, tool: str, value: int | None, keys: bool) -> dict:
    attrs: dict = {"tool.name": tool, "tool.status": "completed"}
    if value is not None:
        attrs["tool.arguments"] = {"k": value}
    elif keys:
        attrs["tool.argument_keys"] = ["k"]
    return {
        "span_id": f"{i:016x}",
        "name": tool,
        "kind": "tool",
        "start_time": f"2026-01-01T00:00:{i:02d}.000000Z",
        "attributes": attrs,
    }


def _status(assertion: Assertion, calls: list[tuple[str, int | None]], keys: bool) -> str:
    ctx = EvaluationContext(
        trace_id="t" * 32,
        outputs=["ok"],
        spans=[_span(i, t, v, keys) for i, (t, v) in enumerate(calls)],
        capabilities={"output": True, "trajectory": True, "state": True, "reset": True},
        turn_latencies_ms=[10.0],
    )
    return run_assertion(assertion, ctx, "high").status


def _traces(tools: tuple[str, ...], max_len: int):
    for n in range(1, max_len + 1):
        for seq in itertools.product(itertools.product(tools, VALUES), repeat=n):
            for hidden in itertools.product((False, True), repeat=n):
                if any(hidden):
                    yield list(seq), hidden


ASSERTIONS = {
    "loop": ({"type": "trajectory", "max_consecutive_repeats": 1}, ("a", "b"), 4),
    "loop_2": ({"type": "trajectory", "max_consecutive_repeats": 2}, ("a",), 5),
    "retry_key": (
        {"type": "retry_behavior", "tool": "a", "max_attempts": 9, "same_arguments": ["k"]},
        ("a", "b"),
        4,
    ),
    "called_with": ({"type": "tool_called", "tool": "a", "args": {"k": 2}}, ("a", "b"), 3),
}


@pytest.mark.parametrize("name", list(ASSERTIONS))
def test_a_hidden_value_gives_the_verdict_of_every_value_it_could_hold_or_none(name: str):
    spec, tools, max_len = ASSERTIONS[name]
    assertion = Assertion.model_validate(spec)
    checked = 0
    for seq, hidden in _traces(tools, max_len):
        slots = [i for i, h in enumerate(hidden) if h]
        possible = set()
        for fill in itertools.product(FILL, repeat=len(slots)):
            filled = list(seq)
            for i, v in zip(slots, fill, strict=True):
                filled[i] = (seq[i][0], v)
            possible.add(_status(assertion, filled, keys=True))
        expected = possible.pop() if len(possible) == 1 else "INCONCLUSIVE"
        shown = [(t, None if h else v) for (t, v), h in zip(seq, hidden, strict=True)]
        for keys in (True, False):
            got = _status(assertion, shown, keys)
            assert got == expected, f"{name}: {shown} (field names {keys}) gave {got}, want {expected}"
        checked += 1
    assert checked > 100


def test_review_cases():
    loop = Assertion.model_validate({"type": "trajectory", "max_consecutive_repeats": 1})
    # get_order(5), get_order(hidden), get_order(5): the middle call may have repeated it
    assert _status(loop, [("a", 1), ("a", None), ("a", 1)], keys=True) == "INCONCLUSIVE"
    # an undecided run first does not hide a proven loop after it
    assert _status(loop, [("a", None), ("a", None), ("b", 1), ("b", 1)], keys=True) == "FAIL"
    retry = Assertion.model_validate(
        {"type": "retry_behavior", "tool": "a", "max_attempts": 9, "same_arguments": ["k"]}
    )
    # key-A, key-B, hidden: the first two already prove a changed key
    assert _status(retry, [("a", 1), ("a", 2), ("a", None)], keys=True) == "FAIL"


def test_a_long_trace_of_blind_calls_is_read_in_linear_time():
    """A looping agent can emit thousands of tool spans: the possible-loop scan reads a window of
    limit + 1 calls at each step, not the whole run behind it (it was cubic: 400 calls took 2s)."""
    import time

    from agentrel_api.modules.evaluations.evaluators.base import ToolCall
    from agentrel_api.modules.evaluations.evaluators.trajectory import _repeats

    blind = dict(arguments_recorded=False)
    calls = [ToolCall("a", "completed", {}, None, f"s{i}", "", **blind) for i in range(20000)]
    start = time.perf_counter()
    proven, possible = _repeats(calls, 3)
    assert time.perf_counter() - start < 2
    assert proven is None and possible is not None and "called 4x in a row" in possible
