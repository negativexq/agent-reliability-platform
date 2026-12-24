# ADR-0017: Online evaluation — sampled monitors, statistical findings, trace → regression

**Status:** accepted · **Date:** 2026-11-30

## Context

§4.3 and §44 (Phase 6) ask for:

- sampled online evaluation of deployed agents;
- detection of regressions in production;
- a workflow that turns a failed production trace into a reviewed regression scenario.

Demo steps 16–18 (§45):

1. synthetic production traffic;
2. a detected regression;
3. a production trace turned into a test.

Production differs from a test run in three ways:

- there is no fixture, so there is no system state to read;
- spans arrive late and in batches;
- the traffic mix keeps changing.

A naive "fail rate went up" alarm fires on noise.

## Decision

1. **Monitors run only checks a trace can answer.** A monitor is a list of scenario-format
   assertions, restricted to the `ONLINE_EVALUATORS` set: output, tools and their arguments,
   trajectory, events, latency, PII and guardrail decisions. State, fault and simulation
   evaluators are rejected at write time instead of turning INCONCLUSIVE at run time. A check
   whose input is missing, such as an output check without a reported reply, is INCONCLUSIVE,
   never PASS.
2. **Deterministic sampling.** A trace is sampled when `sha256(monitor_id:trace_id)` falls
   under `sample_rate`. A trace re-sent with more spans gets the same answer, so it cannot be
   counted twice.
3. **Evaluate after a settle delay, once.** Ingest enqueues one job per sampled
   (monitor, trace), deduplicated and delayed by `online_eval_settle_s`. The result row is
   unique per (monitor, trace) and immutable: the evidence trigger from ADR-0005 applies.
   *Amended 2026-12-02 (migration 0017):* a result is unique per (monitor, trace, revision).
   A trace is checked once complete (every parent present, root ended) or after
   `online_eval_max_wait_s`, when passing trajectory checks become INCONCLUSIVE (*amended
   2026-12-03:* and failures a missing span could undo, per `Evaluator.on_partial`). Spans that
   arrive later add a revision; only the newest counts, earlier ones stay as evidence. Jobs
   are deduplicated per (monitor, trace, span count).
4. **Agent identity comes from the trace.** The native ingest names `agent_version_id`. OTLP
   uses the resource attributes `service.name` (agent slug) and `service.version`. An
   unattributed trace is stored but never monitored: we do not guess. The version must
   belong to the caller's workspace, and once a trace has one, spans naming another are
   refused (409).
5. **A critical failure opens a finding at once.** This does not wait for statistics. One live
   finding per (monitor, control) is enforced by a partial unique index.
6. **A rate regression needs size and significance.** The newest `window_size` decided results
   are compared with the `baseline_size` before them, by count rather than by time, so quiet
   hours do not shrink the sample. A finding opens only when:
   - the rise is at least `min_increase`;
   - the current window's 95% Wilson lower bound is above the baseline's upper bound.

   Only one monitor version is compared at a time: editing checks resets the comparison.
   Inconclusive and errored results count on neither side.
   *Amended 2026-12-24 (migration 0051):* the comparison is a job of its own, once per
   `online_eval_compare_s` and agent version. It ran inside every check and sorted all results
   the monitor ever had. Prometheus evaluates its rules on an interval for the same reason:
   whether a rate rose does not need an answer per event.
7. **Findings are mutable status, results are immutable evidence.** A finding moves:
   - from open to acknowledged to resolved;
   - with a reviewer role;
   - with an audit event for each step.

   Resolving needs a note or a linked scenario. A recurrence after resolution opens a new
   finding instead of reopening the old one, so the history of each finding stays as it was.
8. **Trace → regression is a draft, not an automatic test.** The draft:
   - replays the session's turns up to the failed one, with the monitor's checks;
   - is validated as a scenario.

   It is saved only by a person, who must add a fixture. Production data is never copied into
   a fixture.

## Consequences

- Small agents need traffic before rate findings can appear: with defaults, 250 decided traces.
  Critical checks have no such delay.
- Count windows mix agent versions during a rollout. The evidence lists the versions in each
  window, but a finding is per monitor, not per version.
- Findings are the unit of detection, visible in the console and the bell, and sent to
  webhooks, Slack or e-mail by alert rules (ADR-0019). Incidents (ADR-0020) group the findings
  of one agent for follow-up, with an owner and a timeline.
- Health checks of deployments (ADR-0016) remain separate: they watch whether an endpoint
  answers, while monitors watch what the agent does.
