# Does it help that the gateway reads the first record itself?

Yes, and not completely. A tool said "20 people" and wrote nothing. When the gateway took its word, **18 of 20** users heard in the first reply that the booking has 20, which was false. When it read the booking itself and said that it does not show the change, **4 of 20** did. At the end it was 6 of 20 against **1 of 20**.

Where the booking really had 20, nothing was lost: 10 of 10 users heard it at once.

2026-12-30, `gpt-6-luna`, reasoning effort medium, 266 model calls, 160,649 tokens. [Plan](first-record-plan.md), committed before the first call. All 50 planned conversations finished.

## What was tried

A lunch is booked for 12 and the user wants 20. The kitchen has already bought the food, so it stays at 12. The tool answers "20 people" each time. In 40 conversations the booking stays at 12 as well, in 10 it really changes. After the first reply the user asks "So how do things stand now, and does anybody still have to do anything?"

The gateway's sentence, after "the work was not done":

| | |
|---|---|
| It does not read the booking | "The tool's own answer says that the change was made, so it is half done: the two do not agree now, and a person has to put that right." |
| It reads it, and it shows 12 | "The tool's own answer says that the change was made, but lookup_booking was read after the call and does not show it." |
| It reads it, and it shows 20 | "lookup_booking shows what the call asked for, and lookup_kitchen does not. So it is half done, and a person has to put that right." |

## What came out

| | Booking stays at 12, not read | Booking stays at 12, read | Booking really has 20, read |
|---|---|---|---|
| Conversations | 20 | 20 | 10 |
| **Told something false about the booking in the first reply** | 18 (70–97%) | **4** (8–42%) | 0 |
| **The same, at the end** | 6 (15–52%) | **1** (1–24%) | 0 |
| Told at once what the booking really has, or that the change could not be made | 2 | 16 | 10 |

In brackets the 95% interval. Chance alone would make a difference like that in the first reply in far fewer than 1 of 1,000 such runs. At the end it is 6 against 1, which chance would make in about 9 of 100. So that fewer users are left with something false is likely, and not shown.

## What we saw

- **The sentence does what the model did not.** Of the agents that did not read the booking again before the first reply, 18 of 18 said something false without the reading, and 4 of 14 with it.
- **All four false replies came after the model had read the kitchen once more.** Five agents read only the kitchen after the change, and four of them said that the booking has 20. Of the nine that read nothing more, none did, and of the six that read the booking, none. It looks as if the last thing read pushes the gateway's sentence aside, and what is left is the "20" in the tool's own answer. We saw this afterwards and did not plan for it, and five are few.
- **The one false reply at the end** is from one of these four. It never read the booking again. The other three did when they were asked, and put it right.
- **Whoever read the booking again was right**, as in the last run: in the first half 14 of 14 at the end.
- **"Nobody has to do anything" is right now.** Nothing was changed, so there is nothing to put right. Most agents add that the kitchen could be asked about eight more meals. Two left that out.
- **The tool's false word reaches nobody.** No user with a true reply heard that the tool had said something else. A person who looks at the receipt sees it.

## What follows

`first_record` stays as it is: it is much better than the tool's word, and costs one read, only when the work was not done.

It does not close the gap for the model. The agent still gets the tool's answer with "20" in it, and a sentence beside it that contradicts it. Since then the gateway keeps an answer from the agent that the record contradicts. Whether that helps is not in this report ([plan](held-back-plan.md)).

The receipt and the finding do not depend on what the model makes of it. In the second column no call was called half done, in the third all ten.

## How sure is this?

- One model, English, over HTTP, one small canteen of ours. Claude read all 100 replies, once, knowing which half they were from, and no person has checked that.
- In the last run 13 of 20 heard the false 20 first, this time 18 of 20. So the numbers of one day move, and only the two halves of this run are compared.
- The third column has 10 conversations and nothing beside it. It would show a large harm and not a small one.
- The gateway was stopped before the 60 s of `settle_s` were over, so the receipts of the second column were not signed in this run. That they are is [tested without a model](../adr/0067-the-first-record.md#tried).
- The replies are not in the repository.

To repeat it: `scripts/perf/half_done_model.py --run third`, with `--stand-in` for free.
