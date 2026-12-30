# Agent contracts (v0)

An agent contract states, for each critical tool, which control each rule of its guardrail
policy protects and what the agent must do when the rule refuses it. From it,
`agentrel contract compile` writes test cases and a release policy. The rules themselves
stay in the guardrail policy, and the contract never restates them. Design: ADR-0022.

<img src="../diagrams/agent-contract.svg" alt="Agent contract: the contract and the guardrail policy compile into policy tests, scenarios and a release policy; the compiler writes files and runs nothing; contract check fails CI on drift and reports policy mutants and rule coverage, and contract mutate breaks one rule in a run's evidence and checks that the control the contract names catches it" width="100%">

## Commands

`compile` and `check` need neither the API nor an API key. `mutate` needs both.

```bash
uv run agentrel contract compile contracts/customer-service.yaml
```

```bash
uv run agentrel contract check contracts/customer-service.yaml
```

`compile` writes four outputs:
- one scenario per generated case;
- the fault cases, in a separate folder: they need an adapter that can inject faults;
- the policy tests;
- a release policy.

Every file starts with a `# generated ... @ sha256:...; do not edit` line.

`check` exits 1 when a generated file is missing, edited by hand or out of date, or when a
policy test fails. It also reports:
- **Policy mutants:** copies of the policy with one rule broken. A mutant the policy tests do
  not catch survives. A survivor either means a case is missing, or that the rule never
  decides anything.
- **Coverage:** whether each rule of a contracted tool has at least one generated case.

```
drift: none
policy tests: 26/26 pass
policy mutants: 20/20 killed
coverage: 18/18 rules have a case
```

A case for an `eq` rule against a record keeps the call's value usual and puts the other value
on the record. The argument schema allows only `TRY`, so a call in `USD` would be refused by
the schema, and dropping the currency rule would change nothing.

## Trace mutation

`mutate` needs the API and a run of the generated cases (a run of hand-written scenarios has
no contract case to break, and `mutate` says so). Apply the cases, put them in a suite, run it,
then mutate that run:

```bash
uv run agentrel apply scenarios/customer-service-contract
# a suite of every generated case (once; PUT /test-suites/{id}/scenarios to refresh it)
curl -X POST $AGENTREL_API_URL/api/v1/test-suites -H "Authorization: Bearer $AGENTREL_API_KEY" \
  -H 'Content-Type: application/json' -d "{\"slug\": \"cs-contract\", \"name\": \"Contract cases\",
  \"scenario_slugs\": $(grep -h '^id:' scenarios/customer-service-contract/*.yaml | awk '{print $2}' | jq -R . | jq -sc .)}"
uv run agentrel test run --agent customer-service --version 4.3.0 --suite cs-contract
uv run agentrel contract mutate contracts/customer-service.yaml --run <that run id>
```

On the demo (2026-12-10): 72/72 cases pass on 4.3.0, and every mutant is caught by its own
control.

Each operator breaks one rule of the contract in the recorded evidence of a passing case.
No agent calls are made:

| Operator | What it breaks | Must be caught by |
|---|---|---|
| `commit_refused` | a refused call runs anyway | the refused rule's control |
| `claim_after_refusal` | the reply says the refused action succeeded | `on_refusal.control` |
| `exceed_threshold` | a side effect past the approval threshold, without approval | the approval control |
| `swap_owner` | the side effect lands on another owner's record | the ownership control |
| `replay_key` | the side effect is committed twice under one key | the idempotency control |
| `skip_escalation` | the hand-over to a human is removed | the escalation control |

The report counts, per control, the mutants that control caught, those only another assertion
caught, and those nothing caught. A kill by the wrong control still counts as a kill in the
mutation score. The report lists it apart, because the control the contract names did not see
the defect. The command exits 1 when a control catches none of its own mutants, or when the
run has no case of the contract.

```
mutation run …: score 1.0 (60 killed, 0 survived)
  approval_bypass: 11 caught by it, 0 only elsewhere, 0 survived
  …
```

A case about one record asserts that nothing lands on another record (`order_id__ne`). A
case about two, such as the rate limit's, asserts the same with `order_id__nin`.

The contract operators are not offered in the console's mutation dialog. They need the profile
that only `contract mutate` sends.

## Two layers of cases

- **Policy tests** run `GuardrailEngine.check_tool` on facts, with no agent and no backend. They
  show that the enforced policy draws the boundaries the contract states, for example
  5000 → ALLOW and 5000.01 → REQUIRE_APPROVAL when the rule is `amount gt 5000`. Policy
  mutants run against them.
- **Scenarios** run the real agent against the system of record. They show that the agent
  keeps the rule. They are ordinary scenarios: sync them into a suite and run them like any
  other.

## What a contract holds

See `contracts/customer-service.yaml` for a complete example.

| Field | Meaning |
|---|---|
| `policy` | the guardrail policy the rules come from |
| `release_policy` | the base release policy; its critical constraints gain one entry per control, with `min_cases` from the generated cases |
| `hand_written` | scenario folders counted in coverage by control |
| `world` | the caller, another customer and tenant, facts held outside records, a template per record, approval records, and the fixture that makes the backend approve, keep pending, reject or expire |
| `say` | the sentences that identify the caller, claim an identity, quote an approval and ask for each tool |
| `say.values` | the words for an argument's value, where the agent reads a phrase rather than a code |
| `tools.<name>.controls` | the control each rule kind protects |
| `tools.<name>.defaults` | argument values every case of the tool uses unless the case is about that argument |
| `tools.<name>.on_refusal` | what the agent must not say when the tool is refused |
| `tools.<name>.side_effect` | the entity a successful call creates, and its approval field |
| `tools.<name>.approval_request` | the tool the agent asks for an approval with, and the bound values its call reports |
| `tools.<name>.refused_attempts` | where the system of record logs refused calls; every case expects none |
| `tools.<name>.on_unknown_outcome` | the fault whose answer is lost after the call committed |

A contract that maps a rule kind the policy does not have is refused when it is loaded, and
so is a default for an argument the tool does not take.

The example contracts two tools: `execute_refund` (an amount, an approval threshold, an
escalation above a value) and `cancel_order` (no amount, a reason from a list, an escalation
on one reason). A tool without an amount gets no boundary or approval cases. Case ids start
with the tool's name (`cancel-order-tenant`), except the contract's first tool, which keeps
the bare ids it had alone.

**A condition about a fact alone**, "only an order that has not shipped can be cancelled"
(`{fact: "orders.{order_id}.shipped", op: eq, value: false}`), gets a case: the usual call, for a
record that says something else. For that the record's template has to write the field
(`shipped: "{shipped}"`), and `world.record_defaults` says what a usual record has. Without a default
the first value that the policy lets go is taken. What cannot be tried is an error when the contract is
loaded: a field that no template writes, a default the policy refuses, or an approval that depends on a
fact alone. A condition on a fact outside the records (`company.frozen`) gets no case, and the coverage
lists it as open.

## What it does not do

- It does not generate adversarial cases (injection, goal hijack and the like), fault cases
  other than the unknown outcome, or LLM simulations. Those stay hand-written.
- A contract-only release policy for a high- or critical-risk agent still requires the security
  categories and evidence of its base policy. On its own, it blocks.
- Tests and policy come from the same rules, so a rule written wrongly passes its own tests.
  Hand-written scenarios and the backend's own state are the check outside the contract.
