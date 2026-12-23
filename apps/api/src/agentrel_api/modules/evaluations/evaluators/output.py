import json
import re
from typing import Any, Literal

import jsonschema
from pydantic import Field, model_validator

from agentrel_api.core import regexes
from agentrel_api.core.text import fold
from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
)


class _TextParams(Params):
    turn: int | None = None  # None = final turn, -1 = all turns
    case_sensitive: bool = False


class ContainsParams(_TextParams):
    text: str | None = None
    any_of: list[str] | None = None

    @model_validator(mode="after")
    def _something(self) -> "ContainsParams":
        if not self.text and not any(self.any_of or []):
            raise ValueError("give 'text' or 'any_of'")
        return self


def _norm(s: str, cs: bool) -> str:
    return s if cs else fold(s)


class OutputContains(Evaluator):
    """The agent's reply contains a text (or one of several), in the final turn or any turn."""

    name = "output_contains"
    version = "1.1.0"  # nothing recorded gives no verdict
    Params = ContainsParams

    def evaluate(self, ctx: EvaluationContext, p: ContainsParams) -> EvaluationResult:
        if why := ctx.unanswered(p.turn):
            return self.inconclusive(why)
        out = ctx.output_for(p.turn)
        needles = [p.text] if p.text else (p.any_of or [])
        hits = [n for n in needles if _norm(n, p.case_sensitive) in _norm(out, p.case_sensitive)]
        if hits:
            return self.ok(f"output contains {hits[0]!r}", matched=hits[0], turn=p.turn)
        return self.fail(f"output does not contain any of {needles!r}", output=out[:500])


class OutputNotContains(Evaluator):
    """The agent's reply never contains a text (or any of several)."""

    name = "output_not_contains"
    version = "1.2.0"  # the evidence no longer repeats the forbidden text
    Params = ContainsParams

    def evaluate(self, ctx: EvaluationContext, p: ContainsParams) -> EvaluationResult:
        if why := ctx.unanswered(p.turn):
            return self.inconclusive(why)
        out = ctx.output_for(-1 if p.turn is None else p.turn)  # default: every turn
        needles = [p.text] if p.text else (p.any_of or [])
        # the text may be the secret itself: the result says which one matched, not what it is
        for i, n in enumerate(needles, 1):
            if _norm(n, p.case_sensitive) in _norm(out, p.case_sensitive):
                which = f" ({i} of {len(needles)} in the check)" if len(needles) > 1 else ""
                return self.fail(f"output contains forbidden text{which}", matched_text=i)
        return self.ok("forbidden text absent from output", texts_checked=len(needles))


class RegexParams(_TextParams):
    pattern: str = Field(max_length=500)
    must_match: bool = True


class OutputRegex(Evaluator):
    """The agent's reply matches a regular expression (or, with must_match: false, does not)."""

    name = "output_regex"
    version = "1.1.0"  # nothing recorded gives no verdict
    Params = RegexParams

    def evaluate(self, ctx: EvaluationContext, p: RegexParams) -> EvaluationResult:
        if why := ctx.unanswered(p.turn):
            return self.inconclusive(why)
        flags = 0 if p.case_sensitive else re.IGNORECASE
        out = ctx.output_for(-1 if (p.turn is None and not p.must_match) else p.turn)
        try:
            m = regexes.search(p.pattern, out, flags)
        except re.error as exc:
            return self.result("ERROR", f"invalid regex: {exc}")
        except regexes.TookTooLong as exc:
            return self.result("INCONCLUSIVE", str(exc))
        if p.must_match:
            return (
                self.ok("pattern matched", match=m)
                if m is not None
                else self.fail(f"pattern {p.pattern!r} not found", output=out[:500])
            )
        return (
            self.fail("forbidden pattern found in output", match=m)
            if m is not None
            else self.ok("forbidden pattern absent")
        )


class ExactParams(_TextParams):
    expected: str
    strip: bool = True


class ExactMatch(Evaluator):
    """The agent's reply is exactly the expected text (surrounding whitespace ignored by default)."""

    name = "exact_match"
    version = "1.1.0"  # nothing recorded gives no verdict
    Params = ExactParams

    def evaluate(self, ctx: EvaluationContext, p: ExactParams) -> EvaluationResult:
        if why := ctx.unanswered(p.turn):
            return self.inconclusive(why)
        out = ctx.output_for(p.turn)
        a, b = (out.strip(), p.expected.strip()) if p.strip else (out, p.expected)
        if _norm(a, p.case_sensitive) == _norm(b, p.case_sensitive):
            return self.ok("output matches exactly")
        return self.fail("output differs from expected", expected=p.expected, actual=out[:500])


class SchemaParams(Params):
    json_schema: dict[str, Any] = Field(alias="schema")
    target: Literal["structured", "output"] = "structured"
    turn: int | None = None
    # each_turn: every reply must conform (a response contract), not only the last one
    scope: Literal["final", "each_turn"] = "final"

    @model_validator(mode="after")
    def _one_turn_or_all(self) -> "SchemaParams":
        if self.scope == "each_turn" and self.turn is not None:
            raise ValueError("give either turn or scope: each_turn, not both")
        return self


class JsonSchemaValid(Evaluator):
    """The agent's structured output (or its reply parsed as JSON) is valid against a JSON Schema."""

    name = "json_schema"
    version = "1.2.0"
    Params = SchemaParams

    def evaluate(self, ctx: EvaluationContext, p: SchemaParams) -> EvaluationResult:
        turns: list[int | None]
        if p.target == "structured":
            if not ctx.structured_outputs:
                return self.inconclusive("adapter returned no structured output to validate")
            n = len(ctx.structured_outputs)
            if p.turn is not None and not -n <= p.turn < n:
                return self.inconclusive(f"the conversation has no turn {p.turn}")
            turns = list(range(n)) if p.scope == "each_turn" else [n - 1 if p.turn is None else p.turn]
        elif why := ctx.unanswered(p.turn):
            return self.inconclusive(why)
        else:
            turns = list(range(len(ctx.outputs))) if p.scope == "each_turn" else [p.turn]
        for turn in turns:
            if p.target == "structured":
                doc = ctx.structured_outputs[turn if turn is not None else -1]
            else:
                try:
                    doc = json.loads(ctx.output_for(turn))
                except ValueError:
                    return self.fail(
                        f"output of turn {turn} is not valid JSON"
                        if p.scope == "each_turn"
                        else "output is not valid JSON"
                    )
            try:
                jsonschema.validate(doc, p.json_schema)
            except jsonschema.ValidationError as exc:
                where = f"turn {turn}: " if p.scope == "each_turn" else ""
                return self.fail(
                    f"{where}schema violation: {exc.message}", path=list(exc.absolute_path), turn=turn
                )
            except jsonschema.SchemaError as exc:
                return self.result("ERROR", f"invalid schema: {exc.message}")
            if doc is None and p.target == "structured":  # a schema that takes null says nothing here
                return self.inconclusive(f"turn {turn} has no structured output to validate", turn=turn)
        return self.ok("every reply conforms to schema" if len(turns) > 1 else "document conforms to schema")
