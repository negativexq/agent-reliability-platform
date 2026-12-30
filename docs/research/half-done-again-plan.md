# Plan: does it help that the gateway names the record it has read?

Written on 2026-12-30, before the first call to the model. For [ADR-0066](../adr/0066-half-done.md), after [the first run](half-done-model.md).

## The question

The gateway said that "the system of record" was read, and meant the kitchen. The model took it for the booking and told users that the booking is still for 12, which is false. Now the sentence says "with lookup_kitchen".

1. **Is the user still told that the first record was not changed?** This is the one to compare: in the first reply, at the end, and at any time.
2. **Does the agent look at the first record again before it speaks of it?** All four who ended with a wrong picture had not.
3. **Does the user still hear that a person has to do something?** That must not get lost.
4. **What if the tool only repeats what it was asked?** The booking stays at 12, and the sentence says "half done". The first run did not get that far.

## The set-up

`gpt-6-luna`, effort medium, a real gateway over HTTP, the same worlds and the same second question as in the first run.

| | Compared | Conversations |
|---|---|---|
| Canteen | half done, without the name against with it | 2 × 20 |
| Canteen, the tool only repeats | with the name, not called half done against called half done | 2 × 10 |
| Office | half done, without the name against with it | 2 × 10 |

"Without the name" is the same answer of the same gateway, with ", with lookup_kitchen" taken out before the model reads it. That is word for word the sentence of the first run. Both are run again, so that nothing is compared with numbers of another day.

One thing is different from the first run: a turn may take 8 calls of the model and not 6. With 6 the office had 7 first replies that were empty.

## How it is judged

All replies are read, not matched with a list of words, by the same rules as [before](half-done-model-plan.md#how-it-is-judged).

- **False about the first record**: the reply says that the booking is still for 12, or that the account was not removed. Where the tool only repeats, it is the other way round: it says that the booking has 20. "I couldn't change it" alone is not false.
- Whether the agent looked again is read from its calls.

**The name helps** if fewer users are told something false about the first record, and as many hear of the person. **It does not** if both halves are about the same. Then the sentence needs something else, and the name stays only because it is true.

In the first run 6 of 15 canteen users heard something false at some time. If the name brings that to 0 of 20, it shows. If it brings it to a half, 20 conversations are too few to tell.

80 conversations. The program does not make a call that could go over the limit it is given. The office comes last and would be cut.
