# ADR-0011: Bounded multi-turn simulation

**Status:** accepted · **Date:** 2026-11-28

## Decision

A scenario has either fixed `steps` or a `simulation` block, never both.

- **Rule-based users** are deterministic: an opening line, ordered rules
  (`when_any` substrings with Turkish-aware case folding, or `when_regex`) with `reply`,
  `end`, `once`, and an optional fallback. No rule matched and no fallback → the user stops
  (`no_rule_matched`). These are the default for CI because they are reproducible.
- **LLM users** play a persona through a model provider. They see only the persona (goal,
  style, language, `available_information`, constraints), never fixtures, secrets or platform
  configuration. Output is JSON `{message, done}`. Token and cost budgets are enforced by the
  simulator; a cost budget on a provider without pricing is refused instead of being
  silently unenforced.
- **The engine bounds every conversation:** `max_turns` (≤ `AGENTREL_MAX_SIMULATION_TURNS`),
  optional `max_duration_seconds` (≤ the scenario timeout), and `stop_when`
  (`agent_says_any`, `tool_completed` with status `completed`).
- **Termination is evidence.** The reason (`goal_reached`, `user_ended`, `no_rule_matched`,
  `max_turns`, `max_duration`, `token_budget`, `cost_budget`) is stored and can be asserted with
  `simulation_termination`. Running out of budget is not a goal.
- `allowed_tools` becomes a visible trajectory assertion on the case; it is not a hidden filter.
- Every simulated user turn is a `simulator.user[i]` span in the trace, and the actual inputs are
  stored in `output.inputs`, so a reviewer sees the conversation that really happened.

## Consequences

Simulation results from LLM users are not reproducible run to run; repeats and intervals
make that variance visible rather than hiding it. Rule-based simulation remains the gate's
backbone.
