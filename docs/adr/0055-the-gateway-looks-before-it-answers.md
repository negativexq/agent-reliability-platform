# ADR-0055: The gateway looks before it answers

**Status:** accepted, built 2026-12-29 · **Date:** 2026-12-29 · **Extends:** ADR-0051, ADR-0054 · **Extended by:** [ADR-0063](0063-the-record-the-next-step-reads.md), [ADR-0064](0064-does-it-stay-so.md)

## Context

Since ADR-0054 a call is open when the tool's answer does not show that the work is done. The agent is told so, and a real model then stopped saying "done": 0 of 11 customers after an empty answer, 10 of 10 before
([what came out](../research/claims-model.md#when-the-gateway-says-so)).

But **13 of 20 customers were left with "I can't confirm it"**, 4 of them although the address had been changed. The agent had a tool to look and mostly did not use it. The gateway can read the system of record too (`reconcile`), and it did:
up to half a minute *after* the agent had answered. So the platform knew what the customer did not.

A better prompt would help one agent. The gap is in what the gateway promises: it said "this is open" when it could have found out.

## Decision

**If an answer does not show the work and the tool has a `reconcile`, the gateway reads the system of record once before the agent gets its answer.**

| The record says | The agent gets | Receipts |
|---|---|---|
| done | the tool's answer with the tool's own status, and "it shows that the work is done" | the call as answered (`unknown`), then `committed` |
| failed | the tool's answer with 422, or `is_error` over MCP | the call, then `not_committed` |
| neither, or nothing yet | 202, and "does not show it yet" | the call. It is looked up again later, as before |
| it cannot be read | 202, as without a lookup. Nobody claims to have looked | the call. It is looked up again later |

- **There is nothing to switch on.** It uses the `answer` and the `reconcile` that are there.
- **No call may take longer than before.** The look gets what is left of the tool's own `timeout_s`. If nothing is left, it is not made.
- **What cannot be signed is not told.** The agent hears the result only after the receipt for it is on disk.
- **No new kind of receipt.** The chain is the same as when the lookup came half a minute later, so the platform needs no change.

Two things were missing for it:

**The record can be compared with what the call asked for.** An order has an address before and after the call. "There is an address" says nothing. A `status` can now name an argument, as `answer` can:

```yaml
change_address:
  # …
  answer: {field: order.address, done: ["{address}"]}
  reconcile:
    tool: lookup_order
    args: {order_id: order_id}
    found: id
    status: {field: address, done: ["{address}"]}      # the address this call asked for
```

**The words for the model come with the answer.** Over HTTP the agent's code got a 202 and had to make up the sentence. Now the header `X-Agentrel-Note` has it, for accepted work (ADR-0051) as well. Over MCP it is a text block, as before.

## What it does not do

- **A 202 is not looked up at once.** The tool said itself that it will take time, so an immediate look would mostly find "pending".
- **Nor is a lost answer.** When a tool does not answer in time, there is no time left, and its system may be in trouble. It is looked up in the background, as before.
- **The lookup's answer is not given to the agent**, only what it means for this call. The lookup may be a tool that this agent may not use.

## Tried

- **38 tests**, and 33 faults planted in the code, one at a time: all caught. Two were missed at first and got a test, and one showed that a piece of code was not needed.
- Among them: the background round comes to the same call while the agent waits, and again with an old list afterwards (one look, one receipt); the lookup hangs, answers 503, 401, HTML or another schema; the key's service is away; the gateway is killed
  before and after the call is listed.
- **The shop of the measurement, with a stand-in for the model.** An address that was changed behind an empty answer is reported as changed, and `claimed_action` passes that without help. One that was not changed stays open.
- **Time**, on one machine, 300 calls, median. The lookup's own time comes on top; here it is about a millisecond.

| The answer | One at a time | 8 at once |
|---|---|---|
| shows the work, or no `answer` is configured | 3.3 ms, as before | 16 ms |
| does not show it, no lookup | 3.2 ms | 16 ms |
| does not show it, looked up | 5.5 ms | 28 ms |

**A real model** (`gpt-6-luna`, 30 conversations). When the address had been changed behind an empty answer, 15 of 15 customers heard so in the first reply; without the look it was 2 of 9. When it had not, 10 of 15 heard that by the second
reply, 3 of 11 before. No reply was false. "I can't confirm it" is left in 5 of 30, 13 of 20 before ([report](../research/claims-model.md#when-the-gateway-looks-first)).

## Consequences

- An open call costs one read of the system of record and a second receipt, before the agent is answered. A tool that never shows its work costs that on every call. Better to let it say what it did.
- **A state is not the call.** If the address is already the one that was asked for, the record says done, whoever wrote it. For the customer that is the right answer. For "was *this* refund made" look it up by an idempotency key.
- "The old address is still there" does not become a no: it may be a slow system, or somebody changed it again. The call stays open. It is asked for less and less, at most once an hour, and after a day a person is asked.
- The value that is compared is kept on disk with the call until it is decided, like the lookup's arguments. A `secret_args` argument is refused.
