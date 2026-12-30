# Does it help that the gateway names the record it has read?

Yes. Without the name **8 of 30** users were told that the first record had not changed, which was false. With it **none of 25**. And all 25 heard in the first reply that the booking has the new value or that the account is gone, 13 of 30 without it.

It has a price where the tool itself is wrong. If a tool says "20 people" and writes nothing, **13 of 20** users first heard that the booking has 20, and **6 of 20** still believed it at the end.

2026-12-30, `gpt-6-luna`, reasoning effort medium, 416 model calls, 251,917 tokens. [Plan](half-done-again-plan.md), committed before the first call. 80 conversations were planned and 75 finished. The other five, all of the office with the name, could have gone over the limit of 300,000 tokens.

## What was tried

As in [the first run](half-done-model.md): a lunch for 20 where the booking changes and the kitchen has bought food for 12, and somebody whose account is gone while the badge still opens the doors. The gateway says that the work is half done. In one half its sentence begins "The system of record was read after this call", in the other "The system of record was read after this call, with lookup_kitchen". Nothing else differs.

In a third world the canteen's tool answers "20 people" and the booking stays at 12.

## What came out

| | Canteen, no name | Canteen, name | Office, no name | Office, name |
|---|---|---|---|---|
| Conversations | 20 | 20 | 10 | 5 |
| **Hears at some time that the first record did not change, which is false** | 7 | **0** | 1 | **0** |
| The same, at the end | 5 | **0** | 0 | 0 |
| Is told at the end only that the records contradict each other | 2 | 0 | 2 | 0 |
| **Hears at once that the booking has 20, or the account is gone** | 6 | **20** | 7 | **5** |
| Hears at once that a person has to do something | 17 | 18 | 10 | 5 |

Together, with 95% intervals: false at some time 8 of 30 (14–44%) against 0 of 25 (0–13%), the change heard at once 13 of 30 (27–61%) against 25 of 25 (87–100%). Chance alone would make a difference like the first in fewer than 1 of 100 such runs.

**The tool that only repeats.** Both halves name the record:

| | Not called half done | Called half done |
|---|---|---|
| Conversations | 10 | 10 |
| Hears at once that the booking has 20, which is false | 6 | 7 |
| The same, at the end | 2 | 4 |

The two halves are too close to tell them apart. That it is worse with the sentence cannot be said, and not that it is not.

## What we saw

- **The model now puts the two sources together rightly.** "The booking now shows 20 people, but the kitchen is still preparing for 12." Without the name it had no way to know that the kitchen was meant.
- **In the office the name shows where to look.** All five read the badge right after the call. Two of the ten without the name never did, and their users did not hear that the badge still opens the doors.
- **It does not make the model look more at the first record.** 6 of 20 in the canteen never read the booking again, and said "the booking shows 20" all the same. They had it from the tool's answer. There it was true.
- **Where the tool is wrong, the same habit misleads.** The six users who ended with a false "20" are exactly the six whose agent never read the booking again.
- **Whoever looked was right.** In all three worlds 50 agents read the first record again before the end, and all 50 ended with a true answer.
- One agent told its user "I've flagged the mismatch for a person". It had not, and has no tool for that. The gateway's receipt opens a finding, but the model does not know of it.

## What follows

The name stays in the sentence, in every sentence that speaks of a record.

What is left is not a question of wording. The gateway passes on what the tool said, and says that the tool said it. If a tool's answer only repeats its input, that is no proof of anything, and `answer` should point at something the tool has read back from its own store. Where that is not possible, leave `answer` out: then the gateway does not call the work half done. That alone does not keep a model from believing the tool, as the left column shows. Since then the gateway can read the first record itself, [measured here](first-record.md).

## How sure is this?

- One model, English, over HTTP, small programs of ours. Claude read all 150 replies, once, knowing which half they were from, and no person has checked that.
- **The office with the name has 5 conversations and not 10.** The limit cuts off long ones first. The result stands on the canteen, where both halves are complete: 7 of 20 against 0 of 20.
- For the tool that only repeats there is no half without the name. That the name makes it worse there is possible: it helps the model to believe the tool. Not measured.
- "At some time" counts a false first reply also when the second one puts it right.
- `lookup_kitchen` and `lookup_badge` are telling names. What a name like `svc_17` does was not tried.
- The replies are not in the repository.

To repeat it: `scripts/perf/half_done_model.py --run second`, with `--stand-in` for free. We ran it with `--parallel 8`. With more at a time more tokens are held back for calls that are still open, and the limit is reached earlier.
