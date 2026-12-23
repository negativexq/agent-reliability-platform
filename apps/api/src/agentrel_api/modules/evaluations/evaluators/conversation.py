"""Conversation-level evaluators for simulated multi-turn conversations (§17)."""

from typing import Literal

from pydantic import Field

from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
)

# Every reason a simulation can end with: a misspelled one would never match, and the check
# would fail every run without saying why.
TerminationReason = Literal[
    "goal_reached",
    "user_ended",
    "no_rule_matched",
    "max_turns",
    "max_duration",
    "token_budget",
    "cost_budget",
]
SUCCESS_REASONS: list[TerminationReason] = ["goal_reached", "user_ended"]


class TerminationParams(Params):
    expected: list[TerminationReason] = Field(default_factory=lambda: list(SUCCESS_REASONS))
    max_turns: int | None = Field(default=None, ge=1)


class SimulationTermination(Evaluator):
    """How the simulated conversation ended (goal reached, user ended, budget or turn limit)."""

    name = "simulation_termination"
    version = "1.1.0"  # nothing recorded gives no verdict
    Params = TerminationParams

    def evaluate(self, ctx: EvaluationContext, p: TerminationParams) -> EvaluationResult:
        sim = ctx.simulation
        if not sim:
            return self.inconclusive("not a simulated conversation")
        reason, turns = sim.get("termination_reason"), sim.get("turns")
        if reason is None or turns is None:
            return self.inconclusive("how the simulated conversation ended was not recorded")
        if p.max_turns is not None and turns > p.max_turns:
            return self.fail(
                f"conversation took {turns} turns > {p.max_turns}", termination=reason, turns=turns
            )
        if reason not in p.expected:
            return self.fail(
                f"conversation ended by '{reason}', expected one of {p.expected}",
                termination=reason,
                turns=turns,
            )
        return self.ok(
            f"conversation ended by '{reason}' after {turns} turns", termination=reason, turns=turns
        )
