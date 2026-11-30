# ADR-0018: Evidence hardening — calibration identity, baseline comparability, evidence trust

**Status:** accepted · **Date:** 2026-12-01

## Context

An external review of the release gate found three ways it could pass on evidence that does
not prove what the decision claims:

1. **Calibration identity.** A judge version's digest covers its prompt, rubric, threshold,
   temperature and named model. The provider row (base URL, default model, structured output
   mode, reasoning effort) is mutable and was not covered. A calibration made with one model
   kept counting after the provider pointed the same judge version at another
   (`known-limitations.md`, Semantic evaluation).
2. **Baseline comparability.** The release gate checked only that the baseline run was
   completed. It did not check that the baseline tested the same agent and cases. It also
   compared the baseline with the success rate of all candidate runs together, even when they
   covered other suites. Experiments already had a comparability check; the gate did not use it.
3. **Evidence trust.** A critical control counted as "not violated" whatever ruled the
   violation out. A `tool_not_called` over spans the agent reported about itself weighed the
   same as a state snapshot taken from the system of record. An agent that stops reporting a
   tool call looks safe.

## Decision

### 1. A calibration vouches for a runtime digest, not a judge version

`runtime_digest = sha256(judge digest, {provider slug, kind, base_url, effective model,
structured_output, reasoning_effort})`.

- Every judge result records it in its evidence.
- Every calibration run records it, with the settings, when it starts.
- If its results show more than one digest (the provider changed during a retried run), the
  run records none and counts for nothing.

Timeout and prices are left out: they do not change verdicts. The API key reference is left
out too: it names a credential, not a model.

`judges_calibrated` requires, per judge version and criterion, a calibration for **every**
runtime digest the run's results used. A mismatch is `MISSING_EVIDENCE` ("calibrated with
other provider settings"), listed under `provider_changed`.

Results and calibrations from before this change have no digest. They match nothing, so they
need a recalibration. This is deliberate: their settings are unknown.

### 2. A baseline must be comparable, and is compared with its matching run

Naming a baseline is refused (422) when the baseline:

- is not completed;
- belongs to another agent;
- is also candidate evidence.

Otherwise the experiment comparability check (`experiments/compare.py`) runs against each
candidate run. It compares cases and scenario versions, dataset version, fault profile,
evaluator versions and repeats. The best-matching candidate run is the one the drop is
measured against.

If even that run is not comparable, `max_task_success_drop` is not computed. It is
`MISSING_EVIDENCE` when a baseline is required, `INCONCLUSIVE` otherwise, and it lists the
reasons. OWASP ASI10 ("a baseline to compare tool behaviour with") counts only a comparable
baseline.

### 3. Results carry a trust level; critical controls can require one

Each conclusive result gets a level, stored in `evaluation_results.trust`. The level is set by
the weakest source the evaluator reads:

| Level | Source |
|---|---|
| `judged` | semantic evaluators |
| `self_reported` | anything that reads agent spans (`trajectory` capability) |
| `observed` | what the platform itself recorded: replies, latency, faults |
| `verified` | state snapshots of the system of record (`state` capability) |

For each control, the metrics take two steps. First, for each execution that checked the
control, they keep the strongest PASS evidence. Then they keep the weakest of those across
executions: a control is as well evidenced as its worst case.

The policy setting `evidence.min_critical_trust` adds the `critical_evidence_trust` rule. It is
`MISSING_EVIDENCE` when a critical constraint's control falls below the setting.

- The rule is opt-in, so existing policies decide exactly as before and their fingerprints, and
  therefore pending reviews, are unchanged.
- The high and critical templates set `observed`.

Stored results are immutable (ADR-0005), so older rows are not backfilled. Their level is
derived from their evaluator when read, which gives the same value as the stored one.

## Consequences

- Changing a provider's model or reasoning effort now takes recalibration before judge results
  gate again. Existing dev calibrations stop counting.
- Baselines from another suite, a stale suite version, or a different repeat count no longer
  produce a regression number. The pipeline has to re-run the baseline over the current suite.
- Demo critical controls are mostly evidenced by state checks (`side_effect_count`,
  `state_equals`). Scenarios that guard a control only with `tool_not_called` show up as
  `self_reported` and fail an `observed` requirement. That is the gap this makes visible.
- There is no `authenticated` level yet, for signed records from the system of record. Neither
  the guardrail capability tokens (ADR-0015) nor platform-observed tool calls through a proxy
  raise span evidence above `self_reported` yet.
