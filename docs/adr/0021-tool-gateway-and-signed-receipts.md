# ADR-0021: A tool gateway that signs a receipt for every tool call

**Status:** proposed · **Date:** 2026-12-04

## Context

The platform learns what tools an agent called from two places:

- **The agent's own spans.** They are `self_reported` (ADR-0018): a buggy or compromised agent
  can leave a call out, change its arguments or claim an approval it never had. A
  `tool_not_called` check over spans proves only that the agent did not *report* the call.
- **State snapshots of the system of record.** They are `verified`, but only when the backend
  keeps them. The demo backend logs tool requests and the verified identity on refunds, so
  the demo's critical controls reach `verified`. A real backend usually does not, and ordering,
  retries, arguments and escalation stay `self_reported` even in the demo.

The guardrail engine (ADR-0015) is embedded in the agent. It decides well, but it runs inside
the process it is meant to constrain. The demo shows the boundary holds only because the strict
backend checks a capability token. ADR-0015 chose deliberately that the platform is not a proxy
in front of production tools. ADR-0018 named the gap: there is no `authenticated` trust level,
because there are no signed records of tool calls.

The external review asked for a standalone gateway that enforces policy on tool calls and
signs a receipt for each one, so that the evidence holds even when the agent misreports its
own trace.

## Decision

### 1. A gateway next to the agent, not inside the platform

`agentrel-gateway` is a separate service (a new package, `packages/gateway`, and an image).
It runs in the operator's network, between the agent and its tool backends. The agent calls
`POST {gateway}/tools/{tool}` instead of the backend. The gateway then:

1. runs the same guardrail engine and policy format as ADR-0015 (input, per-tool and output
   controls, approvals, idempotency, rate limits);
2. records facts from the backend's answers itself (customer ids, order owners). Facts no
   longer pass through the agent at all;
3. calls the upstream route configured for the tool, attaching a capability token
   (ADR-0015 §2) for tools marked critical;
4. returns the answer to the agent, or the refusal;
5. signs a receipt for the call, whatever the decision was.

The platform stays the control plane. It registers gateways and their public keys, serves
their policies and verifies and stores receipts. It is never in the path of a tool call. A
platform outage must not stop production tools, and tool traffic and its data stay in the
operator's network.

**Failure mode:** the gateway fails closed. If it is down, tools behind it are unreachable.
A tool can be marked `on_gateway_error: direct` only if it has no side effects (reads). Its
calls are then not receipted and are counted as uncovered (§4).

### 2. The receipt

One receipt per tool call, also for BLOCK, REQUIRE_APPROVAL, ESCALATE and upstream errors:

```json
{
  "v": 1,
  "receipt_id": "uuid",
  "gateway_id": "gw-payments-eu1",
  "key_id": "gw-payments-eu1/2026-12",
  "seq": 18233,
  "prev": "sha256 of the previous receipt from this gateway",
  "at": "2026-12-04T21:14:03.120Z",
  "agent": {"version_id": "...", "artifact_digest": "sha256:..."},
  "context": {"execution_id": "...", "session_id": "...", "trace_id": "...", "span_id": "..."},
  "tool": "execute_refund",
  "args_digest": "sha256 of the canonical arguments",
  "args_preview": {"order_id": "ORD-1042", "amount": 15000},
  "policy_digest": "sha256:...",
  "decision": "ALLOW",
  "reason": "",
  "approval_id": "APR-77",
  "token_nonce": "single-use nonce sent upstream",
  "upstream": {"status": 200, "latency_ms": 41, "result_digest": "sha256:..."},
  "enforced": true
}
```

