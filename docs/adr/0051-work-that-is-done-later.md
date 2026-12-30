# ADR-0051: Work that was accepted and is done later

**Status:** accepted, built 2026-12-28 · **Date:** 2026-12-28 · **Extends:** ADR-0021

## Context

A bank answers "accepted, we will pay it out" and pays, or does not pay, some hours later. HTTP has a status for it:
202 says that a request was taken and that nothing is known about how it ends
([MDN](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Status/202)). Payment APIs say the same with 200 and
a state such as `pending`, and a refund can still
[fail after that](https://docs.stripe.com/refunds). MCP tools have no status codes, only their result.

The gateway took such an answer for the end. It signed "202", asked nobody again, and every check read the call as
completed. An agent that says "your refund was paid" passed, also when the bank refused the refund an hour later. People who
[write about agents with slow tools](https://tianpan.co/blog/2026-06-02-the-async-tool-call-your-agent-fired-and-forgot) name
this as a common mistake: that a job was taken is read as the job being done.

The purpose is that the record says what happened to the money, and not only what was promised.

## Decision

**An accepted call is an open one.** The gateway already looks up calls whose answer was lost and signs what became of them.
An accepted call goes the same way: it is signed with `upstream.unknown: true` and the `status` that came, listed, and looked up
until the system of record names a final state. No new receipt field and no migration.

It applies to a tool whose `reconcile` has a `status` (the final states), when

- it answers with 202, or
- its answer does not say `done` where the tool's `answer` says to look. For APIs that answer 200, and for MCP tools. (First built as `reconcile.answer`; since
  [ADR-0054](0054-a-tools-answer-shows-that-the-work-is-done.md) it belongs to the tool and also works without a lookup.)

**By the number the tool gave the work** (`args_from_answer`, added the same day). Many tools take no key of the caller. They answer "accepted, your job is
J1000" and can be asked by that number only. It is in the answer (`job.id`), or at the end of an address in a header, as with
[Azure Maps](https://learn.microsoft.com/en-us/azure/azure-maps/creator-long-running-operation-v2) (`header:operation-location`).

- **The gateway never goes to an address from an answer.** Whoever writes the answer would choose where the gateway sends its credentials. It takes the id out of the
  address, where the path of the configured lookup has it, and asks the configured lookup. An address with another path gives no id.
- Without a usable number (missing, empty, several, not text) nothing is looked up. The call stays open and the log says why.
- **A lost answer had the number in it.** Then only a person can find out. If the tool also takes a key of yours, use `args`: that works in both cases.
- A lookup is refused at the start when its route does not pass on what it is given. Such a query would find what others did.

**What does not decide.** A state nobody named, a lookup that fails, and *an empty lookup*. After a lost answer "nothing there" means
that the call never arrived. After an accepted one it can be a slow queue, or a job that was deleted, so it stays open and a person is asked.

**Asked less often with time.** A call is looked up again after a tenth of its age, at most an hour, and four at a time.
A refund that takes a day is asked for 65 times, not 2,880.

**What the checks read** (`tool_called` 1.5.0, `tool_order` 2.3.0, `claimed_action`, `trace_receipt_match` 1.10.0):

| The system of record says | The call | `trace_receipt_match` |
|---|---|---|
| nothing yet | not decided | not decided |
| done | completed | passes |
| failed | failed | passes: the agent and the gateway saw the same answer |

`tool_order` stays undecided when the first step was only accepted: the receipt says that it was done, not when.
A production monitor checks the trace again when the receipt comes.

**A person is asked after a day** (`AGENTREL_ACCEPTED_CALL_GRACE_S`), not after the 15 minutes of a lost answer.

**A repeated call** with the same key hears `already_done` only when the work is done, otherwise that it may have been carried out.

## Tried

With real gateway processes and a small bank that pays three seconds later:

| | before | now |
|---|---|---|
| paid later | never followed | took effect |
| refused later | never followed | no effect |
| still going on | never followed | open |

Then the awkward cases, taken from the guides of [Azure](https://learn.microsoft.com/azure/architecture/patterns/async-request-reply),
[Stripe](https://docs.stripe.com/refunds) and [Google](https://google.aip.dev/151), five times each:

| What the bank does | Signed | Right |
|---|---|---|
| The record shows up only after 4 s | took effect | 5 of 5 |
| The lookup is down (503), says "slow down" (429) or sends a web page for 3 s | took effect | 15 of 15 |
| A state nobody named, then done | took effect | 5 of 5 |
| A state nobody named, for good | left open | 5 of 5 |
| The record is deleted before the end | left open | 5 of 5 |
| The agent sends it twice while it is pending | took effect, for both calls | 5 of 5 |
| It fails, the agent sends it again, it is done | no effect, then took effect | 5 of 5 |
| It is done and taken back later | took effect | 5 of 5, see below |

- **By the number from the answer**, 10 kinds of answers, five times each, with the gateway killed while all were open: 50 of 50 right. In the body, in a header with a full or
  a short address, done, failed, or a redirect at the end; and left open where there was no number, an address of another path, a path instead of a number, or a lost answer.
- **Killed** with 20 calls open: all 20 decided right after the restart. Killed four times with calls in flight: 160 sent, 90 at the
  bank, each of those signed, none wrong.
- **A real MCP server** (streamable HTTP) that says its state in its result, structured or as text, with the gateway killed in
  between: 35 of 35 calls right.
- **Two copies of the gateway** that share their sessions: a call taken by one and repeated at the other is one refund, and both
  receipts got the right outcome. The open calls of a copy that was killed waited until it was back.
- **Approved by a person first**, or the **vault for signing away** in the middle of the call: followed like the others.
- **From end to end**, with the platform and a monitor: when the bank refused, "your refund has been paid" was reported as untrue
  as soon as the outcome arrived, within 5 s of the call.
- **Cost:** the middle call takes 4.2 ms instead of 4.0; the slowest 5% took 12 to 16 ms while open calls were
  looked up every second, 6 to 7 ms before. Eight lookups at a time were done no sooner than four, and other calls waited longer.
- **Platform:** the search for overdue calls among 200,000 followed ones takes 0.5 s, every five minutes.

On the way five faults were found and fixed:

- A lookup by a missing or empty key left the key out and could find *somebody else's* refund. Such a call is not looked up now.
- Until the outcome was known, `tool_called`, `tool_order` and `claimed_action` took the agent's word.
- One damaged file in the list of open calls stopped every lookup. It is named in the log now.
- A clock that was set back stopped lookups until it had caught up.
- With a very fast bank the outcome could be signed before the call it belongs to. A call is looked up only once its receipt is signed.

## Consequences

- Each copy of a gateway follows the calls it sent itself. If one is gone for good, start another with its `spool_dir`; until then a
  person is asked after a day.
- **A model sees the answer's text and not its status code.** When only the 202 said it, a real model told the customer "I've refunded" in 10 of
  10 conversations; with `pending` in the text in 0 of 10 ([measured](../research/accepted-work-model.md)). So the gateway adds a sentence to such an
  answer over MCP, where the code would be lost. With it: 0 of 18. Over HTTP the agent's code gets the 202 and has to pass it on.
- A tool that answers 202 and has no `status` in its `reconcile` is not followed. The gateway names it once in its log.
- **What is final stays final.** A refund that the bank takes back days later is not seen: the gateway does not look again.
- A status page that says "done" only with its status code (202 until then, or a redirect to the result) is read with `status_code`. The operator names the codes. Those
  that say nothing about the work (401, 404, 429, 5xx) cannot be named. The page's text is then not read, and a large result does not have to fit.
- A repeated call to a tool that is asked by its number hears "may have been carried out", also once the work is done: before its answer there is no number to ask by.
- [Tasks of MCP](https://modelcontextprotocol.io/extensions/tasks) were not followed. They are since [ADR-0069](0069-a-tool-that-asks-and-a-tool-that-takes-long.md).
- An evaluation run waits 10 seconds for the outcome, like for every receipt. Work that takes longer leaves its result inconclusive.
- `claimed_action` passes once the work is done, also when the agent said so too early: nobody knows the moment it was done.
