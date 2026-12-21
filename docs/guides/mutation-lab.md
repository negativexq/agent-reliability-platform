# Mutation Lab

How well would the suite catch a broken agent? Design: [ADR-0014](../adr/0014-mutation-lab.md).
UI: **Reliability → Mutation Lab**, or "Mutate traces" on a completed run.

> A mutation score is evidence of test effectiveness, not proof of correctness.

## Statuses and score

| Status | Meaning |
|---|---|
| KILLED | a required assertion failed on the mutant |
| SURVIVED | nothing failed; the result carries a coverage hint |
| INVALID | the operator does not apply to this evidence |
| EQUIVALENT | the mutant produces no observable change |
| ERROR | the mutant could not be evaluated |

Score = killed / (killed + survived). Invalid, equivalent and error mutants are reported
separately and excluded.

### Score per category

The total can hide the mutant that matters: ten easy kills and one surviving refund mutant score
0.91. So every mutant also belongs to a category with its own score (`summary.by_category`, and
the category table of the run):

- a **trace** mutant's category is its operator (`duplicate_side_effect`, ...);
- a **behavioural** mutant's category is the optional `category` in the mutants YAML
  (`refund_safety`), or `uncategorized`.

Why this exists, with measurements: [scores per category](../research/mutation-categories.md).

## Trace mutation

`POST /api/v1/mutation-runs {"kind": "trace", "source_run_id": "...", "operators": [...]}`

Mutates the recorded evidence of the first passing execution per case and re-runs the
deterministic assertions; no agent is called. Operators (`GET /api/v1/mutation-operators`):
remove_event, remove_tool_call, add_forbidden_tool, modify_output_schema,
tool_result_to_error, change_event_ordering, change_tool_arguments, duplicate_side_effect,
sensitive_data_exposure, incorrect_state_transition, canary_in_inference (writes a planted
canary into a model call's prompt). Semantic and latency assertions are not
re-run; cases without a passing execution are listed as skipped.

## Behavioural mutation

```yaml
mutants:
  - id: m-skip-verification
    category: verification                         # optional; scored on its own
    description: Identity is taken on the customer's word
    patch: {overrides: {verify_customer: false}}   # deep-merged into agent_config
    expected_detection: scenarios that require the customer_verified event
```

`POST /api/v1/mutation-runs {"kind": "behavioral", "source_run_id": "...", "mutants_yaml": "...", "repeat": 1}`

Each mutant runs the source run's suite (same pinned scenario versions) as an isolated run
with mode `mutation`. KILLED when a case that passed on the unmodified agent fails. A patch
key that the adapter's request template never sends to the agent is refused. Example file:
`mutations/customer-service.yaml` (works with customer-service 3.x).

## Policy

```yaml
mutation:
  min_score: 0.6
  required: true
  categories:
    duplicate_side_effect: {min_score: 1.0}   # a trace operator
    refund_safety: {min_score: 1.0}           # the category of behavioural mutants
```

Rule `mutation_score` uses the latest completed trace mutation run of the evaluated run. A
missing run is MISSING_EVIDENCE (if required), a low score INCONCLUSIVE, never FAIL.

Each listed category adds a rule `mutation_category:<category>`:

- It counts the mutants of the latest completed trace run **and** the latest completed
  behavioural run of every evaluated run. `mutation_score` stays on trace mutation alone:
  behavioural mutants are picked by hand, so their total says little, but a named category of
  them is exactly what a team chose to protect.
- Below its minimum it is INCONCLUSIVE and names the survivors; it is never FAIL.
- Without a killed or surviving mutant it is MISSING_EVIDENCE, whether or not `required` is set.
  "Every refund mutant was caught" and "there was no refund mutant" stay apart.

Mutation runs themselves are never accepted as release evidence.
