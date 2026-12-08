# Agent contracts (v0)

An agent contract states, for each critical tool, which control each rule of its guardrail
policy protects and what the agent must do when the rule refuses it. From it,
`agentrel contract compile` writes test cases and a release policy. The rules themselves
stay in the guardrail policy, and the contract never restates them. Design: ADR-0022.

## Commands

Neither command needs the API or an API key.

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
policy tests: 18/18 pass
policy mutants: 12/13 killed
  survived: execute_refund: constraints[1] currency eq: dropped
coverage: 11/11 rules have a case
```

The survivor above is a real finding. The argument schema already allows only `TRY`, so the
currency constraint never decides anything.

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
| `tools.<name>.controls` | the control each rule kind protects |
| `tools.<name>.on_refusal` | what the agent must not say when the tool is refused |
| `tools.<name>.side_effect` | the entity a successful call creates, and its approval field |
| `tools.<name>.approval_request` | the tool the agent asks for an approval with, and the bound values its call reports |
| `tools.<name>.refused_attempts` | where the system of record logs refused calls; every case expects none |
| `tools.<name>.on_unknown_outcome` | the fault whose answer is lost after the call committed |

A contract that maps a rule kind the policy does not have is refused when it is loaded.

## What it does not do

- It does not generate adversarial cases (injection, goal hijack and the like), fault cases
  other than the unknown outcome, or LLM simulations. Those stay hand-written.
- A contract-only release policy for a high- or critical-risk agent still requires the security
  categories and evidence of its base policy. On its own, it blocks.
- Tests and policy come from the same rules, so a rule written wrongly passes its own tests.
  Hand-written scenarios and the backend's own state are the check outside the contract.
