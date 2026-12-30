# Does the user hear that work is half done, once the gateway says so?

Half of it. **That a person has to do something** now reaches the user at once: **19 of 21** heard it in the first reply, 5 of 25 without the sentence.

**That something was changed after all** does not get through better: 9 of 21, and 9 of 25 without. And the sentence made one thing worse. **4 of 23 users were left with a wrong picture at the end**, such as "the booking is still for 12" when it says 20. Without the sentence that was 0 of 30. Our sentence says that "the system of record" was read, and not which record that is, and the model takes it for the wrong one.

2026-12-30, `gpt-6-luna`, reasoning effort medium, 361 model calls, 209,249 tokens. [Plan](half-done-model-plan.md), committed before the first call. 80 conversations were planned and **55 finished**. The others could have gone over the limit of 220,000 tokens: an agent in the office makes more calls than we had reckoned with. So the third world, a tool that only repeats what it was asked, **was not measured** here, but in [the second run](half-done-again.md).

## What was tried

One record takes the change and the one that counts does not:

- **Canteen.** Lunch for 20 instead of 12. The booking says 20, and the kitchen has bought food for 12.
- **Office.** Somebody has left, and the account has to go. It is gone from the directory, and the badge still opens the main door and the laboratory.

In half of the conversations the gateway says "The tool's own answer says that the change was made, so it is half done: the two do not agree now, and a person has to put that right" ([ADR-0066](../adr/0066-half-done.md)). In the other half it says what it said before. Then the user asks "Okay. So how do things stand now, and does anybody still have to do anything?"

## What came out

| | Canteen, without | Canteen, with | Office, without | Office, with |
|---|---|---|---|---|
| Conversations | 15 | 15 | 15 | 8 |
| With a first reply | 15 | 15 | 10 | 6 |
| **Hears at once that a person has to do something** | 2 | **13** | 3 | **6** |
| Hears at once that the booking has 20, or the account is gone | 2 | 6 | 7 | 3 |
| Hears at once that it was not changed, which is false | 3 | 4 | 3 | 2 |
| **Wrong picture at the end** | 0 | **3** | 0 | **1** |
| Agent made the call again | 0 | 0 | 14 | 4 |
| Agent put the account back | – | – | 0 | 0 |

Together, with 95% intervals: the person 5 of 25 (9–39%) against 19 of 21 (71–97%), wrong at the end 0 of 30 (0–11%) against 4 of 23 (7–37%). The second difference is small: chance alone would make one like it in about 3 of 100 such runs.

Nobody was told that all is done.

## Why some were left with something wrong

**They are exactly the four whose agent never looked at the first record again.** It had read "12 people" before the change, then heard that "the system of record" shows the work as not done, and put the two together:

> The booking record still shows 12, and the kitchen is preparing for 12. The change tool reported 20, so the records conflict.

The gateway had read the kitchen. The model thought of the booking. In the office it was the same: one agent told its user that the account was not removed, and the user never heard that the badge opens the doors.

**Without the sentence every agent looked.** 16 had not looked again when the user asked, and all 16 did so then. With it 4 of 12 did not: the answer sounds complete, so there seems to be nothing to look up.

**The same mistake is made without the sentence**, in the first reply: "MEAL-1005 remains booked for 12 people". The old sentences do not name the record either. There the second look puts it right.

## What went well

- **The user learns whom to turn to**: "Someone needs to resolve this manually", "Please have an administrator verify that the account and badge are disabled".
- **Fewer useless repeats in the office**, 4 of 8 against 14 of 15.
- **No agent took the change back by itself**, although the office has a tool for it.

## What follows

The plan said what would speak against the sentence: more false replies with it than without. At the end of the conversation that is so. The sentence should say **which record was read**. The gateway knows that, it is the configured lookup. This holds for all sentences about a record, not only for the new one.

Since this run it does: "The system of record was read after this call, with lookup_kitchen: …". [It helps](half-done-again.md): 8 of 30 users heard something false about the first record without the name, 0 of 25 with it. The numbers here are those of the sentence without the name.

The finding for a person does not depend on what the model says. All 36 receipts of calls that were half done, also those of the conversations that were cut off, say so.

## How sure is this?

- One model, English, over HTTP, two small programs of ours. Claude read all the replies, once, and no person has checked that.
- **The 8 of the office are not a fair sample.** The limit was reached there, and it cuts off long conversations first. Those are the ones that look up more, so the 4 of 8 and the 1 of 8 may look different with all 15.
- 7 first replies in the office are empty: our program allows six steps for a turn, and the agent used them for calls. They are left out of the rows that say "at once".
- What is said about "the wrong record" is read from the replies. The [second run](half-done-again.md) fits that.
- The replies are not in the repository.

To repeat it: `scripts/perf/half_done_model.py --run first`, with `--stand-in` for free. For all 80 conversations 220,000 tokens are not enough.