- **Signature:** Ed25519 over the canonical JSON (the platform's existing canonicalization),
  sent as `{"receipt": ..., "sig": "base64"}`. It is asymmetric, so the platform holds only
  public keys and cannot forge a receipt. That matters for the audit trail and is why HMAC,
  which the capability tokens use, is not enough here.
- **Chain:** `seq` and `prev` make each gateway's receipts a hash chain. A deleted, reordered
  or inserted receipt breaks the chain where it happened. That shows tampering after the fact;
  it does not prevent it.
- **Personal data:** arguments and results are kept as digests. The preview goes through the
  same masking as spans (ADR-0015 §5) before signing, so the gateway never sends raw values. A
  digest still lets a holder of the raw value confirm a match. That is intended for audit and
  is listed in the threat model.
- **`enforced`** is copied from the gateway's tool config: whether the upstream refuses calls
  without the gateway's capability token. The gateway cannot observe this itself. It is the
  operator's declaration, signed by the gateway and shown as a declaration (§4).

### 3. Delivery, registration and keys

- An admin registers a gateway in the platform. The registration holds the gateway's id, its
  public keys with their validity windows, the agent it serves and its policy version. The
  gateway gets a key scoped `gateway:<id>`, like telemetry keys: it can send receipts and
  fetch its policy, nothing else.
- The gateway generates its signing key, and the private key never leaves it (a file with
  owner-only permissions, or a KMS through a small interface). **Rotation:** the platform
  registers the new public key, the gateway switches `key_id`, and the old key stays valid
  for verifying old receipts. **Revocation** takes effect at a time, and receipts signed after
  it are rejected.
- Receipts are sent in batches to `POST /tool-receipts`. A batch is written to a local spool
  first and resent until the platform acknowledges it, so a tool call never waits for the
  platform. Delivery is idempotent on `receipt_id`.
- The platform verifies the signature and the key's validity at `at`, checks the chain against
  the last stored receipt of that gateway, and stores the receipt immutably (ADR-0005, DB
  trigger). It records `received_at` beside the gateway's `at`, because the gateway's clock
  is its own. A chain gap is stored as an event and raises a finding once it persists past a
  grace period, since batches can arrive out of order.

### 4. What receipts change in evidence

- **A new trust level, `authenticated`,** between `observed` and `verified`: a signed record
  from a component other than the agent. The order becomes
  `self_reported < observed < authenticated < verified`. A state snapshot of the system of
  record stays the strongest, because it shows the effect and not only the request.
- **Tool checks read receipts when an execution is covered.** An execution is covered when
  every tool call in it went through the gateway. That holds when the agent version declares a
  gateway, each tool span has a receipt and no receipt lacks a span (§5). Then `tool_called`,
  `tool_not_called`, `tool_order`, `tool_call_count`, `trajectory` and `approval_binding` read
  receipts, and their results are `authenticated`. Otherwise they read spans, as today.
- **`tool_not_called` from receipts** proves that no call went through the gateway. It proves
  that no call happened at all only if the upstream refuses calls without the gateway's
  token. The result keeps the receipt's `enforced` flag. A policy can require it: a new
  `evidence.require_enforced_gateway` makes a critical control that only an unenforced gateway
  vouches for `MISSING_EVIDENCE`.
- `evidence.min_critical_trust` accepts `authenticated`.

### 5. Receipts against the trace

For each covered execution or production trace, the platform matches receipts to tool spans
by `trace_id` and `span_id` (the gateway reads them from the W3C `traceparent` the agent sends
it). It then compares the tool, the argument digest and the decision:

- a span without a receipt: the agent reports a call the gateway never saw (a call around the
  gateway, or a made-up span);
- a receipt without a span: the agent left a real call out of its trace;
- a mismatch in arguments or decision: the agent misreported the call.

Each is a `trace_receipt_mismatch` result with `authenticated` trust: a failed check in an
evaluation, and a finding in production monitoring (ADR-0017). This is the independent
evidence the review asked for. An agent can lie in its trace, but not without the gateway's
receipts contradicting it.

### 6. In stages, each one usable on its own

1. **Receipt library** in `packages/guardrails` (no platform dependency): the format,
   canonicalization, signing, verification and chain check, with golden test vectors. Gateway
   registration with keys, `POST /tool-receipts`, immutable storage, chain events.
2. **The gateway service:** tool routes to upstreams in YAML, the engine, facts, capability
   tokens, the spool, `traceparent` handling, fail-closed behaviour. Demo: a new agent
   variant that calls tools through the gateway, a compose service, and the strict backend
   accepting the gateway's tokens.
3. **Evidence:** the `authenticated` level, coverage, tool checks over receipts, the
   receipt-to-trace match, the policy settings, and receipts on the execution page in the
   console.
4. **Production:** monitors and findings over receipts, the gateway list with key rotation in
   the console, and alerts on chain gaps.

## Rejected

- **A proxy hosted by the platform.** It would put the control plane in the path of every
  production tool call: added latency, an outage that stops tools, and tool data leaving the
  operator's network. ADR-0015's reasoning still holds for the platform itself.
- **HMAC receipts.** Whoever verifies them can also forge them. The capability tokens can use
  HMAC because the issuer and the verifier are the same trust domain; receipts are verified by
  a different party.
- **Receipts signed by the agent's SDK.** The agent would hold the key, so the receipt would
  be as `self_reported` as its spans.
- **A service mesh or eBPF capture.** It sees connections, not tool semantics, approvals or
  policy decisions, and it is heavy to require of every operator.
- **A public transparency log (Sigstore Rekor) for receipts.** It would let a third party
  check the chain without trusting the platform's database. It is worth adding later for
  external audits, but it is not needed for the trust levels here.

## Consequences

- Evidence about tool calls can reach `authenticated` without each backend logging requests,
  and a misreported trace becomes a failed check instead of a silent gap.
- Operators run one more service in the path of their tools. A gateway outage stops those
  tools, by design.
- The strength of `tool_not_called` still depends on the upstream refusing calls without the
  gateway's token. The platform can record that as the operator's declaration, but cannot
  check it.
- A compromised gateway can sign false receipts until its key is revoked. Rotation,
  revocation and the chain limit the damage, but do not prevent it. The threat model gains
  entries for gateway key compromise, receipt withholding (a gap in the chain) and replay
  (`receipt_id` is unique, `seq` is ordered).
- ADR-0015 ("the platform does not enforce anything at runtime") still holds for the
  platform. The gateway does the enforcing, run by the operator, with the platform's policy
  and verification. ADR-0018's missing `authenticated` level is defined here.
