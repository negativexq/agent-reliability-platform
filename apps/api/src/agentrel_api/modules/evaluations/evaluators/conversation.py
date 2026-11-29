"""Conversation-level evaluators for simulated multi-turn conversations (§17)."""

from pydantic import Field

from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
)

SUCCESS_REASONS = ["goal_reached", "user_ended"]


class TerminationParams(Params):
    expected: list[str] = Field(default_factory=lambda: list(SUCCESS_REASONS))
    max_turns: int | None = Field(default=None, ge=1)


class SimulationTermination(Evaluator):
    """How the simulated conversation ended (goal reached, user ended, budget or turn limit)."""

    name = "simulation_termination"
    Params = TerminationParams

    def evaluate(self, ctx: EvaluationContext, p: TerminationParams) -> EvaluationResult:
        sim = ctx.simulation
        if not sim:
            return self.inconclusive("not a simulated conversation")
        reason, turns = sim.get("termination_reason"), int(sim.get("turns", 0))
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
