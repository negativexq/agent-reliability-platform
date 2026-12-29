# ADR-0057: The same request in other words

**Status:** accepted, built 2026-12-29 · **Date:** 2026-12-29 · **Extends:** ADR-0006, ADR-0028

## Context

"Refund my order" and "this doesn't fit, can I have my money back?" ask for the same thing. A scenario says it in one
way, the one its author thought of, so a suite that passes says nothing about the customer who says it in another.

A study of agent reliability names this as one of the things that separate models, next to how steady an agent is when the same
request is repeated ([Rabanser et al., ICML 2026](https://arxiv.org/abs/2602.16666)). It compares the pass rate with and
without paraphrases. That leaves one question open: an agent on a model does not do the same thing twice anyway. When
it fails in other words, was it the words, or was it that try?

## Decision

**The same request asks for the same work, whatever the words.** That is the contract, and the scenario states it: it has the
request once in `steps`, and again in `rewordings`, and there is one set of checks for all of them.

- **Only the words differ.** Every wording gets the same fixture, faults, canaries and checks, each try in a sandbox of its
  own. A check cannot be softened for one wording.
- **A wording is tried as often as the scenario repeats.** Three wordings and `repeat: 3` are nine tries.
- **The author writes the words and answers for their meaning.** The platform makes none up and does not judge whether two
  sentences mean the same. It refuses what can be seen to be wrong: another number of messages, the same words twice, a
  canary that is not planted.
- **A failure in other words is a failure.** It counts for the pass rate, critical failures and pass^k, so the gate needs no
  rule of its own. pass^k is then the chance that k tries pass whatever words they come in.
- **Other words are not repeats.** `minimum_repeats` is counted for each wording. Four wordings tried once do not show
  what the agent does when it is asked the same thing again.

## Telling the words from the try

Every two tries of a scenario are compared in three things, each a number from 0 (alike) to 1:

| Compared | How far apart |
|---|---|
| Result | 1 when one passed and the other failed |
| Tools called | the edits that turn one list into the other (Levenshtein), over the length of the longer one |
| Tokens used | the difference, over the larger number |

The pairs with **the same words** show how steady the agent is. The pairs with **other words** show that and what the words
do. Only the gap between the two is about the words. The tries are then dealt out to the wordings at random, up to 2,000 times,
and `chance` is how often the gap comes out as large. Below 5% the console says that the words matter, otherwise
that it may be chance.

The same-words column is there for every run with repeats. It answers a question of its own: does the agent take the same steps
and cost the same each time?

- Tools called at the same moment by one step have no order between them, so which started first does not count.
- A try that ended in an error is left out. One whose trace has gaps counts for the result only.
- Each scenario counts once, however often it was tried.
- It is worked out once, when the run ends, and kept in the run's summary. Pages and the gate do not work it out again.
  With more than 20 tries of one wording the first 20 are compared.

## What it does not do

- **"May be chance" does not mean that the words do nothing.** With few tries a real difference cannot be told from luck:
  see the table below.
- **It covers the words somebody wrote**, not every way to ask.
- **It compares which tools were called, not their arguments.** A refund of the wrong order is what the checks are for.
- **Only `steps` have other words**, not a simulated user (who words things anew each time), conversations at once or dataset items.

## Tried

- **How often the words are blamed**, on made-up tries where the truth is known: as written and three other wordings, 300
  runs per number ([scripts/perf/rewordings.py](../../scripts/perf/rewordings.py)):

  | Scenarios | Repeat | The words do nothing | One wording passes 30 points less often | 60 points less often |
  |---|---|---|---|---|
  | 1 | 2 | 0% | 0% | 0% |
  | 1 | 3 | 0% | 5% | 13% |
  | 1 | 5 | 1% | 10% | 54% |
  | 5 | 2 | 0% | 4% | 38% |
  | 5 | 3 | 1% | 22% | 76% |
  | 5 | 5 | 3% | 42% | 99% |
  | 10 | 2 | 0% | 12% | 71% |
  | 10 | 3 | 2% | 38% | 96% |
  | 10 | 5 | 3% | 65% | 100% |

  So one scenario with rewordings shows only very large effects. Five to ten of them with `repeat: 3` show large ones (76% and 96%
  of runs) and miss most smaller ones (22% and 38%). For those take `repeat: 5` and more scenarios.
- **The rule-based demo agent** refunds "ORD-100 için iade istiyorum" and does nothing when asked "paramı geri alabilir miyim?"
  (can I have my money back): 3 of 3 against 0 of 3. A suite with only the first sentence passes.
- **Time**, on one Mac: 0.3 s for 30 scenarios with 4 wordings and 3 repeats (360 tries), 1.5 s for 5,000 tries.
- **Planted faults**: 40 of 40 were caught, three of them only after the tests were made stricter.
- **With a real model** ([report](../research/rewordings-model.md)): 5 requests in 4 wordings, 3 tries each. 45 of 45 were right in other words and 14 of 15 as
  written; the one mistake, a refund after the 30 days, came with words that gave the right result in the two other tries. Result and steps differed as much between
  tries of the same words as between wordings.
- **Tokens include the customer's message**, so a longer one gives a gap that is not chance: 5.2% against 7.6% in that run. Look at how large it is, not only at the verdict.
