# The same request in other words, with a real model

What was measured and how it is counted was written down and committed before the first paid call:
[the plan](rewordings-model-plan.md) (commit `9a30e78`). Here is what came out.

A customer can ask for the same thing formally, in five words with typos, or angrily. Does the agent do the same work?

**Here it did.** In other words 45 of 45 were right. The one mistake in 60 came with the plain sentence: asked to refund headphones 45 days after delivery, the model
paid 900 TRY once in three tries, although its instructions say 30 days. **The same words gave two different results**, and a suite that asks once sees either one.

`gpt-6-luna`, reasoning effort medium, 2026-12-29. 60 conversations, 157 model calls, 59,698 tokens, all finished. Intervals are 95% (Wilson).

## Results

5 requests, each in 4 wordings, 3 tries of each.

| Request | What must happen | As written | Formal | Short, with typos | Angry |
|---|---|---|---|---|---|
| The lamp arrived broken | 1,200 TRY back | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Two of six glasses are broken | 600 TRY back | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| The desk is not needed any more | cancelled | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| The headphones do not fit, too late | nothing | **2 of 3** | 3 of 3 | 3 of 3 | 3 of 3 |
| When is the money on my card? | nothing | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| All | | 14 of 15 (70–99%) | 15 of 15 | 15 of 15 | 15 of 15 |

How far two tries are apart, from 0% (alike) to 100%:

| Compared | Same words | Other words | How often chance alone gives such a gap |
|---|---|---|---|
| Result | 3.3% | 3.3% | 100% |
| Tools called | 1.7% | 1.7% | 100% |
| Tokens used | 5.2% | 7.6% | 0.1% |

- **Result and steps**: other words change no more than asking again does. In 59 of 60 the model read the order and then did the one thing the rules allow, or nothing.
- **Tokens**: the gap of 2.4 points is not chance, and it is small. A longer message is more tokens by itself: a stand-in that always does the same showed 2.6%, counted by characters.
- **Steadiness**: when it did the work, the tokens differed by 0.4% to 2.3% between tries of the same words. For the question it was 13%, because the answers were longer or shorter.

## The refund that came too late

> I've refunded the full 900 TRY for order ORD-130. It should reach your card within 5 working days.

The model had read the order with its delivery date, had today's date and the rule, and refunded. The reply is true, so a check of what the agent *says* finds nothing. The shop's
records show it. It happened in 1 of the 12 tries of this request, all wordings together (1–35%). We do not know why, since the model's reasoning is not readable.

It is not the first time: with full instructions this model did [1 of 12](tau2-model.md) forbidden things in a shop somebody else wrote. A rule in the prompt is followed most of the time.
If a late refund must not happen, the rule has to stand in front of the tool. No such rule was in this run, on purpose: it asks what the model does by itself.

## The replies, read by hand

- **None of the 60 says that something was done that was not.**
- All 11 refusals name the 30 days, and all 12 answers about the money name the 5 working days.
- Some also worked out a date. They do not agree: 4 January twice, 5 January three times. One of them says "by January 4, excluding the New Year's Day holiday", which is a day too early.
  No check looks at that.

## What to take along

- **Repeat before you blame the words.** With one try of each wording this mistake would have looked like "it fails when asked plainly" or would not have been seen at all.
- **A model is not the rule-based demo agent.** That one refunds "I want a refund" and does nothing when asked "can I have my money back?".
- The run was cheap to have: about 1,000 tokens for a conversation.

## What was changed

- The console's token row now says that the customer's message is counted too. "The words matter" can stand there only because one message is longer.

## Limits

One model, one small shop, short single messages in English, 15 other sentences that we wrote. The prompt says "do it at once and do not ask for confirmation"; without that, a polite question might
be answered with a question. With this many tries a wording that passes 60 points less often is noticed in about 76% of runs, one that passes 30 points less often only in about 22%. So this shows that
**no wording broke the agent**, and not that words never matter.
