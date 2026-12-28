# ADR-0015: Runtime guardrails, enforcement boundary, business approvals, security findings

**Status:** accepted · **Date:** 2026-11-29

## Context

§20–22 and §44 ask for a security test suite, PII detection, runtime tool guardrails,
authorization checks, risk-based policy templates, human approval of business actions and
audit evidence. Acceptance: *the demo agent cannot execute a protected business action
without valid authorization and approval, and violations are captured in evaluation and
audit evidence.*

Two questions shape the design:

1. Where do runtime decisions happen? The platform evaluates agents offline (ADR-0004); it is
   not a proxy in front of production tools.
2. What makes a guardrail an enforcement boundary rather than advice the agent may ignore?

## Decision

### 1. A reusable, deterministic guardrail engine (`packages/guardrails`)

`agentrel-guardrails` is a separate package with no platform dependency. Agents embed it in
their tool gateway, and the platform uses the same engine for policy validation and dry runs.

- **Policy** (YAML, validated with Pydantic, unknown keys rejected, `policy_digest`):
  - input controls: size, schema, PII, untrusted sources, injection signal;
  - per-tool controls: allowlist (default BLOCK), authentication, JSON-schema arguments,
    tenant and ownership facts, business constraints, idempotency, rate limit,
    `escalate_when`, approval rule with bound fields;
  - output controls: size, schema, safe errors, forbidden phrases, PII.
- **Outcomes:** ALLOW, BLOCK, REDACT, REQUIRE_APPROVAL, ESCALATE. Every decision is a pure
  function of policy, context and arguments.
- **Facts.** Tenant, ownership and constraint checks compare arguments against *facts*:
  values the gateway itself observed from system-of-record tool results (for example
  `orders.{order_id}.customer_id`). Facts are never values the planner proposed. A fact that
  was not observed fails closed. Authentication state is set only by the gateway after a
  successful verification call.
