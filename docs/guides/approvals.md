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
| `GET /approvals/pace?days=` | viewer+ | [how requests are decided](#can-it-have-been-read), 1–365 days (30) |
| `GET /approvals?state=` | viewer+ | with counts per state; `REQUESTED` excludes expired requests |
| `POST /approvals/{id}/decide` | reviewer/admin | `{decision: approve|reject, comment}`; a rejection needs a comment; **the requester cannot decide its own request**. Takes a console session or a [full key](../adr/0043-a-key-does-not-sign.md) |
| `POST /approvals/{id}/cancel` | requester or admin | |
| `POST /approvals/{id}/consume` | engineer+ | body: the same binding fields plus `consumed_ref`; row-locked, single use |

Audit actions: `approval.requested`, `.approved`, `.rejected`, `.cancelled`, `.expired`,
`.consumed`, `.consume_rejected` (with code and presented digest). UI: **Approvals** (inbox
by state, decide/cancel, audit history per request). To decide a request the admin created,
sign out and sign in as the reviewer (in development: **Use an API key instead** with
`AGENTREL_BOOTSTRAP_REVIEWER_KEY`).

## Can it have been read?

An approval by somebody who did not look protects nothing. **Approvals → How they are decided** shows, per action and per person, how many requests were
decided, how many rejected, the typical time, and how many came **too fast to read** ([ADR-0060](../adr/0060-can-it-have-been-read.md)).

- The time is the most the person can have had: since their decision before it, or since the request came in. Nobody is watched while they read.
- It is too fast when it is less than 200 ms for each word that was not in the request they decided just before.
- An admin sees everybody. The others see the actions and their own row.
- At least ten such approvals of one agent within a day, and at least half of them, open the finding `approved_unread`. It counts approvals that name an `agent`.

It is a reason to ask, not a verdict: who reads several first and then decides them looks the same. When an action is never rejected and always decided fast, the rule often asks about too much. Let it ask about less
(`when_any`, a higher amount), or limit it with a [total](guardrails.md#how-much-in-a-day) instead.

Write the request for the person who reads it. `params` are shown first and in full, `reason` below them as "Why a person is asked".

## In the demo

The demo backend keeps sandboxed approvals with the same library
(`agentrel_guardrails.approvals`). Each approval is bound to the order owner, tenant, sandbox
(the execution) and `{order_id, amount, currency}`. In strict mode a refund above the
threshold consumes its approval once. Evaluator `approval_binding` checks every new refund
against the approvals in the state snapshot. Approvals are system-of-record facts, not what
the agent claims.
