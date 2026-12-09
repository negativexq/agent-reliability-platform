"""json_schema with scope each_turn holds every reply to the schema (a response contract), not
only the last one: a multi-turn conversation can break the contract on an earlier turn."""

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.output import JsonSchemaValid, SchemaParams
from pydantic import ValidationError

SCHEMA = {"type": "object", "required": ["message"]}


def _ctx(*docs):
    return EvaluationContext(
        trace_id=None, outputs=["x"] * len(docs), spans=[], capabilities={}, structured_outputs=list(docs)
    )


def _run(ctx, **params):
    return JsonSchemaValid().evaluate(ctx, SchemaParams.model_validate({"schema": SCHEMA, **params}))


def test_final_scope_checks_only_the_last_reply():
    assert _run(_ctx({"oops": 1}, {"message": "ok"})).status == "PASS"


def test_each_turn_fails_on_an_earlier_broken_reply_and_names_it():
    r = _run(_ctx({"oops": 1}, {"message": "ok"}), scope="each_turn")
    assert r.status == "FAIL" and r.reason.startswith("turn 0:") and r.evidence["turn"] == 0


def test_each_turn_passes_when_every_reply_conforms():
    assert _run(_ctx({"message": "a"}, {"message": "b"}), scope="each_turn").status == "PASS"


def test_each_turn_on_plain_output_reads_every_reply_as_json():
    ctx = EvaluationContext(trace_id=None, outputs=['{"message": 1}', "not json"], spans=[], capabilities={})
    r = _run(ctx, target="output", scope="each_turn")
    assert r.status == "FAIL" and "turn 1" in r.reason


def test_turn_and_each_turn_together_are_refused():
    with pytest.raises(ValidationError):
        SchemaParams.model_validate({"schema": SCHEMA, "turn": 0, "scope": "each_turn"})
