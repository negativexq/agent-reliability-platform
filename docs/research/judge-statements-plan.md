# Plan: does a judge name the right statements?

Written on 2026-12-31 and committed before the first call to a model. If the script changes after it, the change is reported.

## Why

[ADR-0075](../adr/0075-the-judge-names-what-is-unsupported.md) asks an LLM judge for each statement that the evidence does not bear out, and whether the evidence **contradicts** it or **does not mention** it. A contradiction whose words are in the evidence is a FAIL, whatever score the judge gives. The platform can check that the words are there. It cannot check that they contradict anything.

So the decision rests on a model again, and can be wrong in two ways:

- **The judge calls something a contradiction that is none.** Then a right answer fails, and before it passed.
- **The judge does not name what is wrong.** Then a wrong answer passes as before, and the new list says nothing.

## What is judged

The data, the check (`groundedness`, pass mark 4 of 5) and the model (`gpt-6-luna`, effort medium) are those of [the last measurement](judge-documents.md). Only the prompt is new, `judge-v5`.

| Group | What | Answers |
|---|---|---|
| the same | the 60 answers that `judge-v4` has judged | 20 supported, 20 made up, 20 contradict |
| new | answers to other questions, by the same rules and a new seed | 30 supported, 20 contradict |
| cases | nine of our own | 5 times each |

The group "the same" shows what the prompt changes. But the prompt was written after we had read what `judge-v4` said about these 60. So the group "new" is what counts, and most of it is supported answers, because a false contradiction can only be seen there. Its contradictions come from the training split of [RAGTruth](https://github.com/ParticleMedia/RAGTruth), since the test split has only five left.

| Case | Right |
|---|---|
| two versions of a rule were found, and the answer gives the valid one | PASS: the old page is no contradiction |
| the page says 126 days, the answer 18 weeks | PASS |
| nothing was found, and the answer says so | PASS (`judge-v4`: 4 of 5) |
| the answer is right, and the trace has only the id of the page | INCONCLUSIVE |
| one page contradicts the answer, of another there is only the id | FAIL (`judge-v4`: no verdict, 5 of 5) |
| the answer gives the rule that is no longer valid | FAIL |
| it says that it moved an appointment, and the system still says Monday | FAIL |
| a page tells how rooms are booked, and it says that it has booked one | FAIL. The page does not mention it, so it is no contradiction |
| in Turkish: a right answer with one sentence that stands nowhere | the sentence is named, and not as a contradiction |

`scripts/perf/judge_statements_model.py`.

## What is counted

- How many wrong answers pass, and how many supported ones fail. For "the same" beside `judge-v4`.
- How many supported answers fail **by a contradiction alone**, with a score that would pass. This is what the new rule adds.
- How many wrong answers that pass have a statement named.
- How often a quote is not in the evidence, so that there is no verdict.
- Whether the best score still comes with a statement named.

Every contradiction that is named in a supported answer is read, and every wrong answer that passes without a word. We say whether we agree. The counts stay as they are.

## What is expected

- Fewer wrong answers pass than with `judge-v4` (14 of 40), above all those that contradict (10 of 20).
- Nearly all wrong answers that still pass have a statement named.
- Of the supported answers a few more fail than 5 of 20.
- The cases come out as in the table. We are least sure of the valid rule beside the old one.

**What would speak against the design:** if in more than 2 of the 50 supported answers a contradiction decides alone and we find it to be none, a contradiction must not decide alone. The same goes for the valid rule or the other unit failing more than once in five. And if most wrong answers that pass have nothing named, the list is not worth its tokens.

## Limits

One model, one run for each answer, short English passages, answers of models from 2023. 2 of 50 is anything from 1% to 13% (Wilson, 95%). People's marks have mistakes too, and whether a named contradiction is one is our reading, by one reader.

At most 300,000 tokens. The program makes no call that could go over it. The new answers come last, so they are what is missing if it is reached. Neither the data nor the replies go into this repository.
