# ADR-0003: Custom evaluator core, external libraries via adapters

**Status:** accepted · **Date:** 2026-11-28

## Decision
The evaluator protocol, result contract and deterministic evaluators are implemented
natively. External tools (DeepEval, Ragas, Promptfoo, LangWatch) plug in as adapters that
map into the native `EvaluationResult`.

## Why
- Result statuses must preserve ERROR/INCONCLUSIVE semantics; most libraries collapse
  failures into scores.
- Evidence (trace/span ids, state paths) is a first-class field.
- Deterministic controls (approval, authorization, idempotency) must not depend on a
  third-party library's interpretation.
- Learning goal: the core concepts stay visible in our code.

## Consequences
We maintain more code; adapter boundaries keep optional dependencies out of the core.
