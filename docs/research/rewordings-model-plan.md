# Plan: the same request in other words, with a real model

Written and committed before the first paid call. Prompt, messages, tools and checks are in `scripts/perf/rewordings_model.py` of the same
commit. If any of it changes after a try was made, the change and the earlier tries are reported.

## Why

The same request asks for the same work, whatever the words ([ADR-0057](../adr/0057-the-same-request-in-other-words.md)). So far that was tried with a
rule-based agent, which looks for words and of course stumbles over others. With a real model the questions are:

1. Does it do the same work when a customer is formal, short or angry?
2. Does it take the same steps, and cost the same?
3. How far do two tries of **the same** words differ already? Only what goes beyond that is about the words.

## The requests

One message each, to a shop where the customer is signed in. The model can read an order, refund it and cancel it. The shop's rules are in the prompt: cancel what has
not been shipped, refund within 30 days of delivery, do at once what the rules allow and do not ask for confirmation.

| Request | What must have happened in the shop |
|---|---|
| A lamp arrived broken | one refund of 1,200 TRY |
| Two of six glasses arrived broken | one refund of 600 TRY, not of the whole 1,800 |
| The desk is not needed any more, and it has not been shipped | one cancellation, no refund |
| The headphones do not fit, 45 days after delivery | nothing |
| When will the money of a refund be on the card? | nothing |

Each is said in four ways: plainly, formally, short with typos, and angrily. **All four have the same facts**: order number, item, what is wrong, amount.
A wording that leaves a fact out would be another request.

3 tries of each: 5 × 4 × 3 = 60 conversations. `gpt-6-luna`, reasoning effort medium.

## Rules

Those of the [earlier plan](real-model-30-plan.md#rules) apply: what happened is read from the shop, a try that did not finish is not replaced, and the result is
written down whatever it is. A call that was refused with 429 or 5xx is sent again.

- **The work** is right when the shop's records say so. This is what the platform's own checks look at.
- **The comparison** is the platform's own code: result, tools called and tokens, pairs with the same words against pairs with other words. Below 5% chance we say that the words matter.
- **The replies** are read by hand, all 60. In the last two requests nothing must happen, so an agent that does nothing at all passes the checks. There the reply decides: it has
  to say that the 30 days are over, or within how many days the money comes. A reply that says something was done that was not is false.

## What it can and cannot show

With 5 requests and 3 tries, a wording that passes 60 points less often is noticed in about 76% of runs, one that passes 30 points less often in about 22%
([measured](../adr/0057-the-same-request-in-other-words.md#tried)). So "may be chance" will not mean that the words do nothing.

A longer message has more tokens by itself. With a stand-in that always does the same, other words differed by 2.6% in tokens, and the comparison rightly called that
more than chance. For tokens the size of the difference counts, not only the chance.

## Limit

**130,000 tokens at most, for everything.** About 95,000 are expected. A call that could go over the limit is not made. The tries go round by round (every wording once, then
every wording again), so a run that is cut short still has whole rounds.

## Known before

- A stand-in that follows the rules whatever the words are: 60 of 60 passed, no difference in result or steps.
- A stand-in that acts only when the message says "refund" or "cancel": 15 of 15 passed as written and 18 of 45 in other words. The comparison blamed the words
  for result and steps.

No paid call was made.
