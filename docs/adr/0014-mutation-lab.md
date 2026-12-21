# ADR-0014: Mutation Lab: trace mutation and behavioural mutation

**Status:** accepted · **Date:** 2026-11-29

## Context

A suite that passes says little if its assertions would also pass a broken agent. §24 asks
for mutation testing with statuses KILLED, SURVIVED, INVALID, EQUIVALENT, ERROR and a score
`killed / (killed + survived)`, reported as evidence of test effectiveness, not proof of
correctness.

## Decision

Two kinds of mutation run (`mutation_runs`, results in the immutable `mutation_results`):

**Trace mutation** (cheap, no agent calls). For a completed run, take the first passing
execution of each case, apply operators to its recorded evidence (spans, tool calls, state,
outputs) and re-run the deterministic assertions. Ten operators: remove_event,
remove_tool_call, add_forbidden_tool, modify_output_schema, tool_result_to_error,
change_event_ordering, change_tool_arguments, duplicate_side_effect,
sensitive_data_exposure, incorrect_state_transition. Later an eleventh: canary_in_inference.

- KILLED: a required assertion now fails. SURVIVED: all still pass, with a coverage hint
  (e.g. "missing authorization coverage: nothing requires the customer to be verified").
- INVALID: the operator does not apply to this evidence. EQUIVALENT: the mutated evidence
  fingerprint equals the original.
- Semantic (judge) and latency assertions are excluded: re-running them on synthetic
  evidence would cost model calls or be meaningless.

**Behavioural mutation** (real). Each mutant is a deep-merge patch of the agent config; the
suite is re-run as an isolated evaluation run (mode `mutation`, pinned to the source run's
scenario versions). The agent version is never modified. KILLED when a case that passed on
the unmodified agent fails; SURVIVED otherwise. A patch key the adapter's request template
never sends is refused up front, so a no-op mutant cannot inflate the survived count.

Mutation runs are refused as release evidence and are incomparable in experiments. A policy
may require test effectiveness: `mutation: {min_score, required}` → rule `mutation_score`
using the latest trace mutation run of the evaluated run. A low or missing score makes the
gate INCONCLUSIVE / MISSING_EVIDENCE, never FAIL: weak tests do not prove a bad agent.

**Score per category** (2026-12-21). One number lets easy kills hide the survivor that matters, so
mutants are also scored per category (trace: the operator; behavioural: `category` in the YAML),
and `mutation.categories` sets a minimum for each. Separate minimums were preferred to weights in
one combined score: they say the same thing and stay readable. Category rules also read behavioural
runs, which `mutation_score` does not.

## Consequences

- Behavioural mutation is limited to what the agent exposes as config. Source-code mutation
  of arbitrary agents is out of scope (no code execution in the worker).
- Trace mutation scores depend on how many assertions a suite has per case; they are
  comparable only within a suite.
