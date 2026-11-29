# ADR-0010: Judges must be calibrated before they gate releases

**Status:** accepted · **Date:** 2026-11-28

## Decision

- **Calibration sets** hold human-labelled examples per criterion (conversation, tool calls,
  observed state changes, verdict, optional score, labeller). Items are immutable; imports are
  idempotent by external id. Resolved review tasks can be promoted into a set.
- **Calibration runs** pin the item ids, judge every item and store per-item results. Metrics:
  agreement with a Wilson interval, Cohen's κ, confusion matrix, false pass rate (judge PASS
  where humans said FAIL), false fail rate, coverage (conclusive / total), Pearson correlation
  of scores. Inconclusive and errored items lower coverage; they are never counted as agreement.
- **Policy rule `judges_calibrated`** (on by default; tune or relax it under `judges:`):
  no judges used → `NOT_APPLICABLE`; a used judge version without a completed calibration on a
  set of ≥ `min_items` → `MISSING_EVIDENCE`; agreement, κ or false pass rate outside thresholds
  → `INCONCLUSIVE`; otherwise `PASS`. Calibration is looked up for the exact judge version a
  run used.
- Semantic quality metrics (`task_completion`, `groundedness`, …) are the pass rates of the
  same-named evaluators and can be thresholded under `quality:` like any other metric.

## Why INCONCLUSIVE, not FAIL

A poorly calibrated judge says nothing reliable about the agent. Blocking on it would punish
the agent for the judge's noise; passing on it would trust noise. INCONCLUSIVE forces a person
to look, which is what the evidence supports.
