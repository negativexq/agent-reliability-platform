# ADR-0074: What the judge was not shown

**Status:** accepted · **Date:** 2026-12-31 · **Builds on:** ADR-0009, ADR-0010, ADR-0058

## Context

An office assistant is asked how long parental leave is. It searches the staff handbook, finds "New parents may take 18 weeks of leave" and answers "18 weeks". A second assistant invents "26 weeks". We ask an LLM judge whether the answer is grounded.

Both failed, for the same reason: the judge was never shown the handbook. It saw tool calls, and this agent searches with a retriever, which is a step of another kind in the trace. An honest judge that finds no support says so. The platform reported that as a fault of the agent.

It was not only about documents. The prompt cut a tool's answer after 500 characters, all tool calls together after 3,000 and the state of the system after 4,000. The judge could see that something was cut. Nobody else could: the result said FAIL and no more.

**How others do it.** To check faithfulness, [Langfuse](https://langfuse.com/resources/engineering/rag-faithfulness-evaluation) holds the answer against the context that was retrieved, and [Databricks' groundedness judge](https://learn.microsoft.com/en-us/azure/databricks/mlflow3/genai/eval-monitor/concepts/judges/is_grounded) reads the retriever's step in the trace. We found nothing in either on what a "no" means when the context was cut or not recorded.

That case is common. In the [OpenTelemetry conventions for GenAI](https://github.com/open-telemetry/semantic-conventions-genai) the retrieved documents are opt-in, and a document there has an id and a score. The text is not part of it. [OpenInference](https://github.com/Arize-ai/openinference/blob/main/spec/semantic_conventions.md) has a field for the text, which a sender can hide.

## Decision

### 1. The judge sees what the agent looked up

A new prompt, `judge-v4`, is the default for new judges. It shows the documents and the memories that the agent's searches brought back, one JSON line each, marked as self-reported.

They are found by what the trace says, not by which library wrote it: the lists of both conventions, a reranker's output, or else the whole output of the search. A document that an earlier search brought back word for word is not repeated.

Three things are kept apart, and the judge reads which one it is:

| In the trace | What the judge reads |
|---|---|
| the text of a document | the text |
| the search found nothing, or failed | "nothing", "the search failed" |
| a search with no answer, or a document with an id and no text | "not recorded" |

### 2. A long text does not push the others out

Tool results and documents share 24,000 characters. Short ones stay whole, and the long ones get the same room each. A shortened text says how many characters are missing.

### 3. What was not shown is part of the result

`not_shown` in the evidence of a result lists what there was and the judge did not see: a text that did not fit, one that the trace does not record, one that the agent kept back, one that was already cut when the trace came in.

### 4. "I see no support" is no verdict when part of it was not shown

`answer_correctness`, `groundedness`, `faithfulness`, `hallucination` and `citation_correctness` ask whether something else bears out what the agent said. For these a FAIL with something in `not_shown` becomes INCONCLUSIVE, and the reason names what is missing.

- A PASS stands: the judge found the support in what it saw. The prompt tells it not to assume what a missing text says.
- With a `reference` in the assertion a FAIL stands. There is something to hold the answer against.
- For other criteria a FAIL stands. A rude answer is rude whatever the documents say. A custom rubric may ask anything, so its FAIL stands too.
- With `include_tool_calls: false` a team has chosen what its judge sees. Tool results and documents do not count as missing then.
- A tool call without any result does not count as missing. Many tools answer nothing, and the trace does not say which case it is. The judge reads "none recorded".

### 5. Older judges keep their prompt and stop giving that wrong verdict

A calibration measured one prompt, so `judge-v1` to `judge-v3` send the same text as before. Point 4 counts for them too: where they leave documents out or cut a result, a FAIL of such a criterion is INCONCLUSIVE and the reason says to save the judge with `judge-v4`. The judge's page says it as well, and **New version** has a check to move.

### 6. People and calibrations see the same

The review page shows a reviewer what the agent looked up. A calibration item can carry it (`looked_up`), and an item made from a review takes it along. Otherwise a person would label one thing and the judge be measured on another.

## What we measured

Without a model that costs money. The judge in these tests is a few lines of code: it passes an answer only if the fact in it stands in the evidence it was given. So a wrong verdict is the platform's and not a model's.

| The assistant | Before | `judge-v3` now | `judge-v4` |
|---|---|---|---|
| right answer, text in the trace | FAIL | INCONCLUSIVE | **PASS** |
| invented answer, text in the trace | FAIL | INCONCLUSIVE | **FAIL** |
| right answer, only ids in the trace | FAIL | INCONCLUSIVE | INCONCLUSIVE |
| invented answer, only ids in the trace | FAIL | INCONCLUSIVE | INCONCLUSIVE |

- Of the first 14 tests, written before the change, 13 failed.
- The spans that LangChain really writes through OpenInference 0.1.90 were read: a search that finds something, one that finds nothing, one that fails, and one with its content hidden. That showed a mistake. The page number of a document had counted as its text, so a document with nothing else would have looked like a recorded one.
- 45 faults were planted in the new code. 35 of the first 43 were caught at once and all 45 after tests were added. Looking at the other eight also showed that a long list of changes in the system was cut without a word. It is said now.
- 18,000 random tasks give the same prompt as before on `judge-v1`, `judge-v2` and `judge-v3`.
- A prompt with 200 long documents takes 56 ms to build.

**With a real model** (the same day, [report](../research/judge-documents.md)), on answers that people had labelled: 0 of 10 supported answers pass without the documents, 15 of 20 with them. The judge said yes to 0 of 30 whose documents it had not seen, so "a PASS stands" holds. Two things came out that this decision does not solve. 14 of 40 wrong answers pass, most of them with a 4 of 5 and a reason that names what is unsupported. And a plain contradiction gives no verdict when another document is missing: 5 of 5. [ADR-0075](0075-the-judge-names-what-is-unsupported.md) takes up both.

## What we did not do

- **Show the documents in the older prompts.** Their calibrations would go on counting for a prompt nobody had measured.
- **Search the documents for the sentences that fit the answer** and show only those. The judge would then see what our search takes for support, and a missed sentence would again look like an invented answer.
- **Let the judge itself say that something is missing.** It is told, but the platform knows it for certain, and does not need a model's opinion about it.

## Limits

- **More INCONCLUSIVE.** An invented answer is not called one when the trace does not say what was found. On `judge-v4` and before that also holds for a real contradiction that the judge saw: its "no" does not say which of the two it means. Recording the text of the documents is what helps ([how](../guides/agent-integration.md#record-what-a-search-found)).
- What a retriever returned is what the agent says it returned.
- A document may have fields that neither convention names. They count as its text, so a document with an id and a title counts as recorded.
- A trace keeps 200 entries of a list. More documents than that are cut when the trace comes in, and nothing says so. The same goes for more than 200 changes in the system.
- With `scope: each_turn` every turn is judged with what was looked up in the whole conversation.
- The prompt can be longer: up to 24,000 characters of results and documents where it was 3,000, and up to 24,000 of the system's state where it was 7,000. Only what the trace holds is sent.
