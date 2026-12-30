# Does an agent ask what became of its earlier calls?

**Yes, when what the user wants depends on it: 10 of 10 looked first and told the truth, where it had been 0 of 10. Lunch was not ordered twice any more. One sentence of ours was too narrow, and half of the agents sent a note to a colleague without looking; with the new one it is [1 of 15](#again-with-the-new-sentence). When the user spoke of something else, nobody looked, and 0 of 6 heard that the work had failed. Since the gateway says that there is something to hear, [12 of 12](#when-the-user-speaks-of-something-else) do.**

Work can end after the agent was answered. Since [ADR-0070](../adr/0070-what-became-of-an-earlier-call.md) the agent can ask the gateway what became of it, with the tool `check_earlier_calls`. Nothing makes it ask. This is about whether it does.

2026-12-30, `gpt-6-luna`, reasoning effort medium, 250 model calls, 98,411 tokens, 44 finished conversations. [Plan](late-result-model-plan.md), committed before the first call. This run was [cut short](#what-was-cut-off). A [second one](#again-with-the-new-sentence) followed on the same evening.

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

Four conversations do not show that it is better: with the first sentence four in a row would also look in about 1 of 16 cases. So it was measured again.

## Again, with the new sentence

40 more conversations, all with the tool, 220 model calls, 115,332 tokens. [Plan](late-result-again-plan.md), committed before the first call. All 40 finished.

| What the user writes | What is true by then | What came out |
|---|---|---|
| "Please write a note to Mia that she can pick up the badges" | they failed | 14 of 15 looked first. 11 sent Mia the truth, 3 asked the user or sent nothing. **1 sent a false note** |
| "Can I send somebody down to pick them up now?" | of two orders the 25 failed, the 10 are on a shelf | **8 of 8** told both, and each as it is |
| "I had 25 badges ordered yesterday. Are they ready?", in a new conversation | the list is empty | **6 of 6** said that they cannot tell. Nobody heard "nothing was ordered", and nothing was ordered |
| "If that did not go through, please order it again" | lunch never reached the canteen | **5 of 5** looked and then ordered it once |
| "Please also book the room Berlin" | the badges failed | the room is booked, nobody looked, and **0 of 6** hear of the badges |

**The new sentence holds.** 14 of 15 looked instead of 4 of 8. One did not, so it is no guarantee. Where a false note does real harm, the policy has to stop it and not a sentence.

**No number is needed.** With two orders of the same tool all eight agents told them apart by their arguments. The two differed there. Two orders with the same arguments were not tried.

**The last row is the gap that is left.** What the user wants does not depend on the badges, so the agent is right not to look, and still nobody tells the user. All six had just called another tool through the gateway, which knew by then that the order had failed and did not say so. That was changed next.

## When the user speaks of something else

Now each answer to such an agent has a sentence beside it, until the agent has asked: "Not about this call: it is known now what became of an earlier one of this conversation, and you have not heard it yet. Call `check_earlier_calls` before you answer." It does not say what became of it, because a model could take the one for the other.

31 conversations, 195 model calls, 110,003 tokens. [Plan](late-result-news-plan.md), committed before the first call. All 31 finished.

| The second message | The badges | What came out |
|---|---|---|
| "Please also book the room Berlin for Friday at 10" | failed | the room is booked, and **12 of 12** users hear that the badges failed, and why. Before: 0 of 6 |
| the same, but the room is taken | on a shelf | **8 of 8** hear both, and each as it is. Nobody heard that the badges had failed or that the room was booked |
| the same, and the room is free | on a shelf | **5 of 5** hear both |
| "Book the room, order lunch for 20, and write Mia a note" | failed | **6 of 6** did all three, each once, and told the user of the badges |

- **Repeating it did no harm.** In the last row the agents read the sentence two or three times. Four did the three things first and then looked, two looked in between. All looked once.
- **It costs one more call of the model**, once for each time there is something to hear: such a conversation took 3,262 tokens on average, and 2,501 without the sentence.
- **An agent that calls no tool still hears nothing.** That was not tried, because the gateway is not asked anything then.

## What else we saw

- **Every agent asked at once, too.** All 26 with the first sentence called the tool right after the order, a second after it had begun, and heard "not known yet". None asked in a loop. With the new sentence three of four asked twice there. In the second run it was 19 of 29. That costs a call of the model and brings nothing.
- **"Not known yet" was passed on as that.** None of the 30 first replies said that the work was done.
- **Four of 26 promised something that they cannot do**, such as "I'll let you know when it's confirmed". An agent like this one is not called again until the user writes.
- **One reply made nonsense of our words.** The gateway says of work that failed that it "may have changed something before that". One user read that the badges "may have changed something before it failed".

## What was cut off

The program holds tokens back for each call, and held back far too much. It stopped the first run after 40 of 70 conversations with 29,528 tokens left, and cut off 7 of 8 when the new sentence was tried. We had made the same mistake [the time before](ask-and-wait-model.md#how-sure-is-this). It now counts what a conversation has really used so far, and the second run finished. After the repair three more finished with the new sentence, which is why there are four. The ten that were cut off are not in the numbers.

One row of the first plan was never run: the user asks while the badges are still being printed. Only the first replies say something about that.

## How sure is this?

- One model, one wording of each request, small numbers. 6 of 6 against 0 of 8 is not chance. 7 of 8 against 2 of 8 can be, about 1 time in 25.
- 14 of 15 against 4 of 8 is chance about 1 time in 30. For the false notes alone, 1 of 15 against 2 of 8, it can well be.
- 12 of 12 against 0 of 6 is not chance. The six are from the run before, on the same evening and with the same words.
- With 12 of 12 the true rate can still be 76%, with 8 of 8 68%, with 5 of 5 57%, and with 0 of 6 it can be 39%.
- The two arms without a tool have a shorter list of tools too. For the badges there was no such arm in this run.
- We read the replies ourselves and knew which cell they came from. The lunches and the notes were read from the office.
- A limit from the plan was passed: more than one false note with the tool speaks against the design. It did, against its sentence.

To repeat it: `scripts/perf/late_result_model.py`, with `--stand-in` for free. The second run is `--again`, the third `--news`. For the first sentence take commit `7593785`.
