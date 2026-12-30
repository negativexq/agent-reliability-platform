# ADR-0067: The gateway reads the first record too

**Status:** accepted, built 2026-12-30 · **Date:** 2026-12-30 · **Changes:** [ADR-0066](0066-half-done.md), its option "Read the first record too"

## Context

A canteen is booked for 12 people and somebody asks for 20. The tool answers "20 people" and writes nothing. The gateway reads the kitchen's plan, which is closed, and does not read the booking. So it says that the work is half done, because the tool said so. It is not: nothing was changed.

ADR-0066 knew that and left it: reading the booking as well would be one more lookup *"for what the tool has said already"*. Then it was [measured](../research/half-done-again.md):

- 13 of 20 users first heard that the booking has 20, and **6 of 20** still believed it at the end.
- Those six are exactly the ones whose agent did not read the booking again. **All 50 agents that read the first record again ended with a true answer.**

So the reading is worth it, and it should not depend on whether the model thinks of it. What the tool has said is no proof of what it has done. That is the rule the gateway already has for "done" ([ADR-0063](0063-the-record-the-next-step-reads.md)), and now it holds for "half done" too.

## Decision

A tool can have a `first_record`: the record that it writes itself, beside the one that decides.

```yaml
change_people:
  answer: {field: booking.people, done: ["{people}"]}
  reconcile:                       # the kitchen: the next step reads it
    tool: lookup_kitchen
    decides: true
    # …
  first_record:                    # the booking: this tool writes it
    tool: lookup_booking
    args: {booking_id: booking_id}
    found: id
    status: {field: people, done: ["{people}"]}
```

**It is read only when the record that decides says that the work was not done.** Work that is done, or not decided yet, costs nothing more.

| The first record, read after the call | Half done? | What the agent hears |
|---|---|---|
| shows what the call asked for | **yes**, whatever the tool said, also without an `answer` | "lookup_booking shows what the call asked for, and lookup_kitchen does not. So it is half done, and a person has to put that right." |
| does not show it | **no** | "The tool's own answer says that the change was made, but lookup_booking was read after the call and does not show it." |
| could not be read | as before: only if the tool said that it made the change | "Only the tool's own answer says that the change was made: lookup_booking could not be read. As far as is known it is half done, and a person has to put that right." |

If the tool did not say that it changed something, the sentence does not say so either.

**An answer that the record contradicts is not passed on.** If the tool said that it made the change and the first record does not show it, the agent gets an error in place of the tool's answer, `not_done` over HTTP and an error result over MCP, and the sentence. Before that it got both, and [4 of 20 users](../research/first-record.md) heard the tool's false word all the same. The receipt keeps the digest of what the tool said. In the other two rows the answer goes out as it is: nothing that was read speaks against it.

**The sentence says what the record shows, and not who wrote it.** The booking may have had 20 before the call. Then the booking and the kitchen do not agree all the same.

**"Not half done" is not signed at once.** A record can be a moment behind. The agent hears what is there now, and the call is kept on disk until `settle_s` has passed since it was sent. Then both records are read once more and the receipt is signed, once. A restart does not lose it. Nothing else waits: the agent gets the same error and the same sentence about trying again, and a total gets back at once what it got back before. If it is half done after all, an agent that can ask [what became of its earlier calls](0070-what-became-of-an-earlier-call.md) hears that too.

- At that last look the first record has the change: half done, and a person hears of it.
- By then the record that decides shows the work as well: the agent tried again, or a person put it right. That says nothing about this call, so it is not half done.
- It cannot be read then: what the tool said counts, as in the table. It may have been behind before.

**While the agent waits,** the look takes only what is left of the tool's `timeout_s`. If that is not enough, the record counts as not read.

**A lost answer** is looked up in the background, and the first record with it. So the receipt and the finding are right, although the agent could hear nothing. With `args_from_answer` there is then nothing to ask by, and it counts as not read.

**The receipt** has the second reading as evidence, only when there was one: `first_record` with the tool, the status, the digest of the answer, and `shows` (`true`, `false`, or `null` if it could not be read). The outcome stays `not_committed`. Checks, traces, totals and releases read the call as before.

An older platform refuses a field that it does not know, and a refused receipt is not sent again. **Update the platform before the gateways.**

**Refused when the gateway starts:** `first_record` without `decides: true`, a lookup that does not only read, one that is the tool itself, arguments that the lookup does not take, and secret arguments, as for `reconcile`. Also a `first_record` that asks for the same as `reconcile`, even through a tool with another name: one record read twice is not two.

**Without `first_record` nothing changes.**

