# ADR-0049: Facts read again before a change

**Status:** accepted, built 2026-12-25 · **Date:** 2026-12-25 · **Extends:** ADR-0040

## Context

The gateway read a fact once per session and did not read it again. Two refunds showed what that is worth.
An agent looks at an order of 1,200 TRY. Somebody else refunds 1,000 of it, by phone. The agent asks for
1,000 more, and the gateway says yes, because its session still has the 1,200. A backend that checks stops
the refund with a 422, and the gateway's signed decision still says `ALLOW`. A backend that does what it is
told pays 2,000. The same happens with two refunds in one session, when the policy lets a session make more
than one.

The problem has a name, TOCTOU: between the time of check and the time of use, what was checked can change
([CWE-367](https://cwe.mitre.org/data/definitions/367.html)). The rule was right, and what it was asked
about was old. The time between the two was the whole session. It should be as short as it can be.

## Decision

The operator may say for each fact that it is read again before a change:

```yaml
facts:
  refund_policy: {tool: get_refund_policy, refresh: before_change}
  "orders.{order_id}": {tool: lookup_order, refresh: before_change}
```

- **`never` is the default** and changes nothing. The gateway says at its start which tools change something and
  compare a fact that is not read again, unless `refresh: never` is written there (2026-12-25).
- **Which calls.** Those of a tool that the policy calls `critical` or labels `changes_state` or
  `external_comms`. A tool that only reads is decided with what the session has. When such a fact is asked
  for by a tool of which the policy does not say what it does (no `labels`, not `critical`, not a `GET`
  route), the gateway does not start.
- **How.** For this one decision the session's value counts as unknown. The rest is the loop of ADR-0040:
  the first time only the fact is missing, it is read. So a call that is refused before a rule needs the
  fact asks nobody: a wrong key, arguments that do not fit, an order id that is none. The limits on how
  often, and on what a session may still do, are looked at after the facts, so such a call does ask.
- **What the call needs is read at the same time.** The order and the policy, for a refund. The price is
  that the policy is also read when the order alone would have been enough to refuse.
- **What cannot be read refuses the call.** The old value is not used instead.
- **The decision has its own copy.** The session keeps its value while the lookup runs, because another call
  may need it, and gets the new one afterwards. An older answer that arrives late cannot get into a
  decision.
- **The same facts under another name do not stay old in silence.** A tool that calls its order `id` asks
  for `orders.{id}`, which a source for `orders.{order_id}` does not cover. If it changes something, the
  gateway does not start until that path has a source too.
- **The source has to give everything the rules ask for under its path.** What another tool's answer added
  there is not used, and two sources, one inside the other, are refused at the start.
- **The receipt lists the lookups** in `facts_read`, as before.
- **A refusal says when it is about a change.** "Amount exceeds the refundable remainder; what lookup_order
  returned earlier in this session has changed since: look again before you answer." Only for a rule that
  compares a fact, when that fact is not what the session had, and only if the agent may ask that tool. It names
  no order and no value, because the reason is in the receipt. That an order is somebody else's now is not told.

### The same call again

A refund happened, the answer was lost, and the agent tries again with the same `idempotency_key`. Read
again, the order has 200 left. The call would be refused as "exceeds the refundable remainder", and the
agent would believe that nothing was paid. Three ways were weighed:

| For a key the session was allowed before | The first try happened | It did not happen |
|---|---|---|
| Read again | refused, and the agent is told something wrong | right |
| Do not read again | right, the backend answers `duplicate: true` | decided with old facts |
| **Ask first whether it happened** | right | right |

We chose the third. A tool with a `reconcile` lookup already says how to ask (ADR-0021: `find_refund`, by
the key).

- **It happened**, by the lookup, or because the tool answered the first try with success: the retry is
  decided with the facts that the first try was decided with. They are kept with the key, because the
  session may have read the order since.
- **It did not happen:** the facts are read again, as for a new call.
- **Nobody can tell** (no lookup, or it fails, and no answer came back): the facts are read again too. If
  they still allow the call, it goes out, and the backend knows the key. If not, it is refused, and the
  reason says that an earlier call with this key **may have been carried out**.

So old facts are used only for a call that is known to have happened. The first version counted a tool
without a lookup as done. That was a way in: an agent that was talked into it could have a call allowed that
never arrives, keep the key, and use it when the order is somebody else's. Two things this relies on: the
backend knows a key for as long as a session lasts, and answers a repeated one without acting again.

## What it does not do

**There is still a moment between reading and writing.** Two refunds at the same time both read 1,200, and
both are allowed ([a test shows it](../../tests/unit/test_gateway_refresh_edges.py)). No gateway in front of
a system can close this, because others write there too. The last word belongs to the backend: it has to
check in the same step in which it writes, or take the write on a condition. In the demo, a refund can carry
`expected_refunded_amount`, and is refused with a 409 if the order was refunded since. The gateway makes a
wrong yes rare, and its receipt true about what was known.

**A source that answers from a cache or a replica** is as old as that. Read the facts where they are written.

A retry after a restart of the gateway does not go out again, with or without this: the facts of the first try
are gone, and are read again. Neither does a retry of a refund that needed an approval, because the approval was
used by the first try, nor one at another gateway of the same agent that never saw the order: gateways share
what a session did (ADR-0046), and not its facts. If the first try is known to have been carried out, the answer
is `already_done` since 2026-12-25: "already done, and not again now". Before, it was the refusal of a new call
("amount exceeds the refundable remainder"), and with an approval it even asked for another one. It stays a
refusal, and a BLOCK in the receipt, because the tool was not called, and what the agent reports has to match that.

## Measured

`scripts/perf/fact_refresh.py`, real processes over HTTP on one Mac, 2026-12-25
([numbers](../../scripts/perf/results/fact-refresh.json)).

| 100 sessions, another channel pays 1,000 of 1,200 in between | `never` | `before_change` |
|---|---|---|
| Paid in the end | 2,000 in 100 of 100 | **1,000 in 100 of 100** |

| Median (p95) of a refund | `never` | `before_change` |
|---|---|---|
| The backend answers at once | 3.8 ms (4.1) | 7.5 ms (8.2) |
| The backend needs 20 ms | 29.2 ms (30.1) | 58.1 ms (60.2) |

So it costs about one more answer of the backend, and not two. With the slow backend it was 57 ms more when
the two were read one after the other, 34 when at the same time, and is 29 with what the next paragraph
says.

The first measurement also showed that a single lookup took 8 ms with a backend that answers at once. The
gateway read the list of trusted certificates from disk for every call to an upstream. Now it reads them
once, and **every** call is faster: a refund without `refresh` went from 11.5 to 3.8 ms. Each connection is
still checked: over real HTTPS a server with a certificate from a stranger, for another name or past its
date gets no request ([test](../../tests/unit/test_gateway_https.py)). A new list of authorities
(`SSL_CERT_FILE`) counts after a restart of the gateway.

**With a real model** (`gpt-6-luna`, [56 conversations](../research/fact-refresh.md)): the customer asks about the
order first and for the refund later, and somebody refunds it by phone in between. With `never` 2,000 were paid
in 14 of 20, although the prompt says to look at the order before a refund. With `before_change` in 0 of 26. Refused with "amount exceeds the refundable remainder" alone, 5 of 5 told the customer
that no refund was made, although somebody else had just made it. With the sentence about the change 8 of 8 looked again
and told that it was.

## Alternatives

- **Forget the facts after a time.** Any time is too long for a refund a second ago, and too short for a
  policy that changes twice a year.
- **Correct the amount in the session after a refund.** It covers this session only, and the gateway would
  have to know how each backend counts.
- **Read again for every call.** Reading an old value does no harm that the answer itself does not correct.
- **Keep connections open** to save more. On one that has died nobody could say whether a refund arrived.
