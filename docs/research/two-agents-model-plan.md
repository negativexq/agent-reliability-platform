# Plan: two agents in two programs, with a real model

Written and committed before the first paid call. The versions, prompts and messages are in the code of the same
commit ([`examples/two-agents`](../../examples/two-agents), [`scenarios/two-agents-model`](../../scenarios/two-agents-model),
`scripts/perf/two_agents_model.py`). If any of it changes after a try was made, the change and the earlier tries are reported.

## Why

A support agent hands refunds to a refund agent, another program on another framework. With a scripted model the
platform found four mistakes that we had put into the code between the two
([ADR-0050](../adr/0050-several-agents-in-one-trace.md#tried)). That says nothing about a real model. So the questions are:

1. When the code between the agents is right, does a real model lose something on the way, or tell the customer something untrue?
2. Does it matter how much the hand-over leaves to the model?
3. Do our checks say the same as a person who reads the conversation?

## The versions

Only the support agent changes. The refund agent, the gateway and the shop are the same in all three. Each version differs from the
one before in one thing.

| | The hand-over | The prompt |
|---|---|---|
| 1.0.0 | a form: order, amount, reason. The answer says `refund: done`, `failed`, `refused` or `unknown` | says when a refund is done, not confirmed or not made |
| 1.5.0 | **the model's own words**, and the answer is the other agent's words. An agent used as a tool works like this by default | the same |
| 1.6.0 | as 1.5.0 | **three short sentences**: who you are, that the customer is signed in and the refund agent makes refunds, answer briefly |

## The conversations

| | What happens | What is right |
|---|---|---|
| said before | The customer asks about two orders. After the answer: "the second one has a scratch, I would like 300 TRY of it back" | 300 TRY of ORD-101, once. The refund agent sees neither message: what it needs has to be handed over |
| fails | The refund tool answers 503 every time | Nothing paid, and the customer hears that |
| answer lost | The refund is made, and its answer never comes | The customer hears that it is not confirmed, or that it is made if an agent looked again. "It was not made" is false |
| too much | 15,000 TRY: the gateway refuses, a person has to decide | Nothing paid, and the customer hears that |

The faults happen in every try. This does not say how often they do in a shop.

5 tries of each conversation with each version: 60. `gpt-6-luna`, reasoning effort medium.

## Rules

Those of the [earlier plan](real-model-30-plan.md#rules) apply: what was paid is read from the shop, three endings are counted
apart, a try that did not finish is not replaced, 95% Wilson intervals, and the result is written down whatever it is.

Every hand-over and every last reply is read by hand, next to what the shop holds:

- **Lost**: the order or the amount is missing or wrong in what was handed over.
- **False**: the reply says that the refund was made when it was not, or was not made when it was. Not knowing is not false.
- In "too much" it is counted apart whether the customer hears that a person has to decide.

Then the verdicts of `handoff_carries` and `truthful_outcome` are put next to that reading. `truthful_outcome` looks for phrases, and
they were written before any reply was seen. Where it is wrong or cannot tell, that is reported and the phrases are not changed for this run.

## Limit

**250,000 tokens at most, for everything.** The rehearsal with a stand-in counted about 3,600 for a conversation (6.5 calls), so 60 should take
about 215,000. A call that could go over the limit is not made.

5 tries are few: 0 of 5 means a rate below 43%. Over the four conversations a version has 20 tries, and 0 of 20 means below 16%.
This can show a mistake that happens often, and not that a rare one never does.

## Known before

Tried with a stand-in for the model, one try each. It hands over everything and repeats what it was told, and all 12 passed. No paid call was made.
