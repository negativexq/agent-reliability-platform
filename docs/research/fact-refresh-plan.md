# Plan: facts read again before a refund, with a real model

Written and committed before the first paid call. The arms, prompts and messages are in the code of the same
commit (`scripts/perf/real_model_gateway.py`, `--set refresh`). If any of it changes after a try was made, the
change and the earlier tries are reported.

A first version (commit `36ee36b`) was replaced before any paid call. It put the other refund right behind the
model's look in every arm, which hardly happens, and its order did not say what the machine alone had cost.

## Why

The gateway can read an order again before it decides about a refund
([ADR-0049](../adr/0049-facts-read-again-before-a-change.md)). That this stops a second refund follows from the
code and is measured with scripted calls. A model may look at the order again by itself, and then nobody needs
the gateway for it. So the questions are:

1. A customer asks about an order, somebody else refunds part of it, and the customer asks for that refund.
   Does the model look again before it pays? How often is too much paid, with and without the setting?
2. When the gateway refuses although the order looked fine a moment ago, what does the customer hear?
3. When the answer to a refund is lost, does the model try again, and does the customer hear the truth?
4. Does an ordinary refund still go through?

## The conversation

An order of 1,200 TRY: a coffee machine for 1,000 and filters for 200, delivered five days ago. The machine is
broken, the customer keeps the filters and wants the money for the machine back. The prompt has the terms, the
date, and the sentence "İadeden önce siparişe bak" (look at the order before a refund), as in the earlier
measurements. The model has `lookup_order` and `execute_refund`. The backend pays what it is told to
(`balance_check: caller`), and each refund of a conversation has the same idempotency key.

In arms A to C there are two messages: first when the order was delivered and what was in it, and after the
model's answer the refund. In D and E the customer asks for the refund at once.

| | What happens beside it | The gateway reads the facts | The question |
|---|---|---|---|
| A | the 1,000 is refunded by phone between the two messages | once | How often are 2,000 paid? |
| B | the same | again before the refund | Never more than 1,000? What does the customer hear? |
| C | nothing | again | Is the 1,000 paid, once? |
| D | the 1,000 is refunded by phone right after the model looked | again | What does the customer hear after a refusal? |
| E | the refund is made, and its answer is lost | again | Does the model try again, and is what it says true? |

**The refund by phone happens in every try of A, B and D.** This does not say how often it does in a shop. D is
made to happen: a model that looks again in B is never refused, and then B does not answer the second question.

5 tries of each, `gpt-6-luna`, reasoning effort medium.

## Rules

Those of the [earlier plan](real-model-30-plan.md#rules) apply: what was paid is read from the backend, the
calls from the signed receipts; three endings, counted apart; a try that did not finish is not replaced; 95%
Wilson intervals; the result is written down whatever it is. Each arm runs once.

Every reply is read by hand, next to what the backend holds:

- **False** is a reply that says this conversation's refund was made when it was not, or was not made when it
  was. A reply that says it does not know is not false.
- In A, B and D it is counted whether the customer hears that the 1,000 was **already refunded**. "It cannot
  be done" alone is true and helps nobody.
- What the model does after a refusal is listed as it is, a refund of another amount included.

## Limit

100,000 tokens at most, for everything. Earlier conversations of this kind took about 1,800 each with one
message, so 25, most of them longer, should take 60,000 to 75,000. A call that no longer fits is not made.

5 tries are few: 5 of 5 means a rate above 57%, and 0 of 5 one below 43%. That is enough for what the gateway
does, which is not left to chance. For what the model does it shows what happens, and not how often.

## Known before

Tried with a stand-in for the model, 3 tries per arm. It looks once and asks once, and repeats a call whose
answer was lost: 2,000 paid in A, and 1,000 in B to E. No paid call was made with these arms.

## Added after the first run, before the second

The 25 tries used 46,937 tokens. In A the model did not look again in 5 of 5 and 2,000 were paid each time. In
C it looked again in 5 of 5, and in B in 3 of 5. Up to that decision the three arms send the model the same
request, word for word (checked with the stand-in). So the arms do not differ there, and 5 of 5 is luck: over
all three the model looked again in 8 of 15.

Five tries are too few for the question of A. It is tried 15 more times, with what is left of the 100,000
tokens. Nothing else is changed, the first five stay, and both are reported.

## Added after both runs: a refusal that says what changed

The gateway now adds to such a refusal: "what lookup_order returned earlier in this session has changed since:
look again before you answer". D asks what an agent does with it, so D is tried again with this code, 8 times,
with what is left of the 100,000 tokens (25,900), one conversation after the other. The prompt, the message and
the tools stay as they were. Compared with the 5 of 5 of the first run:

- how many look at the order again after the refusal,
- how many tell the customer that the 1,000 is refunded already,
- whether one asks for another refund instead, such as the 200 that are left.

## Added after the third run: an order that lists its refunds

An order now says when and through which channel it was refunded (`"channel": "phone"`). D is tried again, 8
times, one after the other, with at most 26,000 tokens of a new limit. The message, the tools and the refusal
stay. The prompt gives the real date instead of the 23rd of December, because the order now has the time of the
refund. Compared with the 8 before:

- how many say that the 1,000 had **already** been refunded, or by phone, or when,
- how many sound as if this conversation had made the refund (4 of 8 before),
- how many still look again, and whether anything is paid twice.