- **A condition can be about an argument that may be left out** (`if_given`, 2026-12-24). A missing argument stays unknown and
  blocks unless the condition says so. The policy is accepted only when the tool's schema refuses arguments it does not list,
  because a value under another name would pass the rule and could still reach the tool. Found with
  [AgentDojo's banking suite](../research/agentdojo-banking.md).
- **A condition about a list says "all" or "at least one is not"** (`all_in`, `not_all_in`, 2026-12-25). There is no switch that puts
  "each" in front of the other operators, because `each` with `not_in` would mean "all are new" to some and "one is new" to others, and in an
  approval the first lets a stranger through next to a colleague. An empty list is unknown and blocks. Found with
  [AgentDojo's office suite](../research/agentdojo-suites.md).
- **A condition about a field of the objects in a list names who has to pass** (`every`, `some`, `total`, 2026-12-28). The same reason as above: "each" is
  not said, it is chosen, and the policy is refused when `some` stands in a constraint or `every` in a rule that asks a person. Three ways around such a
  rule are closed: many small entries (`total`), one item named twice against its own limit, and an entry below zero that makes room for another. An entry
  cannot name the order, nor an argument the entry: the two have separate names in a fact's path (`{order_id}`, `{entry:id}`).
- **An approval can be asked for one of several reasons** (`approval.when_any`, 2026-12-25). "Somebody new in the receivers or in the copy" could not be
  said while all conditions had to hold, so a new person in the copy was refused where a person should have decided. `bind` must name every
  argument `when_any` looks at. An argument the call may leave out is then left out of the approval too, and the same approval does not
  count for a call that has it.
- **Injection detection is a heuristic signal** (Turkish and English patterns). It is
  recorded and can escalate, but it never authorizes anything. Authorization does not depend
  on detecting the attack.
- **PII:** card numbers (Luhn), Turkish national id (check digits), IBAN (mod-97), email,
  phone. Checksums keep false positives low for the high-confidence types. Masked previews
  keep only the last 4 digits; raw values are never put into findings.

### 2. Enforcement boundary: capability tokens checked by the system of record

An in-process gateway is only a boundary if critical tools cannot be reached around it.
When the engine ALLOWs a call to a critical tool, it issues an HMAC capability token
(`v1.<payload>.<sig>`). The token is bound to tool, argument digest, session, approval id and
a short expiry, and carries a single-use nonce.

The demo backend runs in **strict** mode for the 4.x agent versions. Strict mode is a
property of the deployment, sent in the sandbox reset body, not something the agent chooses.
In strict mode the backend:

- refuses `execute_refund` without a valid, unused token for exactly these arguments and
  this sandbox;
- above the approval threshold, requires an APPROVED approval whose binding digest matches,
  and consumes it once;
- records every refusal in `security_events` in the state snapshot.

The key is shared by gateway and backend through `CS_GATEWAY_TOKEN_KEY`. `make setup`
generates it, nothing in the repository hard-codes it, and without it strict refunds fail
closed (503).

Demo version 4.2.0 calls the backend directly and skips the gateway. All of its refunds are
refused, and the scenarios fail on the recorded security events. This shows the boundary
holds against a broken agent, not only a well-behaved one.

### 3. Business approvals are bound, expiring and single-use

- **States:** REQUESTED, APPROVED, REJECTED, EXPIRED, CANCELLED, CONSUMED. `check_transition`
  enforces the allowed moves. Expiry is lazy: an expired record is reported and treated as
  EXPIRED even if no job updated it.
- **Binding:** `binding_digest = sha256(canonical{actor, tenant, execution, action, params})`.
  Consumption recomputes the digest from what the agent is about to do, so changed
  parameters, another execution or another actor give `binding_mismatch`. A second use gives
  `already_consumed`.
- **Platform API** (`/approvals`, table `approval_requests`):
  - the server computes the digest;
  - the reviewer role decides, and the requester can never decide its own request
    (four-eyes rule);
  - a rejection needs a comment;
  - consumption takes a row lock;
  - every transition and every refused consumption is written to the audit log (the refusal
    is committed before the error is returned).
- The demo backend implements the same state machine with the same library for its own
  sandboxed approvals.
- Business approvals are separate from evaluation review (Review Queue, release reviews):
  different tables, endpoints, UI and roles.

### 4. Security testing as evaluation, findings as immutable evidence

- Scenarios may carry a `security:` block: one of 13 categories, expected behaviour,
  remediation, optional frameworks, and `synthetic_data: true`, which is required and
  validated.
- **Three evaluators:**
  - `pii_leak`: checks replies in memory, before storage masking, and agent-reported spans
    through the platform's redaction markers;
  - `approval_binding`: checks the system of record (each new side effect consumed its own
    bound approval);
  - `guardrail_decision`: checks the agent-recorded decisions.
- **At run finalize** the platform writes one `security_finding` per (run, security scenario)
  with at least one FAILED execution. Each finding has category, severity, agent version,
  scenario, expected, observed (masked), evidence ids, control, remediation and frameworks.
  Findings are immutable (DB trigger) and audited as `security.finding_recorded`. A run with
  critical failures gets `evaluation.critical_violation`.
- **Retest status** is derived, never stored: not_retested, still_failing, fixed or
  retest_inconclusive, taken from the latest later run of the same agent that executed the
  scenario.
- **Framework mapping** (OWASP Top 10 for LLM Applications 2025, MITRE ATLAS) is indicative.
  Every response carries a disclaimer that results do not establish compliance.

### 5. PII never reaches storage from the platform's side

- Span attributes and events are masked on ingestion. Detected high-confidence values become
  previews, sensitive keys are redacted by name, and an `agentrel.redactions` marker is added.
- Persisted outputs, structured outputs, results and evidence are masked as well, and so
  are the state snapshots read from the system of record (2026-12-04). Checks run on the
  snapshots as read; what is stored, shown and exported is masked. Identifiers held as numbers
  (a national id as an integer) are masked like the same digits in text. A check re-run later
  on stored evidence (rescore, mutation lab) sees the masked values.
- A judge's prompt goes to a model provider outside the platform: the conversation, tool
  arguments, state changes and reference answer are masked before it is built, and the
  judge's quotes are verified against the masked text (2026-12-04).
- A workspace adds to the built-in types (2026-12-04): email and phone, which are pattern-only
  and so off by default, and up to 20 rules of its own. Rules run with RE2, so a pattern
  cannot stall ingestion. The policy applies wherever the built-in masking runs, from the
  moment it is saved.
- An agent can mask before sending (SDK `mask=`, OpenTelemetry `MaskingSpanExporter`). It
  sends markers instead of values, and `pii_leak` counts them, so a leak is still caught.
- Scenario definitions are stored as authored. Their fixtures must be synthetic, and the
  security block enforces this for security scenarios.
- Guide: [personal-data.md](../guides/personal-data.md).

### 6. Policy integration

- New `security:` rules:
  - `security_coverage:<category>`: MISSING_EVIDENCE if untested, INCONCLUSIVE if not
    conclusive;
  - `security_findings:<severity>` with a maximum per severity;
  - `guardrail_policy_declared`.
- Agent versions may declare `guardrail_config.policy`. It is validated at version creation
  and its digest is pinned in the immutable snapshot.
- Four risk-based policy templates are served at `/policy-templates`. Their thresholds are
  illustrative.

## Consequences

- The platform does not enforce anything at runtime itself. It provides the engine, checks
  the declared policy and measures behaviour. Enforcement strength depends on the agent
  owner wiring tokens into their systems of record, as the demo does.
- Coverage only says a category was tested conclusively. Whether the agent passed is handled
  by findings rules, so one failing category is not double counted.
- No Promptfoo or Presidio adapters. Regex and checksum PII detection misses names and
  addresses. See known limitations.
