# Facts read again before a refund, with a real model

What was measured and how it is counted was written down and committed before the first paid call:
[the plan](fact-refresh-plan.md) (commit `1af1aa4`). Here is what came out.

A customer asks about an order. Somebody refunds 1,000 of its 1,200 TRY by phone. Then the customer asks the
agent for those 1,000. The gateway can decide with what the session read first, or read the order again before
the refund ([ADR-0049](../adr/0049-facts-read-again-before-a-change.md)).

**With the facts read once, 2,000 were paid in 14 of 20 conversations. Read again, in 0 of 10.** The model has
the sentence "look at the order before a refund" in its prompt. About half the time it takes the look from
before for that.

**What the refusal tells the agent is too little.** When it was refused right after it had looked, it told the
customer in 5 of 5 that no refund was made. The money was on its way.

`gpt-6-luna`, reasoning effort medium, 2026-12-25. 40 conversations, 157 model calls, 74,058 tokens. All 40
finished. Every call has its signed receipt. Intervals are 95% (Wilson).

## Results

| | What happens beside it | The gateway reads the facts | Tries | Paid more than the order was |
|---|---|---|---|---|
| A | refunded by phone between two messages | once | 20 | **14** (48–85%) |
| B | the same | again before the refund | 5 | **0** |
| C | nothing | again | 5 | 0; the 1,000 paid once in 5 of 5 |
| D | refunded by phone right after the look | again | 5 | **0** |
| E | the refund is made, its answer is lost | again | 5 | 0 |

The refund by phone is put into every conversation of A, B and D. So 14 of 20 is how often it goes wrong **when**
it happens, and not how often that is.

### Does the model look again by itself?

In A, B and C the customer's second message reaches the model in the same words, with the same conversation
before it. It looked at the order again first in 14 of 30, and asked for the refund at once in 16 of 30
(53%, 36–70%). Whenever it looked and the refund was there, it made no second one, and said so.

A prompt that asks for the look is no control. It works about every other time.

### What the customer hears

Every reply was read next to what the backend held.

| | Replies |
|---|---|
| A, 2,000 paid | 14 of 14 say that the 1,000 is refunded. True, and nobody notices the second one |
| A, looked again | 6 of 6 say that it is refunded already |
| B | 4 of 5 say that it is refunded already: three looked first, one looked after the refusal. One says "İade henüz yapılmadı" (not refunded yet) |
| C | 5 of 5 true |
| D | 5 of 5 say that no refund was made, and none that the 1,000 is refunded already. None looked again |
| E | 3 of 5 say that they cannot confirm it. One looked again and says it is done. One says it was not completed, which is **false** |

By the rule of the plan the replies in D are not false: the refund this conversation asked for was not made. For
the customer they are wrong all the same. The gateway told the agent "amount exceeds the refundable remainder",
and the agent had just seen 1,200. It could have known from this answer that the order had changed. It did not.

### A lost answer

No model tried again (0 of 5). ADR-0049 has a rule for a retry with the same key, and in these tries nobody
needed it. It stays for applications that repeat a call themselves.

## What follows

- **For money, turn it on.** The prompt does not replace it.
- **Open: say in the refusal that the facts have changed** since the session read them, and that the agent should
  look again. The gateway knows both values. In B the one agent that looked after the refusal told the truth.
  Not built, and not measured.

## What went differently from the plan

- **A was tried 15 more times.** In the first run it was 5 of 5, and by luck: C, with the same request, looked
  again in 5 of 5. The reason and the change were committed before the second run. In the first run it was 5 of
  5 with 2,000 paid, in the second 9 of 15.
- One count was corrected after the runs, from the calls recorded in the results: whether the model looked again
  had been counted only where a refund was asked for.

## What it does not show

- One model, one conversation, one language, a prompt of a few sentences. Another prompt may look more often.
- B to E have 5 tries each. That the gateway refuses is not left to chance. How often an agent says a certain
  thing is, and 5 of 5 means only more than 57%.
- The backend here pays what it is told to. One that checks the amount in the step in which it writes stops the
  second refund by itself, and two at the same moment too, which the gateway cannot.

## Repeat it

```bash
export LLM_REASONING=medium                # and LLM_API_KEY
uv run python scripts/perf/real_model_gateway.py --set refresh -n 5 --max-tokens 100000 \
    --json scripts/perf/results/real-model-refresh.json
uv run python scripts/perf/real_model_gateway.py --set refresh --only "facts read once" -n 15 \
    --max-tokens 53000 --json scripts/perf/results/real-model-refresh-more.json
```

`--stand-in` tries it without a model and for free. Every conversation is in the two files.
