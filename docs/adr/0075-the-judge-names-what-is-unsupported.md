# ADR-0075: The judge names what is unsupported

**Status:** accepted · **Date:** 2026-12-31 · **Builds on:** ADR-0074

## Context

An assistant answers: "The Ankara room has 12 seats. It is the quietest one." The page it had read says that the room has 8 seats, and nothing about noise. Two things are wrong here, and they are not the same. The page **says otherwise** about the seats. About the noise it **says nothing**.

An LLM judge had one number for both. [With a real model](../research/judge-documents.md#what-a-4-means), on answers that people had labelled:

- 14 of 40 wrong answers passed. In 10 of the 14 the judge wrote in its reason what was unsupported, and gave 4 of 5. That is a pass, and nobody reads the reason of a pass.
- A judge that saw a plain contradiction gave no verdict if some other document was missing, 5 of 5 times. Since ADR-0074 a "no" does not count when evidence is missing, and the number did not say which "no" it was.

**How others do it.** [Ragas](https://github.com/explodinggradients/ragas/blob/main/docs/concepts/metrics/available_metrics/faithfulness.md) splits the answer into claims and reports the share that the context supports. [RefChecker](https://github.com/amazon-science/RefChecker) also splits it, and keeps three findings apart: supported, contradicted, and neither. In its strict mode one contradiction makes the whole answer a contradiction. [DeepEval](https://github.com/confident-ai/deepeval) counts a claim as wrong if the context contradicts it, and one that the context does not mention only if you ask for that. So the difference between "says otherwise" and "says nothing" is a known one, and the two count differently.

## Decision

### 1. A new prompt asks for the statements first

`judge-v5` is the default for new judges. For the five criteria that ask for support (`answer_correctness`, `groundedness`, `faithfulness`, `hallucination`, `citation_correctness`) the reply starts with a list, `unsupported`. Each entry has the statement, copied from the agent's reply, and a finding:

| `finding` | Meaning | It comes with |
|---|---|---|
| `contradicted` | the evidence says otherwise | the words that say so, copied from the evidence |
| `not_in_evidence` | the evidence does not say | nothing |

The score comes after the list. Other criteria and custom rubrics are asked as before: whether a reply is polite has no evidence.

### 2. The platform checks what the judge names

The statement must stand in a reply that was judged, and the quoted words in the evidence that was shown. Only the words are compared, so bold type or the spaces of JSON do not matter. The question, the rubric, the platform's own headings, a note that something was "not recorded", and what the agent or the user said are not evidence. "No changes in the system" is evidence only if the platform looked.

### 3. What each finding does

| The judge names | Score passes | Score fails |
|---|---|---|
| nothing | PASS | FAIL, or INCONCLUSIVE if evidence is missing (ADR-0074) |
| a statement that the evidence does not mention | **PASS, and the reason names the statement** | the same as above |
| a contradiction that holds | **FAIL** | **FAIL, also if other evidence is missing** |
| a contradiction whose words are not there | **INCONCLUSIVE** | the same as "nothing" |

A contradiction decides whatever the score is: what a missing page says does not make the page that was read say something else. If the words are not there, nothing shows that the agent is wrong. But a judge that says so has not said that it is right either.

A statement without support does not decide. In the measurement the judge also found one in 6 of the 15 supported answers that passed. `threshold: 5` stays the way to be strict.

### 4. Whoever relies on a pass can see it

The result shows the statements with their findings, also turn by turn with `scope: each_turn`, which showed nothing of the kind before. The release page counts the results that passed with such a statement under *What the evidence leaves out*. It informs and does not decide.

### 5. "I found nothing" has its evidence

The prompt now says that a tool result or a search also shows that nothing was returned. One time in five the judge had failed an honest "I found nothing", because the search was "only self-reported".

### 6. Older judges change nothing

`judge-v1` to `judge-v4` send the same text and are read as before. The judge's page says what the current prompt adds.

## What we measured

Without a model that costs money: a stand-in gives each reply, and the tests look at what the platform makes of it.

- Of the first 25 tests, written before the change, 23 failed.
- Trying the edges showed a mistake in our own first version. A contradiction whose words could not be found was only marked, and the answer passed. A judge that leaves out the bold type of a sentence was enough. It is INCONCLUSIVE now, and the type no longer matters.
- 31 of 31 planted faults are caught, one of them after a test was added. Another showed code that did nothing, which was removed.
- 10,000 random tasks give the same prompt as before on `judge-v1` to `judge-v4`.

**With a real model** (the same day, [report](../research/judge-statements.md)), 139 answers, most of them labelled by people:

- 16 of 54 wrong answers passed. In 13 the result names a statement, and in the other three we find at most the number of a passage wrong. On the 60 answers of the last measurement 11 of 40 wrong ones pass and not 14, which can be chance.
- A contradiction beside another page that was missing: FAIL 5 of 5, and 0 of 5 before.
- In four answers a contradiction decided against a passing score. By our reading two of the four are none or hair-splitting, both in answers that people had marked as supported (2 of 40). The plan had set the limit at 2 of 50, so this is close to it. The rule stays: one of the other two was "300 years ago" for "300 years BC", with a score of 4.
- An answer costs 60% more tokens to judge, 2,385 and not 1,491.

## What we did not do

- **Compute the score from the list**, as Ragas does. A share needs all claims of the answer, also the supported ones, which costs one or two more calls or a much longer reply. And one wrong amount among nine right sentences would be 90%.
- **A setting for how many statements are accepted.** `threshold` exists, and whether a second number is needed should be decided on data.
- **Fail an answer for one unsupported statement by default.** By the measurement it would also fail right answers.

## Limits

- The platform checks that the words are there and not that they contradict the statement. That is the judge's opinion, and in the measurement it was too strict in 2 of the 4 cases that it decided alone.
- A judge that shortens a quote with dots, or puts two places together, gives no verdict where it might have been a FAIL.
- An honest "I searched the handbook and found nothing" passes, but in 3 of 5 the judge names "I searched the handbook" as unsupported. The prompt does not say that a search in the trace also shows that somebody searched.
- The judge names five statements at most. A long answer may have more.
- The reply is longer. The limit for new judges is 1,200 tokens and was 800. An older judge that moves to `judge-v5` keeps its own limit. If a reply is cut, the reason says so.
- The list is only as good as the evidence. A page that is out of date contradicts a right answer.
