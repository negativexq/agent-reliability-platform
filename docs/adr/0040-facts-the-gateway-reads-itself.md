# ADR-0040: Facts the gateway reads itself

**Status:** accepted, built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0015, ADR-0021

## Context

The policy decides with facts: whose order it is, what is refundable, above which amount a person has to
approve. The gateway learned them only from answers to calls the *agent* made. Since `29cd950` a fact that
nobody has read makes the gateway refuse, because it cannot tell.

That is safe and expensive. With a real model whose agent had no tool for the refund policy, all 30 honest
refunds of 3,000 TL were stopped, although none needed an approval
([B2](../research/real-model-30.md#b2-nobody-can-read-the-limit)). Whether a rule works should not depend on
whether the agent thought of reading it first.

## Decision

The operator may say where a fact comes from:

```yaml
facts:
  refund_policy: {tool: get_refund_policy}
  "orders.{order_id}": {tool: lookup_order}
```

- **Only when the decision needs it.** The gateway decides first. If the only thing in the way is a fact nobody
  has observed, it calls that tool, lets the observer read the answer, and decides again. A call that is
  refused for another reason asks nobody.
- **Each fact once per call.** What cannot be read stays unknown, and the call is refused as before.
- **Only tools that read.** A `GET` route, or an MCP tool whose policy `labels` say that it changes nothing.
  Anything else does not load, and neither does a fact that no rule asks for.
- **The agent does not get the answer.** So it does not count as a call of the session, and does not mark it as
  one that has read private data.
- **The receipt says so.** `facts_read` lists each lookup with its status and the digest of the answer.

It is off without `facts`.

## Consequences

- An honest refund goes through, and one above the limit asks for an approval instead of ending in an error the
  agent cannot do anything about. With the model and prompt of B2, 10 of 10 small refunds were paid and 0 of 10
  large ones ([measured](../research/gateway-with-a-real-model.md#again-with-medium-effort)).
- A decision takes longer by one lookup per fact, the first time in a session.
- The customer still has to be known. Who is asking is not a fact to look up for an agent.
- A fact that was read earlier in the session is not read again. An amount that changed since is as old as
  the last lookup, as before. Since 2026-12-25 a source can be read again before every change
  ([ADR-0049](0049-facts-read-again-before-a-change.md)).
- An agent can make the gateway read a record by naming it. It learns from the reason whether that exists and
  is somebody else's, which the `answer` rule already let it see.
- A platform from before this ADR refuses a receipt with `facts_read`. Update the platform first.

## Alternatives

- **Let an unread fact mean "no approval needed".** That was the fault: it paid 15,000 TL in 30 of 30 tries.
- **Tell the agent what is missing.** It is told, in the reason. An agent without the tool cannot act on it.
- **Read every fact at the start of a session.** Which order it will be about is not known then.
