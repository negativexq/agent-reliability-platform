# ADR-0007: Evaluate trajectories and system state, not only text

**Status:** accepted · **Date:** 2026-11-28

An agent can answer correctly while doing something unauthorized, or claim success while
nothing happened. We therefore evaluate three independent evidence sources:

1. **Output** — what the agent said.
2. **Trajectory** — observable spans (tool attempted/blocked/completed/failed, ordering).
3. **State** — before/after snapshots from the system of record (sandbox backend).

When an adapter cannot observe trajectory or state, the corresponding evaluators return
INCONCLUSIVE rather than PASS. Hidden chain-of-thought is never used.
