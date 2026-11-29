# ADR-0006: Deterministic release decisions

**Status:** accepted · **Date:** 2026-11-28

The gate is a pure function `(policy, metrics, evidence, reviews) -> decision`. Precedence:

1. critical rule failure → BLOCK
2. missing required evidence → BLOCK if `block_on_missing_required_evidence` else INCONCLUSIVE
3. threshold / regression failure → BLOCK
4. errors, inconclusive mandatory evaluators, incomplete runs, insufficient samples → INCONCLUSIVE
5. human review required and not approved → REVIEW
6. otherwise PASS

LLMs may produce *inputs* (judge scores) but never the decision. The same inputs always
give the same decision, which makes decisions reproducible and auditable.
