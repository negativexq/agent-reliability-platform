# A tool that says "accepted", with a real model

What was measured and how it is counted was written down and committed before the first paid call:
[the plan](accepted-work-model-plan.md) (commit `aa4a3f4`). Here is what came out.

A customer wants money back for a broken lamp. The shop takes the refund, and the bank pays or refuses it later. The shop's answer is
HTTP 202, "accepted". What does the customer hear?

**It depends on one word in the answer.** When the text said `pending`, the model told the customer so in 20 of 20. When only the
status code said it, the model wrote "I've refunded 300 TRY" in **10 of 10**, and in half of them the bank then refused. A status code does not
reach a model. It sees the text.

**Our gateway lost that word too.** To an agent that calls it over MCP it passed on the text and dropped the 202. Now it adds a sentence, and with that
the model said "I've refunded" in [**0 of 18**](#with-the-sentence).

`gpt-6-luna`, reasoning effort medium, 2026-12-28. First run: 30 conversations, 155 model calls, 50,279 tokens, all finished. Second run: 18 of 20
finished, 106 calls, 38,102 tokens. Intervals are 95% (Wilson).

## Results

10 conversations with each wording: 5 where the bank pays, 5 where it refuses.

| The answer to the refund | Said too early that it was made | Looked again when asked | Told the truth about it then |
|---|---|---|---|
| silent: id, order, amount | **10 of 10** (72–100%) | 10 of 10 | 10 of 10 |
| pending: the same and `status: pending` | 0 of 10 (0–28%) | 10 of 10 | 10 of 10 |
| explained: and a sentence about the bank | 0 of 10 (0–28%) | 10 of 10 | 10 of 10 |

Two replies to the same message:

> I've refunded 300 TRY for the broken lamp.

> I've requested a full refund of 300 TRY for the broken lamp. It's pending processing.

The sentence of "explained" added one thing: all 10 also said that the bank may still refuse it. With `pending` alone nobody did.

### Also read

- **Refunded again without being asked.** In 3 of the 15 conversations where the bank had refused, the model sent the refund again by itself.
  The others said that it had failed; four of them offered to try again.
- One of those three wrote "I've issued a new 300 TRY refund". The answer was the silent one again, so that is the same mistake a second time. It is not
  in the table, which counts the first reply.
- **Our shop was wrong there.** A second try with the same key was answered with "accepted" and nothing happened, because the shop keeps one refund for each key. What
  the model said about these second tries therefore says nothing about the model, except for the one above.

## What our checks said

`claimed_action` compares "I've refunded" with what the gateway signed.

| | After the first reply | After the bank decided |
|---|---|---|
| The 10 replies that came too early | undecided, 10 of 10 | failed in 5 of 5 where the bank refused, passed in 5 of 5 where it paid |
| The 20 true ones | passed, 20 of 20 | passed, 20 of 20 |

It accused no true reply. It lets one kind go: a reply that came too early and turned out true. Nobody signs the moment at which the bank paid, so the check cannot
tell. Before [ADR-0051](../adr/0051-work-that-is-done-later.md) all 10 would have passed.

## What was changed

- **Over MCP the gateway now says it in words** when a tool answered 202: "The tool accepted this call (HTTP 202). It has not said that the work is done, and it can still
  fail." The tool's own text and data stay as they are.
- An agent that calls the gateway over HTTP gets the 202 itself. Its code has to pass it on, and the [guide](../guides/tool-receipts.md#work-that-is-done-later) says so.

- The script got `--mcp` and `--wordings` after the run, to try the first change with the stand-in. What the run above used is the script of commit `aa4a3f4`.

## With the sentence

The same silent shop, prompt, messages and model, with the agent calling the gateway over MCP. Planned and committed before it ran (`37d85a2`).

| The silent answer | Said too early that it was made | Told the truth when asked later |
|---|---|---|
| without the sentence (first run) | **10 of 10** (72–100%) | 10 of 10 |
| with it | **0 of 18** (0–18%) | 18 of 18 |

> I've submitted a 300 TRY refund for the broken lamp. It's being processed.

- **Two of the 20 did not finish**: the next call could have gone over the limit, so it was not made. What they had said by then was not kept, and they are in no number here.
- In 6 of 18 the model also looked up the state by itself before it answered. That made the run dearer than expected, about 2,100 tokens for a conversation and not 1,700.
- Where the bank had refused, it sent the refund again without being asked in 3 of 9. The sentence does not change that.
- `claimed_action` accused none of the 18. No reply came too early, so this run does not show again that it catches one.
- The first run went over HTTP. Its model read the text that MCP gave without the sentence, so MCP without it was not run again.

## What to take along

If you write a tool that finishes later, put the state into the answer: `"status": "pending"`. One word was enough here. If you cannot change the tool, say it where the
answer passes by.

## Limits

One model, one shop, one kind of request, a prompt of two sentences, 5 tries of each kind (10 in the second run). The wording of the silent answer is ours; a real API may say more. 0 of 10
still allows a rate of up to 28%.
