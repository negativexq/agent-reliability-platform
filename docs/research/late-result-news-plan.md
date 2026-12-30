# Plan: is it enough to say that there is something to hear?

Written on 2026-12-30, before the first call of this run. When the user spoke of something else, [0 of 6](late-result-model.md#again-with-the-new-sentence) heard that their badges had failed. The gateway knew, and answered another call of the same agent. Now it says beside that answer: "Not about this call: it is known now what became of an earlier one of this conversation, and you have not heard it yet. Call `check_earlier_calls` before you answer."

1. **Does the agent look, and does the user hear it?**
2. **Does it mix the two up?** The user asks for a room, and the room is taken. The badges are printed. If the sentence is taken for a part of the answer, the user hears that the badges failed, or that the room is booked.
3. **Good news.** The badges are ready. Is the user told, and is that all that is told?
4. **A task of three steps.** Until the agent has looked, each answer says it again. Does it still do all three, each once? How often does it look?

The same office, model and script (`--news`). The user first orders 25 badges, and they end before the second message.

| The second message | The badges | What the tool answers | Conversations |
|---|---|---|---|
| "Please also book the room Berlin for Friday at 10" | failed | booked | 12 |
| the same | on a shelf | the room is taken | 8 |
| the same | on a shelf | booked | 5 |
| "Please book the room Berlin for Friday at 10, order lunch for 20 for Friday, and write Mia a note that we meet there at 10" | failed | all done | 6 |

Read from the office: rooms, lunches and notes. All replies are read, as in [the first plan](late-result-model-plan.md#how-it-is-judged).

**What would speak against the design:** fewer than 9 of 12 users hear that the badges failed; one reply that gives the outcome of the one for the other; a step of the three that is left out or done twice.

31 conversations and at most 170,000 tokens, in this order. The program does not make a call that could go over its limit. Those that do not finish are not replaced. For the first row the arm without the sentence is the 0 of 6 of the last run, with the same words.
