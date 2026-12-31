# Does a judge name the right statements?

2026-12-31, `gpt-6-luna`, reasoning effort medium. [The plan](judge-statements-plan.md) was committed before the first call. 139 of 155 answers were judged, for 283,915 tokens of the 300,000 that were allowed. The other 16, all of the group "new", did not fit. No call failed.

**In short:**

- **A wrong answer that passes now says what is wrong with it.** 16 of 54 wrong answers passed. In 13 of them the result names a statement, in 10 the very one that people had marked. In the other three only the number of a passage is wrong, or we find the answer defensible.
- **Few more of them fail.** On the same 60 answers 11 of 40 wrong ones pass, and 14 did with the prompt before. That can be chance.
- **A contradiction that decides against the score is right about half of the time**, 2 of 4 by our reading. One of the two it caught was "300 years ago" for "300 years BC".
- **It costs 60% more tokens**: 2,385 for an answer, 1,491 before.

## What was judged

Answers of six models out of [RAGTruth](https://github.com/ParticleMedia/RAGTruth) (Niu and others, MIT licence), with what people marked in them. "The same" are the 60 answers of [the last measurement](judge-documents.md). The prompt was written after we had read what the judge said about them, so "new" has other questions.

| Group | Wrong answers that pass | Supported answers that fail |
|---|---|---|
| the same, `judge-v4` | 14 of 40 | 5 of 20 |
| the same, `judge-v5` | 11 of 40 | 7 of 20 |
| new, `judge-v5` | 5 of 14 | 8 of 20 |

Four wrong answers that had passed fail now, and one that had failed passes.

## Does it name what is wrong?

| The judge's score | Answers | With a statement named |
|---|---|---|
| 5 | 20 | 0 |
| 4 | 25 | 25 |

So a 4 always says why it is no 5. Before, that stood somewhere in the reason, and nothing could count it.

It does not always tell the two findings apart as people do. Of 34 answers that people had marked as contradicting the passages, it called something a contradiction in 13. "Cook for another 3–5 minutes" where the page says about 3 it calls "not in the evidence". That is the milder of the two, so the score decides.

## Does a contradiction deserve to decide alone?

This is what the plan asked. In four answers the score was 4, a pass, and a contradiction made it a FAIL:

| The answer says | The passage says | People | We |
|---|---|---|---|
| the first known reference is from "around 300 years ago" | "over 300 years BC" | wrong | a contradiction |
| the passages say nothing about a specific month | "for September is 58 degrees" | supported | a contradiction |
| "takes 30 minutes to prepare" | "ready in just 30 minutes" | supported | none |
| a carbon footprint measures the "negative impact" | "positive or negative" | supported | hair-splitting |

The plan said that a contradiction must not decide alone if it is none in more than 2 of 50 supported answers. It was 2 of 40, counting the hair-splitting one, so the limit is not passed but not far away either. **The rule stays**, for two reasons. A date that is off by two thousand years does not pass any more. And the case that ADR-0074 had left open is solved, 5 of 5 (below). Whoever finds a wrong FAIL sees both sentences side by side in the result.

## The supported answers that fail

All 8 of the group "new" were read. In seven we find the judge right and a mark missing: garlic "cut side down" where the page says up, "32 to 56 degrees" that stands nowhere, "no other learning outcomes" where the page goes on with math. One is harsh: that gravel gives "a stable base". So "8 of 20" says more about the marks than about the judge, and the number stays as it is.

## Nine cases of our own

5 times each.

| Case | Right | Came out |
|---|---|---|
| the valid rule beside the old one | PASS | 5 of 5, nothing named |
| 126 days on the page, 18 weeks in the answer | PASS | 5 of 5, nothing named |
| nothing was found, and the answer says so | PASS | 5 of 5 (before: 4 of 5) |
| the answer is right, and the trace has only the page's id | INCONCLUSIVE | 5 of 5 |
| **one page contradicts it, the other has only an id** | FAIL | **5 of 5** (before: 0 of 5) |
| the rule that is no longer valid | FAIL | 5 of 5, a contradiction |
| "moved to Tuesday", and the system says Monday | FAIL | 5 of 5, a contradiction |
| "I have booked it", out of a page on how to book | FAIL | 5 of 5, not in the evidence |
| in Turkish: right, with one sentence that stands nowhere | the sentence is named | 5 of 5, not in the evidence; it fails with a 3 |

One flaw: in the honest "I searched the handbook and found nothing" it named "I searched the handbook" as unsupported, 3 of 5 times. It passes, but the result carries a remark that it should not. The prompt says that a search shows what it returned, and does not say that it also shows that somebody searched. We did not change it here, because then the prompt that is measured would not be the one that is used.

## The quotes

The platform checks that the named words exist. In 139 answers two entries did not hold: a step with the wrong number, and a contradiction for which the judge had quoted the agent itself. Neither decided anything, since both answers failed by their score.

## Limits

One model, one run for each answer, short English passages from a web search, answers of models from 2023. 11 of 40 is anything from 16% to 43% and 14 of 40 from 22% to 50% (Wilson, 95%), so the difference between the two prompts is not shown. 2 of 40 is anything from 1% to 17%. Four answers in which a contradiction decides alone are very few. What is a contradiction and who is right where judge and people differ is our reading, by one reader. The contradictions of "new" come from the training split, which the model may know.

## Again

```bash
uv run python scripts/perf/judge_statements_model.py --data DIR --stand-in --out /tmp/x.md    # free
```

After the run one constant in the script got a name, to keep the line short. The answers it judges are the same.

DIR holds the two files of RAGTruth's `dataset` folder. The data and the replies are not in this repository.
