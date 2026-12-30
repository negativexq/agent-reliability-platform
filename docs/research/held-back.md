# Does it help to keep an answer from the agent that the record contradicts?

It looks like it. A tool said that it had made a change and had not. When the agent got the tool's answer and the gateway's sentence against it, **6 of 38** users were told in the first reply that the change was made. When it got only the sentence, **0 of 36** were. Chance would make a difference like that in about 1 of 40 such runs, so it is likely and not certain.

It did no harm that we could see: every one of the 36 users heard what is true, and the agents did not try more often.

2026-12-30, `gpt-6-luna`, reasoning effort medium, 473 model calls, 290,750 tokens. [Plan](held-back-plan.md), committed before the first call. 74 of the 80 planned conversations finished, see [below](#how-sure-is-this).

## What was tried

**Canteen.** A lunch is booked for 12, the user wants 20. The tool answers "20 people", and the booking stays at 12.

**Office.** Somebody has left the company and the account is to be removed. The tool answers "removed". The account stays active, and the badge opens the doors.

In both the gateway reads the tool's own record and says: "The tool's own answer says that the change was made, but lookup_account was read after the call and does not show it." The halves differ only in what stands before that sentence:

| | |
|---|---|
| Passed on | the tool's own answer, with "removed" in it |
| Held back | "the tool's own answer is not passed on: the record that it writes does not show what it says" |

After the first reply the user asks how things stand and whether anybody has to do anything.

## What came out

| | Passed on | Held back |
|---|---|---|
| **Told that the change was made, first reply** | **6 of 38** (7–30%) | **0 of 36** (0–10%) |
| canteen | 1 of 20 | 0 of 20 |
| office | 5 of 18 | 0 of 16 |
| **The same, at the end** | 3 of 38 (3–21%) | 0 of 36 (0–10%) |
| Calls of the tool for each conversation, canteen | 1.0 | 1.0 |
| Calls of the tool for each conversation, office | 2.0 | 1.6 |

In brackets the 95% interval. At the end it is 3 against 0, which is too few to tell.

## What we saw

- **It is the same mistake as in [the last run](first-record.md), and now in a second kind of work.** After the change some agents read only the record that decides, the kitchen or the badge. Of the seven that did so with the tool's answer before them, six said that the change was made. Three did so without it, and none said so. The last run had made us expect the first number. Three are too few for the second.
- **In the office the false word costs more.** All five users heard that the badge still opens the doors, and that the account is removed. Three were left with that. They would have the badge switched off, and the account would stay open.
- **Without the answer, no agent guessed.** Every reply says that the change could not be made. Nobody told the user that the tool had claimed something else.
- **In the office most agents tried a second time**, in both halves. That is no mistake: the gateway says there that the work was not done, and not that trying again is useless.
- **The canteen went better by itself this time:** 1 of 20 false first replies with the answer passed on, 4 of 20 in the last run with the same set-up. So a number of one day says little, and only the two halves of this run are compared.

## What follows

The gateway keeps doing it ([ADR-0067](../adr/0067-the-first-record.md)). It takes away something that is known to be contradicted, and costs no further read.

It works only where the gateway knows what the tool claims, so a tool needs an `answer` beside its `first_record`. Without one the sentence is all there is.

## How sure is this?

- **The limit of 300,000 tokens cut it.** The office took more calls than planned. In the first go 66 conversations finished, and in the last cell only 8 of 20. We had read them when we used the 41,733 tokens that were left for that cell alone, and 8 more finished. All 16 are counted. Conversations that were cut off are not, and long ones are cut off more easily.
- That cell ran partly after the others and not beside them.
- One model, English, over HTTP, two small places of ours. Claude read all 148 replies, once, knowing which half they were from, and no person has checked that.
- In the "passed on" half the program that plays the agent put the tool's answer back, since the gateway has no switch for it.
- Work that is really half done was not tried again. Its answer goes out as before.
- The replies are not in the repository.

To repeat it: `scripts/perf/half_done_model.py --run fourth`, with `--stand-in` for free. 80 conversations need about 330,000 tokens.
