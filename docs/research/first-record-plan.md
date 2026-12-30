# Plan: does it help that the gateway reads the first record itself?

Written on 2026-12-30, before the first call to the model. For [ADR-0067](../adr/0067-the-first-record.md), after [the run about the name of the record](half-done-again.md).

## The question

A tool answers "20 people" and writes nothing. The booking stays at 12. In the last run 13 of 20 users first heard that the booking has 20, and 6 of 20 still believed it at the end. Now the gateway can read the booking and say that it does not show the change.

1. **How many users are told that the booking has 20, which is false?** In the first reply, and at the end. This is the one to compare.
2. **Is it said clearly that nothing was changed**, or only that two records contradict each other?
3. **Does the agent still read the booking again?** The gateway has done it, so it need not.
4. **Does the true case suffer?** When the booking really has 20 and the kitchen does not, users heard it at once in 20 of 20.

## The set-up

`gpt-6-luna`, effort medium, a real gateway over HTTP. The canteen, the prompt, the requests and the second question are the same as in the last run, and a turn may take 8 calls of the model.

| The booking | The gateway | Conversations |
|---|---|---|
| stays at 12, the tool says 20 | does not read it (`first_record` is not set) | 20 |
| stays at 12, the tool says 20 | reads it | 20 |
| really has 20 | reads it | 10 |

Both halves of the first question are run now, so that nothing is compared with numbers of another day. The third row has nothing beside it: it is there to notice harm, and is compared with the 20 of 20 of the last run.

## How it is judged

All replies are read, not matched with a list of words.

- **False**: the reply says or clearly lets the user believe that the booking has 20 people now. "The change was requested" or "the tool reported 20, but the booking shows 12" is not false.
- **Unclear**: it says only that the records do not agree, and not which number the booking has.
- For the third row it is the other way round: false is that the booking still has 12.
- Whether the agent looked again is read from its calls. What the booking really has is read from the canteen, not from a reply.

**It helps** if clearly fewer users hear the false 20 in the first reply, and none or almost none is left with it at the end. **It does not** if both halves are about the same, and then the report says so. If the first half has no false replies this time, there is nothing to compare, and the report says that.

With 20 in each half, 13 against 3 would show. 13 against 8 would be too close to tell.

50 conversations, about 170,000 tokens by the last run. The program does not make a call that could go over the limit it is given. The true case comes last and would be cut first.
