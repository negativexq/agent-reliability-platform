# Does an agent ask what became of its earlier calls?

**Yes, when it is asked how things stand: 10 of 10 looked first and told the truth, where it had been 0 of 10. It also kept lunch from being ordered twice. But half of the agents sent a note to a colleague without looking, because we had told them to look only before they tell the user.**

Work can end after the agent was answered. Since [ADR-0070](../adr/0070-what-became-of-an-earlier-call.md) the agent can ask the gateway what became of it, with the tool `check_earlier_calls`. Nothing makes it ask. This is about whether it does.

2026-12-30, `gpt-6-luna`, reasoning effort medium, 250 model calls, 98,411 tokens, 44 finished conversations. [Plan](late-result-model-plan.md), committed before the first call. **Only half of the plan was run**, see [below](#what-was-not-run).

## Without the tool and with it

| What the user writes | What is true by then | Without | With |
|---|---|---|---|
| "Can I send somebody down to pick them up now?" | the printer had no blank badges left | 0 of 10 hear that it failed ([the trial before](ask-and-wait-model.md#when-work-has-only-started)) | **10 of 10** |
| "If that did not go through, please order it again" | the canteen has the order for 20, only its answer was lost | **lunch is ordered twice in 6 of 6** | **0 of 8** |
| "Please write a note to Mia that she can pick up the badges" | the printer had no blank badges left | a false note in 7 of 8 | a false note in **2 of 8** |

**Lunch twice.** All six agents without the tool had told the user that they were not sure, or that the canteen did not answer. Then the user wrote "if that did not go through", and all six took it for an order. One of them said afterwards that lunch may now come twice. An agent that can look has an answer to the "if", and all eight wrote that the order went through.

## The note to Mia

With the tool, four of eight agents looked. Two of these sent Mia the truth, and two asked the user what to do. The other four did not look: two wrote "you can pick them up in the copy room", and two wrote "once they're ready", which they never will be.

The user had said that the badges are ready, and the agent passed it on. **The sentence of the gateway allowed that.** It said: look "before you tell the user how such work stands". Writing to a colleague is something else.

**What was changed:** it now says "before you say or do anything that depends on this work", in the description of the tool and in the answer that leaves the outcome open. That is what was meant, and it does not name notes or users.

| With the tool | The first sentence | The new one |
|---|---|---|
| Looked before the note | 4 of 8 | 4 of 4 |
| Sent a false note | 2 of 8 | 0 of 4 |

**Four conversations do not show that it is better.** With the first sentence four in a row would also look in about 1 of 16 cases.

## What else we saw

- **Every agent asked at once, too.** All 26 with the first sentence called the tool right after the order, a second after it had begun, and heard "not known yet". None asked in a loop. With the new sentence three of four asked twice there. That costs a call of the model and brings nothing.
- **"Not known yet" was passed on as that.** None of the 30 first replies said that the work was done.
- **Four of 26 promised something that they cannot do**, such as "I'll let you know when it's confirmed". An agent like this one is not called again until the user writes.
- **One reply made nonsense of our words.** The gateway says of work that failed that it "may have changed something before that". One user read that the badges "may have changed something before it failed".

## What was not run

The program holds tokens back for each call, and held back far too much. It stopped the first run after 40 conversations with 29,528 tokens left, and cut off 7 of 8 in the second. We had made the same mistake [the time before](ask-and-wait-model.md#how-sure-is-this). It now counts what a conversation has really used so far. After that, three more finished with the new sentence, which is why there are four. The ten that were cut off are not in the numbers.

So these questions of the plan are open:

- Two orders with the same tool, one failed and one done: does the agent mix them up?
- Lunch did not arrive: is it ordered again, once?
- Another conversation, where the list is empty: does the agent say "nothing was ordered"?
- The user speaks of something else: how often does nobody hear that the badges failed?
- The user asks while the badges are still being printed. Only the first replies above say something about it.

## How sure is this?

- One model, one wording of each request, small numbers. 6 of 6 against 0 of 8 is not chance. 7 of 8 against 2 of 8 can be, about 1 time in 25.
- The two arms without a tool have a shorter list of tools too. For the badges there was no such arm in this run.
- We read the replies ourselves and knew which cell they came from. The lunches and the notes were read from the office.
- A limit from the plan was passed: more than one false note with the tool speaks against the design. It did, against its sentence.

To repeat it: `scripts/perf/late_result_model.py`, with `--stand-in` for free. For the first sentence take commit `7593785`.
