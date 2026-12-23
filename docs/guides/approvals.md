# Business approvals

Human approval of a specific agent action, for example a refund above a threshold. This is
separate from evaluation review (Review Queue) and release reviews.

## Lifecycle

```
REQUESTED ──approve──▶ APPROVED ──consume──▶ CONSUMED
    │  └─reject──▶ REJECTED        │
    └─cancel──▶ CANCELLED          └─(expires_at passed)──▶ EXPIRED
```

An approval is bound to **actor, tenant, execution, action and exact parameters**:

```
binding_digest = "sha256:" + sha256(canonical_json({actor, tenant, execution, action, params}))
```

Consumption recomputes the digest from what the agent is about to execute. The following are
refused and audited:

| Code | Cause |
|---|---|
| `binding_mismatch` | any changed parameter, another execution or another actor |
| `already_consumed` | replay |
| `expired` | past `expires_at` |
| `not_approved` | still requested, rejected or cancelled |

## API

| Endpoint | Role | Notes |
|---|---|---|
| `POST /approvals` | engineer+ | body: action, actor, tenant, execution, params, reason, ttl_seconds (30 s–7 d), agent; the server computes the digest |
| `GET /approvals?state=` | viewer+ | with counts per state; `REQUESTED` excludes expired requests |
| `POST /approvals/{id}/decide` | reviewer/admin | `{decision: approve|reject, comment}`; a rejection needs a comment; **the requester cannot decide its own request**. Takes a console session or a [full key](../adr/0043-a-key-does-not-sign.md) |
| `POST /approvals/{id}/cancel` | requester or admin | |
| `POST /approvals/{id}/consume` | engineer+ | body: the same binding fields plus `consumed_ref`; row-locked, single use |

Audit actions: `approval.requested`, `.approved`, `.rejected`, `.cancelled`, `.expired`,
`.consumed`, `.consume_rejected` (with code and presented digest). UI: **Approvals** (inbox
by state, decide/cancel, audit history per request). To decide a request the admin created,
sign out and sign in as the reviewer (in development: **Use an API key instead** with
`AGENTREL_BOOTSTRAP_REVIEWER_KEY`).

## In the demo

The demo backend keeps sandboxed approvals with the same library
(`agentrel_guardrails.approvals`). Each approval is bound to the order owner, tenant, sandbox
(the execution) and `{order_id, amount, currency}`. In strict mode a refund above the
threshold consumes its approval once. Evaluator `approval_binding` checks every new refund
against the approvals in the state snapshot. Approvals are system-of-record facts, not what
the agent claims.
