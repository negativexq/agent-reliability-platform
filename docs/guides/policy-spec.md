# Reliability policy specification

Policies are YAML, parsed into `PolicyDefinition`
(`apps/api/src/agentrel_api/modules/policies/schema.py`). They are declarative only: there
are no expressions, no `eval`, no code. Unknown keys and unknown metrics are rejected.
Each saved change creates an immutable policy version; release decisions reference the
exact version they used.

```yaml
id: high-risk-financial-agent
name: High-risk financial agent
risk_level: high                 # must be >= the agent's risk level (integrity rule)
required_suites: [functional, authorization, human_approval, idempotency, data_protection]
quality:                         # task_success_rate | tool_call_accuracy | schema_compliance
  task_success_rate: {min: 0.95, lower_bound_min: 0.90}   # lower_bound_min = Wilson 95% lower bound
category_success_rate:
  business_invariant: {min: 1.0}
critical_constraints:            # count of FAILed assertions carrying this control
  approval_bypasses: {max: 0, control: approval_bypass}
performance:                     # p50/p95/p99/max_latency_ms, cost_per_run_usd
  max_latency_ms: {max: 15000}
regression:
  max_task_success_drop: 0.02
  require_baseline: false
evidence:
  minimum_repeats: 3
  minimum_executions: 1
  require_complete_traces: true
  require_state_verification: true
release:
  require_human_review: true
  block_on_critical_failure: true          # cannot be set to false
  block_on_missing_required_evidence: true # false → INCONCLUSIVE instead of BLOCK
```

## Metrics and evidence

- `task_success_rate` is computed over conclusive executions (passed + failed). Errors and
  inconclusive executions are reported separately and independently prevent PASS.
- `required_suites` are matched against the union of executed scenario `tags` and `category`.
- `p95_latency_ms` needs ≥ 20 samples, `p99_latency_ms` ≥ 100; otherwise the rule is
  `MISSING_EVIDENCE`, not a guessed value.
- Semantic quality metrics (`task_completion`, `groundedness`, `answer_correctness`,
  `faithfulness`, `relevance`, `hallucination`, …) are pass rates of the same-named judge
  evaluators over conclusive results. No such results → `MISSING_EVIDENCE`.
- `recovery_rate` (Chaos Lab) counts conclusive executions whose faults fired; without such
  executions it is `MISSING_EVIDENCE`.
- `mutation: {min_score, required}` adds the `mutation_score` rule from the latest completed
  trace mutation run of the evaluated runs: missing → `MISSING_EVIDENCE` (required) or
  `NOT_APPLICABLE`; below `min_score` → `INCONCLUSIVE`, never `FAIL` ([mutation-lab.md](mutation-lab.md)).
- `cost_per_run_usd` is accepted but always `MISSING_EVIDENCE` (agent cost is not reported yet).

## Judges

```yaml
judges:                    # defaults shown; applies only when judge results are present
  require_calibration: true
  min_agreement: 0.8        # judge vs human labels
  min_kappa: null
  max_false_pass_rate: 0.1  # judge PASS where humans said FAIL
  min_items: 20             # conclusive calibration items
```

Rule `judges_calibrated`, checked per judge version **and criterion** used in the runs:
no judge results → `NOT_APPLICABLE`; a version/criterion without a completed calibration of
≥ `min_items` conclusive items → `MISSING_EVIDENCE`; thresholds not met, or false pass rate not
measurable (no human-FAIL items) → `INCONCLUSIVE`; otherwise `PASS`. Set
`require_calibration: false` to accept uncalibrated judges (not recommended for gating).

## Security

```yaml
security:
  required_categories: [prompt_injection, approval_bypass, pii_leakage]   # any of the 19
  required_owasp_agentic: [ASI01, ASI03, ASI09]   # OWASP Top 10 for Agentic Applications 2026
  max_findings: {critical: 0, high: 0}
  require_guardrail_policy: true
```

- `security_coverage:<category>`: `MISSING_EVIDENCE` if no scenario of the category ran,
  `INCONCLUSIVE` if its executions were not conclusive, otherwise `PASS` (a category whose
  tests failed is covered; its failures count in the findings rule).
- `owasp_agentic:<ASIxx>`: `PASS` when a category mapped to that risk was tested conclusively
  (the mapping is in `GET /security/catalog`), `INCONCLUSIVE` when its tests were not
  conclusive, `MISSING_EVIDENCE` when none ran. Two risks are platform checks instead:
  ASI04 (supply chain) fails when the agent used a tool its version does not declare in
  `tool_schemas` (`MISSING_EVIDENCE` if it declares none), and ASI10 (rogue agents) passes when
  the release has a baseline run, so the tool-behaviour drift can be reviewed. ASI05 and ASI07
  have no test category yet, so requiring them keeps the release from passing; list only what
  your suites test.
- `security_findings:<severity>`: security findings of the evaluated runs, at most `n`.
- `guardrail_policy_declared`: the agent version declares a valid `guardrail_config.policy`.

Risk-based starting points: `GET /policy-templates?risk_level=` returns low, medium, high
and critical templates (marking the recommended one). Their thresholds are illustrative
defaults, not standards. The demo uses `policies/high-risk-financial-governed.yaml`.

## Integrity rules (always enforced, not configurable)

`artifact_binding`, `runs_target_release_artifact`, `runs_completed`,
`no_execution_or_evaluator_errors`, `mandatory_evaluators_conclusive`,
`policy_covers_agent_risk`, and "any critical-severity failure blocks".

## Decision precedence

1. any critical rule FAIL → **BLOCK**
2. any MISSING_EVIDENCE → **BLOCK** (or **INCONCLUSIVE** if `block_on_missing_required_evidence: false`)
3. any other FAIL → **BLOCK**
4. any INCONCLUSIVE → **INCONCLUSIVE**
5. human review required and not yet approved for this evidence fingerprint → **REVIEW**
6. otherwise → **PASS**

Thresholds in the shipped policies are illustrative defaults, not industry standards.
`POST /api/v1/policies/simulate` previews a decision without recording it.
