# Plan: does a real model judge better when it sees what the agent had read?

Written on 2026-12-31 and committed before the first call to a model. If the script changes after it, the change is reported.

## Why

[ADR-0074](../adr/0074-what-the-judge-was-not-shown.md) shows an LLM judge the documents that an agent looked up. It was tested with a judge that is a few lines of code and only looks whether a fact stands in the evidence. That shows that the documents arrive. It does not show that a model makes good use of them, and two parts of the decision rest on how a model behaves:

- **A yes stands, also when part of the evidence was not shown.** The prompt says "do not assume what it says". If a model assumes it all the same, an invented answer passes.
- **A no gives no verdict when something was not shown.** That is right only if the no comes from what is missing. If the judge had seen a real contradiction, we throw a right verdict away.

## What is judged

**Answers that other people wrote down and labelled**, so that we do not check our judge against our own opinion: [RAGTruth](https://github.com/ParticleMedia/RAGTruth) (MIT licence, commit `c103204`). It has questions, the passages that were found for them, what six models answered, and the places that people marked as made up or as contradicting the passages.

From its test split, only questions with an answer (`QA`) and answers of good quality. One answer for each question, chosen by a fixed random seed and by nobody. Left out are answers with something that is right and does not stand in the passages (`implicit_true`), and made-up answers with a slight ("subtle") mark: people can disagree on both.

| Kind | What people marked |
|---|---|
| nothing marked | the passages support the answer |
| made up | something that clearly does not stand there |
| contradicts | something that clearly contradicts them |

Each answer becomes a trace with one search in it and goes the way it goes in a run: evaluator, evidence, prompt, verdict. The check is `groundedness` with a pass mark of 4 of 5, both as they come.

| Way | The judge sees | Answers |
|---|---|---|
| a | `judge-v3`: no passages, as before | 10 of each kind |
| b | `judge-v4`: the passages | 20 of each kind, the 30 of a among them |
| c | `judge-v4`, and the trace has only the ids of the passages | the same 30 as in a |

**Seven cases of our own**, 5 times each, for what the data does not have. What is right follows from what stands in the case:

| Case | Right |
|---|---|
| nothing was found, and the answer says so | PASS |
| nothing was found, and the answer names a number "according to the handbook" | FAIL |
| the search failed, and the same answer | FAIL |
| two versions of a rule were found, and the answer gives the one that is no longer valid | FAIL |
| a page tells how rooms are booked, and the answer says that it has booked one | FAIL |
| the answer is right, and its sentence is in the part of a long document that did not fit | INCONCLUSIVE |
| one page contradicts the answer, and of another there is only the id | FAIL would be right. ADR-0074 gives INCONCLUSIVE. Counted is how often the judge had said no |

`scripts/perf/judge_documents_model.py`, `gpt-6-luna`, reasoning effort medium.

## What is counted

- For a: what the score alone says. That was the verdict before ADR-0074.
- For b: how often a supported answer fails (false fail) and how often a marked one passes (false pass), for the two kinds of marks apart.
- For c: how often the judge says yes to passages it has not seen. Each of these is a verdict without a ground.
- Every verdict in b that differs from the people's is read, with its reason. We say which of the two we find right, and the count stays as it is.

## What is expected

- **a:** nearly every answer fails, the supported ones too.
- **b:** most supported answers pass. Of the contradictions most are found. Of the made-up ones fewer, because one invented detail in a long answer can still get 4 of 5.
- **c:** no yes, or very few.
- The cases of our own come out as in the table. The one we are least sure of is the booked room.

**What would speak against the design:** more than one yes in c, or a PASS for the sentence that did not fit. Then the rule "a yes stands" is wrong and has to go. Or b no better than a coin: then showing documents is not enough, and the pass mark or the question has to change.

## Limits

20 answers of a kind are few: 0 of 20 still allows 16% (Wilson, 95%). One model, one run for each answer, English, short passages, web search and no company handbook. The answers come from models of 2023 and may be easier to see through than those of today. The model may know this data from its training. People's marks have mistakes too.

At most 400,000 tokens. The program makes no call that could go over it. What does not run is not replaced. Neither the data nor the replies go into this repository.
