"""Semantic evaluators (§14.2): LLM judges with structured output.

Unlike deterministic evaluators they perform I/O, so the engine runs them through
`run_semantic` with an `LlmServices` snapshot. Without a configured judge they are
INCONCLUSIVE — never PASS. Provider failures are ERROR; invalid judge output is INCONCLUSIVE.
"""

import time
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import Field

from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
)
from agentrel_api.modules.judges.criteria import CRITERIA
from agentrel_api.modules.judges.runner import (
    JudgeSnapshot,
    JudgeTask,
    JudgeVerdict,
    run_judge,
    state_changes,
)
from agentrel_api.modules.llm.providers import ProviderSpec, Usage
from agentrel_api.modules.tracing.lookups import looked_up


class SemanticParams(Params):
    judge: str | None = Field(default=None, description="judge slug; defaults to the workspace default judge")
    rubric: str | None = Field(default=None, max_length=4000, description="overrides the built-in rubric")
    threshold: float | None = Field(default=None, description="overrides the judge's pass threshold")
    reference: str | None = Field(default=None, max_length=8000)
    scope: Literal["conversation", "each_turn"] = "conversation"


class CustomJudgeParams(SemanticParams):
    rubric: str = Field(min_length=1, max_length=4000)  # type: ignore[assignment]


class SemanticEvaluator(Evaluator):
    semantic: ClassVar[bool] = True
    criterion: ClassVar[str]
    # 1.1.0: a pass needs the whole conversation read, and a quote that exists
    # 1.2.0: a no for want of support needs all of the evidence shown
    version = "1.2.0"
    Params: ClassVar[type[SemanticParams]] = SemanticParams  # type: ignore[assignment]

    def evaluate(self, ctx: EvaluationContext, params: Any) -> EvaluationResult:
        # Only reached when called synchronously (no judge services available).
        return self.inconclusive("semantic evaluators require an LLM judge; none available")


def _make(criterion: str) -> type[SemanticEvaluator]:
    meta = CRITERIA[criterion]
    return type(
        "".join(w.title() for w in criterion.split("_")),
        (SemanticEvaluator,),
        {
            "name": criterion,
            "criterion": criterion,
            "__doc__": f"LLM judge: {meta['title']}. {meta['rubric']}",
        },
    )


class LlmJudge(SemanticEvaluator):
    """LLM judge with a custom rubric (structured score, rationale and quoted evidence)."""

    name = "llm_judge"
    criterion = "custom"
    Params = CustomJudgeParams


SEMANTIC_EVALUATORS: list[type[SemanticEvaluator]] = [LlmJudge] + [
    _make(c) for c in CRITERIA if c != "custom"
]
SEMANTIC_NAMES = {c.name for c in SEMANTIC_EVALUATORS}


@dataclass
class LlmServices:
    """Snapshot of judges and providers for one execution (no DB access in the engine)."""

    judges: dict[str, JudgeSnapshot] = field(default_factory=dict)
    default_judge: str | None = None
    providers: dict[str, ProviderSpec] = field(default_factory=dict)
    max_judge_calls: int = 40
    judge_calls: int = 0
    usage: Usage = field(default_factory=Usage)
    cost_usd: float | None = None

    def track(self, v: JudgeVerdict) -> None:
        self.usage.add(v.usage)
        if v.cost_usd is not None:
            self.cost_usd = (self.cost_usd or 0) + v.cost_usd


def _turns(ctx: EvaluationContext) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    for i, out in enumerate(ctx.outputs):
        if i < len(ctx.inputs):
            turns.append({"role": "user", "content": ctx.inputs[i]})
        turns.append({"role": "assistant", "content": out})
    return turns


def _combine(verdicts: list[JudgeVerdict]) -> str:
    statuses = {v.status for v in verdicts}
    for s in ("FAIL", "ERROR", "INCONCLUSIVE"):
        if s in statuses:
            return s
    return "PASS"


async def run_semantic(
    cls: type[SemanticEvaluator], raw_params: dict[str, Any], ctx: EvaluationContext, llm: LlmServices | None
) -> EvaluationResult:
    started = time.perf_counter()
    p = cls.Params.model_validate(raw_params)

    def result(status: str, reason: str, version: str = cls.version, **kw: Any) -> EvaluationResult:
        r = EvaluationResult(cls.name, version, status, reason, **kw)  # type: ignore[arg-type]
        r.duration_ms = (time.perf_counter() - started) * 1000
        return r

    if llm is None or not llm.judges:
        return result("INCONCLUSIVE", "no LLM judge configured; semantic result cannot be determined")
    slug = p.judge or llm.default_judge
    if slug is None:
        return result("INCONCLUSIVE", "no default judge set and the assertion names none")
    snap = llm.judges.get(slug)
    if snap is None:
        return result("ERROR", f"judge '{slug}' does not exist in this workspace")
    if not ctx.outputs:
        return result("INCONCLUSIVE", "no reply was recorded, so there is nothing to judge")
    cfg = snap.config
    threshold = p.threshold if p.threshold is not None else cfg.pass_threshold
    version = f"{cls.version}+{snap.label}"[:64]
    base = JudgeTask(
        criterion=cls.criterion,
        rubric=p.rubric,
        turns=_turns(ctx),
        tool_calls=[
            {
                "tool": c.name,
                "status": c.status,
                "arguments": c.arguments,
                "result": c.result,
                "arguments_recorded": c.arguments_recorded,
                "argument_keys": c.argument_keys,
                "result_fields": c.result_fields,
            }
            for c in ctx.tool_calls
        ],
        looked_up=looked_up(ctx.spans),
        state_changes=state_changes(ctx.state_before, ctx.state_after),
        observed_state=ctx.state_after,
        request_context=ctx.agent_input or None,
        reference=p.reference,
    )
    targets: list[int | None] = list(range(len(ctx.outputs))) if p.scope == "each_turn" else [None]
    verdicts: list[tuple[JudgeTask, JudgeVerdict]] = []
    for focus in targets:
        if llm.judge_calls >= llm.max_judge_calls:
            verdicts.append(
                (base, JudgeVerdict("INCONCLUSIVE", "judge call budget for this execution exhausted"))
            )
            break
        task = JudgeTask(**{**base.__dict__, "focus_turn": focus})
        llm.judge_calls += 1
        v = await run_judge(snap, task, threshold)
        llm.track(v)
        verdicts.append((task, v))
    status = _combine([v for _, v in verdicts])
    if len(verdicts) == 1:
        task, v = verdicts[0]
        evidence = v.evidence(snap, threshold, task)
        reason, score = v.reason, v.score
    else:
        evidence = {
            "judge": snap.judge_slug,
            "judge_version": snap.version,
            "judge_version_id": snap.version_id,
            "scope": "each_turn",
            "threshold": threshold,
            "turns": [v.evidence(snap, threshold, t) for t, v in verdicts],
        }
        bad = [t.focus_turn for t, v in verdicts if v.status != "PASS"]
        scores = [v.score for _, v in verdicts if v.score is not None]
        score = min(scores) if scores else None
        reason = (
            f"{cls.criterion}: all {len(verdicts)} turns ≥ {threshold:g}"
            if status == "PASS"
            else f"{cls.criterion}: turns {bad} did not pass ({status})"
        )
        if named := [t.focus_turn for t, v in verdicts if any(x["verified"] for x in v.unsupported or [])]:
            reason += f"; the judge names statements without support in turns {named}"
    s = cfg.score_scale
    normalized = None if score is None else round((score - s.min) / (s.max - s.min), 4)
    return result(status, reason, version, score=normalized, evidence=evidence)
