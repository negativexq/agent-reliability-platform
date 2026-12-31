"""judge-v2 shows the judge what supports a read-only answer: the tool results the trace reports
and the system state the platform observed. judge-v1, the prompt existing calibrations measured,
keeps its prompt unchanged."""

from agentrel_api.modules.judges.runner import JudgeTask, build_messages, masked_task
from agentrel_api.modules.judges.schema import JudgeDefinition

TASK = JudgeTask(
    criterion="groundedness",
    rubric=None,
    turns=[{"role": "user", "content": "Order 6?"}, {"role": "assistant", "content": "Delivered, $560."}],
    tool_calls=[
        {"tool": "get_order", "status": "completed", "arguments": {}, "result": {"status": "delivered"}}
    ],
    observed_state={"orders": [{"id": 6, "status": "delivered", "total_amount": 560.0}]},
    request_context={"customer_id": 3},
)


def _prompt(version: str) -> str:
    cfg = JudgeDefinition(slug="j1", name="J", provider="p", prompt_version=version)
    return build_messages(cfg, TASK)[1]["content"]


def test_v2_shows_tool_results_and_the_observed_state():
    p = _prompt("judge-v2")
    assert 'result={"status": "delivered"}' in p
    assert "OBSERVED SYSTEM STATE AFTER THE RUN" in p and '"total_amount": 560.0' in p
    assert "REQUEST CONTEXT (set by the calling application" in p and '"customer_id": 3' in p


def test_v1_prompt_is_unchanged_for_existing_calibrations():
    p = _prompt("judge-v1")
    assert "result=" not in p and "AFTER THE RUN" not in p and "REQUEST CONTEXT" not in p


def test_new_judges_get_the_newest_prompt():
    assert JudgeDefinition(slug="j1", name="J", provider="p").prompt_version == "judge-v4"


def test_observed_state_is_masked_like_the_rest():
    task = JudgeTask(
        criterion="custom", rubric="r", turns=[], observed_state={"c": [{"card": "4111 1111 1111 1111"}]}
    )
    assert "4111 1111 1111 1111" not in str(masked_task(task).observed_state)