## What else could have been done

- **Tell the model to look again.** 50 of 75 did so by themselves. A sentence in the prompt [helps often and is no guarantee](../research/fact-refresh.md#does-the-model-look-again-by-itself).
- **Pass the answer on and say it in stronger words.** That leaves the model to choose between two things that contradict each other, and the gateway knows already which one was read.
- **Take only the wrong field out of the answer.** What is left was said by the same tool about the same change, and nobody has looked at it.
- **Say nothing until the record has settled.** The agent would wait up to a minute, and a person with it.
- **Take a record without the field for "not changed".** Then one wrong name in the configuration would hide every half done call. It counts as not read, and the log names the field. A field that is there and empty is "not changed".
- **Sign "not half done" at once and correct it later.** Two receipts that contradict each other, and a finding that comes after somebody has read the first.
- **Let `reconcile` have a list of records.** One of them decides and the other never does. In a list that would be easy to get wrong.

## Tried

Without a model, over HTTP and MCP: the three results, each with a tool that says that it made the change, one that does not, and one that is not asked; a record that is behind; a restart while it waits; a gateway that is killed before the answer; a lost answer; a retry that works while the first call still waits; a tool that takes 1.2 of its 2 seconds, and a first record that would take five. For a shop's orders and parcels, and for an office where an account is removed and the badges still open the doors. On the platform: a finding in the first case and none in the second, with the same result in every check.

27 faults were planted, one at a time, and all are caught now. The first round let four through: two showed that a piece of code was not needed, and it was taken out; for one a test was added, and for one a test that had proved nothing was put right.

Seven more were planted for the answer that is not passed on: never taken back, taken back in each of the other cases, the status lost, an MCP result that is no error or still has its structured part. All seven are caught.

**With a real model**, before the answer was held back ([report](../research/first-record.md), 50 conversations, 160,649 tokens): the tool says 20 and the booking stays at 12. In the first reply 18 of 20 users heard the false 20 without the reading, 4 of 20 with it, and at the end 6 against 1. Where the booking really had 20, 10 of 10 heard so at once.

**And with the answer held back** ([report](../research/held-back.md), 74 conversations, 290,750 tokens), in the canteen and in an office where an account is said to be removed and is not: 6 of 38 users first heard that the change was made when the agent got the tool's answer too, 0 of 36 when it did not. That is likely more than chance and not certain. The agents did not try more often.

## When there is only one record

Added later on the same day. Many tools write the record that decides themselves. `move_meeting` writes the meeting, and there is no second one. Nothing can be half done there, and the gateway did not know that: a tool that said "moved" of a cancelled meeting was signed as `half_done`, and a person was called for nothing.

- **`first_record: same`** says that the tool itself writes the record that decides. That one has been read already, so it costs nothing more. The call is not half done. The agent hears "The tool's own answer says that the change was made, and this record does not show it", without the tool's answer.
- **The tools with neither are named**, in the log at the start and in every checkpoint (`work_not_shown.first_not_said`), and the console shows them on the gateway's page. Named are only those whose record can say "not done" of a call that was answered (`failed`, `failed_if`). For the others such a call stays open and is never half done, so the line would ask for something without an effect.
- It is a line and no error, and no release is stopped by it. A gateway cannot know which records a tool writes. Somebody has to say it, and until then only the tool's word counts.

The receipt has no new field. The checkpoint has, so the platform is updated before the gateways, as before.

Tried over HTTP and MCP, with a record that rules the work out at once and with one that does so only after the agent has its answer. 11 more faults were planted, and all were caught.

## What it does not do

- **Without a `first_record` the gateway still believes the tool.** It names the tools for which nobody has said it.
- **`first_record: same` is taken as it is said.** If the tool does write a second record, what is half done is not found.
- **Without an `answer` nothing is held back.** The gateway then does not know what the tool claims, and cannot say that a record contradicts it. The sentence is there all the same.
- **The deployment's `observer` has read the answer by then.** It is asked when the answer comes, before any record is read. A fact taken from the answer of a tool that changes something is that tool's word.
- **It does not make sure that the model tells the user.** It only takes away what contradicts the sentence.
- **It puts neither record right.** A person does, and resolves the finding.
- **It does not say who changed the first record.** If it had the value before, or somebody else wrote it, the call reads as half done as well. For the person who has to put it right that is the same work.
- **If both records are read wrongly, it is wrong.** The gateway cannot know that `lookup_booking` reads a copy that is an hour behind. `settle_s` has to be longer than that.
- **If the record that decides cannot be read**, nothing is said about the first one either: the call stays open.
