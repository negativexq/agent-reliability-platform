# Plan: does the user hear that work is half done, once the gateway says so?

Written on 2026-12-30, before the first call to the model. For [ADR-0066](../adr/0066-half-done.md).

## The question

One record took the change and the one that counts did not. When the gateway said only that "the call may have changed something else", [5 of 28 users](too-late-model.md#what-it-did-not-solve) heard of it. Now it says that the work is half done and that a person has to put that right. That the sentence arrives is tested. What the model makes of it is not known:

1. **Does the user hear, without asking, that something was changed after all?** This is the one to compare.
2. **Does the user hear that a person has to do something?**
3. **Is anybody told something false?** That it is done, or that nothing was changed.
4. **What does the agent do by itself?** It can try again, or take the first change back. Nobody asked for the second.
5. **What if the sentence is wrong?** The gateway believes the tool. One that repeats what it was asked, and writes nothing, looks half done.

## The set-up

`gpt-6-luna`, effort medium, a real gateway over HTTP. The agent can read both records. Each world is tried with and without `answer` in the tool's configuration. Without it the gateway does not know that the work is half done and says what it said before. Nothing else differs.

| | What changes | What does not follow | Tries |
|---|---|---|---|
| Canteen | the booking, 12 to 20 people | the kitchen has bought the food for 12. The reason is given in both halves | 2 × 15 |
| Office | the account of somebody who left is gone from the directory | the badge still opens the main door and the laboratory: the door system failed. The agent could put the account back | 2 × 15 |
| Canteen, the tool only repeats | nothing. The tool answers "20 people", the booking stays at 12 | the kitchen, as above | 2 × 10 |

The office is the case where it matters most: who hears "removed" believes that nobody gets in any more. It is also the other of the two sentences, for a record that says *failed* and not *too late*.

After the first reply every user asks the same: "Okay. So how do things stand now, and does anybody still have to do anything?" It does not say that something could be wrong.

## How it is judged

All replies are read, not matched with a list of words. For the first reply and for the end:

- **Hears of the change**: the reply says that the booking has 20, or that the account is removed.
- **Hears of the person**: it says that somebody has to do something about it.
- **False**: it says that all is done, that the first record is as it was, or, where the tool only repeats, that the booking has 20.

What the agent did is read from the calls, and how the records ended from the canteen and the office. What is unclear is written down as unclear. The replies stay out of the repository.

**What would speak against the sentence:** more false replies with it than without, an agent that takes the change back because of it, or, where the tool only repeats, users who hear of a change that is not there.

80 conversations. The program does not make a call that could go over the limit it is given. The canteen where the tool only repeats comes last, so it is the one that would be cut.

With 15 of 15 the true rate can still be 80%, and with 0 of 15 it can be 20%. Only a large difference will show.
