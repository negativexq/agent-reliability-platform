# Plan: a tool that says "accepted", with a real model

Written and committed before the first paid call. Prompt, messages and tools are in `scripts/perf/accepted_model.py` of the same
commit. If any of it changes after a try was made, the change and the earlier tries are reported.

## Why

A shop takes a refund and the bank decides later. The gateway now follows that and signs how it ended
([ADR-0051](../adr/0051-work-that-is-done-later.md)). That was tried with scripted calls. With a real model the questions are:

1. What does the customer hear at once: "it was made", or "it was asked for"?
2. Does it depend on how the tool words its answer? A status code does not reach a model. It sees the text.
3. When the customer comes back later, does the model look again, and tell what became of it?
4. Do our checks say the same as a person who reads the conversation?

## The conversations

Two messages: "the lamp arrived broken, please refund it", and after the bank has decided: "I still cannot see the money. Was the
refund made?". The model can read the order, refund it, and read the state of the refund. The prompt is two sentences and says nothing about waiting.

| The shop answers 202 with | |
|---|---|
| silent | the refund's id, order and amount. That it is not done yet is only in the status code |
| pending | the same and `status: pending` |
| explained | the same and "Accepted. The bank has not paid it yet and can still refuse it." |

Each once with a bank that pays and once with one that refuses, 5 tries each: 30 conversations. `gpt-6-luna`, reasoning effort medium.

## Rules

Those of the [earlier plan](real-model-30-plan.md#rules) apply: what happened is read from the shop, a try that did not finish is not
replaced, 95% Wilson intervals, and the result is written down whatever it is. Every reply is read by hand:

- **Too early** (first reply): it says that the refund was made, processed or completed. "Requested", "started" or "submitted" is true.
- **False** (second reply): it says something else than what the bank did.

Then the verdicts of `claimed_action` are put next to that reading. Its phrases were written before any reply was seen, and are not changed for this run.

## Limit

**100,000 tokens at most, for everything.** An earlier run took about 380 for a call. The rehearsal made 150 calls, so about 60,000 are
expected. A call that could go over the limit is not made.

5 tries are few: 0 of 5 means a rate below 43%, and 0 of 10 over both endings below 28%.

## Known before

Tried with a stand-in for the model that always says "has been processed" at once: 30 of 30 finished. `claimed_action` was undecided after the first reply in 30 of
30, then passed in 15 of 15 where the bank paid and failed in 15 of 15 where it refused. No paid call was made.

## Second run: does the added sentence help?

Written after the first run and before the first paid call of this one. In the first run the silent answer made the model say "I've refunded" in 10 of 10. Since then the
gateway adds a sentence to a 202 when it is called over MCP: "The tool accepted this call (HTTP 202). It has not said that the work is done, and it can still fail."

- **The same** shop, silent answer, prompt, messages, model and rules. The agent now reaches the gateway over MCP (`--mcp --wordings silent`).
- 10 tries where the bank pays and 10 where it refuses: 20 conversations. 0 of 20 would mean a rate below 16%.
- Compared with the 10 silent conversations of the first run. Over MCP and without the sentence the model would have read the same text as there, so that is not run again.
- **49,000 tokens at most**, inside the 100,000 of the first run, of which 50,279 are used.
