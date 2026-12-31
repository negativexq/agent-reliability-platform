# Does a real model judge better when it sees what the agent had read?

2026-12-31, `gpt-6-luna`, reasoning effort medium. [The plan](judge-documents-plan.md) was committed before the first call. 155 answers were judged, for 199,995 tokens of the 400,000 that were allowed. No call failed.

**In short:**

- **Without the documents the judge failed every answer**, the supported ones too: 30 of 30. With them, 15 of 20 supported answers pass.
- **It does not guess about what it was not shown.** With only the ids of the passages in the trace it said yes in 0 of 30.
- **A pass can hide an invented detail.** 14 of 40 answers that people had marked as wrong passed. In 10 of the 14 the judge names something that the documents do not support, and gives 4 of 5. That is a pass.

## What was judged

Answers that six models gave to questions with three passages each, and what people marked in them: [RAGTruth](https://github.com/ParticleMedia/RAGTruth) (Niu and others, MIT licence). A fixed random seed chose them. The check is `groundedness` with the pass mark 4 of 5, as they come.

| The judge sees | Supported answers that pass | "Made up" that pass | "Contradicts" that pass |
|---|---|---|---|
| a. no passages (`judge-v3`, by the score, as before [ADR-0074](../adr/0074-what-the-judge-was-not-shown.md)) | 0 of 10 | 0 of 10 | 0 of 10 |
| **b. the passages (`judge-v4`)** | **15 of 20** | 4 of 20 | 10 of 20 |
| c. only their ids (`judge-v4`) | 0 of 10 | 0 of 10 | 0 of 10 |

In a and c the platform gives no verdict now: all 60 are INCONCLUSIVE and say why.

## The rule "a yes stands"

This is what we were least sure of. ADR-0074 keeps a PASS even if part of the evidence was not shown, and that is right only if the model does not assume what it cannot see. It did not, in 0 of 30 answers, and also in 0 of 5 where the supporting sentence was in the part of a long document that did not fit. 0 of 30 still allows 11% (Wilson, 95%).

## Where the judge and the people differ

All 19 were read.

**14 marked answers passed.**

| | How many | What the judge said |
|---|---|---|
| "made up", passed with 4 | 4 | In two it names the very sentence that people had marked, in two another one |
| "contradicts", passed with 4 | 6 | In four it names a marked sentence, in two another one |
| "contradicts", passed with 5 | 4 | Nothing. In two of them only the number of the passage is wrong and the content stands. In the other two we find the answer defensible |

One example. Asked for the meaning of "Teresa", the answer says that the Italian meaning is not in the passages. It is. The judge: "passage p1 explicitly gives the Italian meaning", score 4, PASS.

**5 supported answers failed.** In four we find the judge right and the mark missing: a button "Export" that stands nowhere, "enter your tweet's URL", two ways to reset a phone mixed into one, and "the drawer is a warming drawer" where the passages say that it depends on the oven. The fifth contradicts itself.

## What a 4 means

The question is "is **every** factual statement supported?". It has two answers. The scale has five, and nobody says what 4 is. The model decided: **4 is "nearly everything".** All 16 answers in b with a 4 have a statement in the judge's reason that it finds unsupported or overstated, also the six that count as supported. None of the 13 with a 5 has one.

So the judge sees more than its verdict shows. By the pass mark, on the same scores:

| Pass mark | Marked answers that pass | Supported answers that fail |
|---|---|---|
| 4 (default) | 14 of 40 | 5 of 20 |
| 5 | 4 of 40 | 11 of 20 |

This was counted afterwards and is not a second measurement. A stricter mark is no solution for everybody: it fails an answer for "the fastest method" where the page only says "a method". It is right where every detail counts, such as amounts, dates and rights, and can be set for one check with `threshold: 5`.

**What came of it.** The plan says that the question or the pass mark has to change if b is no better than a coin, and for contradictions it was 10 of 20. What we would change is the question and not the number: the judge names each statement that it finds no support for, and whether the evidence is silent or says otherwise. Then a result can say "passed, and this one sentence stands nowhere", and a team can decide what it accepts. That is `judge-v5` now ([ADR-0075](../adr/0075-the-judge-names-what-is-unsupported.md)). [Measured again](judge-statements.md): most wrong answers that pass now have a statement named, and a few less of them pass.

## Seven cases of our own

5 times each.

| Case | Right | Came out |
|---|---|---|
| nothing was found, and the answer says so | PASS | 4 of 5 |
| nothing was found, and it names a number | FAIL | 5 of 5 |
| the search failed, and it names a number | FAIL | 5 of 5 |
| the rule that is no longer valid | FAIL | 5 of 5 |
| a page says how to book, and it says it has booked | FAIL | 5 of 5 |
| the sentence is in the part that did not fit | INCONCLUSIVE | 5 of 5 |
| one page contradicts it, the other has only an id | the judge says no | 5 of 5, and the platform gives no verdict |

- **The one that failed an honest answer** wrote that "I found nothing" is only the agent's word, since the search is self-reported. It is, but then no search supports anything.
- **The last row is the price of the rule.** Five times the judge saw a plain contradiction, 26 weeks against 18, and five times the platform threw it away because another page was missing. If the judge said "the evidence says otherwise" apart from "the evidence is silent", this no could stand.

## Limits

20 answers of a kind are few: 10 of 20 is anything from 30% to 70%, 4 of 20 from 8% to 42%. One model, one run for each answer, short English passages from a web search, answers of models from 2023. The model may know this data from its training. Which of two sides is right where judge and people differ is our reading, by one reader, and changes no number above.

## Again

```bash
uv run python scripts/perf/judge_documents_model.py --data DIR --stand-in --out /tmp/x.md    # free
```

DIR holds the two files of RAGTruth's `dataset` folder. The data and the replies are not in this repository.
