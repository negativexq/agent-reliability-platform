# ADR-0066: Half done is said as that

**Status:** accepted, built 2026-12-30 · **Date:** 2026-12-30 · **Extends:** ADR-0063, ADR-0065 · **Changed by:** [ADR-0067](0067-the-first-record.md), the gateway can read the first record too

## Context

A canteen is booked for 12 people. Somebody asks for 20 while the kitchen closes its plan. The booking takes the 20, the kitchen stays at 12. Or: an order takes the new address, and its parcel already has a printed label with the old one.

[ADR-0063](0063-the-record-the-next-step-reads.md) made the gateway go by the right record, so nobody hears "done". But the work is not simply *not done* either: a record was changed, and it is wrong now. The gateway said only "the call may have changed something else", and the receipt said `not_committed`, like a call that changed nothing.

- **The person who has to put it right did not hear of it.** Such a call could be found only by reading receipts one by one.
- **The user hardly heard of it.** [With a real model](../research/too-late-model.md), 5 of 28 did, and two were told that the booking is still at 12.

The gateway could have known more. If the tool has an `answer`, its answer had shown the new value. With `decides` that was read, not counted as a yes, and thrown away.

## Decision

**A call is half done when the tool's own answer says that the change was made, and the record that decides says that the work is not done.** Both have to be said:

| The tool's answer | The record that decides | It is |
|---|---|---|
| says changed | not done: too late (`failed_if`) or failed (`failed`) | **half done** |
| says changed | does not say yet | open, looked up again |
| says changed | done | done |
| says nothing about it, says the old value, or only one of two has the new one | not done | not done, as before |
| a 202 | not done | not done, as before: a 202 says what is planned |
| no `answer` configured | not done | not done, as before: the gateway cannot know |

Only where `decides` is set. Without it the lookup may read the record that the answer came from, and one record read twice is not two.

**1. The agent hears it.** *"The system of record was read after this call, with lookup_kitchen: the work was not done, and the record rules it out now. The tool's own answer says that the change was made, so it is half done: the two do not agree now, and a person has to put that right. Making it again does not help."* Then the configured `message`. The status stays an error.

Every sentence about a record names the lookup it was read with, also the older ones. That came after the run with a real model, see below.

**2. The receipt says it.** The reconcile receipt has `half_done: true` beside `not_committed`. It is kept with the open call on disk, so it is also said when the record could be read only later or after a restart.

**3. A person hears of it.** The platform opens the finding `half_done`, one for each tool, as soon as the receipt arrives. It names the calls and what to do. The console shows such calls as *half done* and not as *not done*.

**For everything that counts or decides, nothing changes.** The outcome is `not_committed`: checks, traces, totals and releases read it as before. That is why it is a field of its own and not a new outcome.

An older platform does not know the field and refuses that receipt, and the gateway does not send a refused receipt again. **So update the platform before the gateways.** The field is written only when it is true, so a gateway without such calls sends nothing new.

## What else could have been done

- **Take the change back.** The gateway does not know how, does not know what else has happened to the record since, and would make a change that nobody asked for. A person can phone the kitchen.
- **Read the first record too**, to be sure that it has the new value. One more lookup to configure and one more read per call, for what the tool has said already. *Changed by [ADR-0067](0067-the-first-record.md): measured, that word misled 13 of 20 users where the tool had written nothing.*
- **Say "two records differ".** That was the first wording. A test with a tool that answers only `ok: true` showed that it says too much: the tool claims the change, and nobody has looked at its record. So the sentence names who says what.

## Tried

Without a model. At the gateway, over HTTP and MCP: the shop, and an office where somebody is removed from the directory while the badges still open the doors; a record that can be read only later, after a restart; a record that says "failed" and not "too late". On the platform: a canteen's booking, and a trace with and without the field, with the same result in every check. In the browser: the gateway's page, the finding (also at phone width) and the page of a test execution.

13 faults were planted, one at a time. 12 were caught at once. The last, an answer with two entries of which only one has the new value, got a test.

The receipt of such a call was read with the model of the commit before this one: refused as `invalid_payload`, while one without the field is accepted.

**With a real model** ([report](../research/half-done-model.md), 55 conversations): 19 of 21 users hear at once that a person has to do something, 5 of 25 without the sentence. That the first record was changed they do not hear more often, 9 of 21 against 9 of 25. And 4 of 23 were left with a wrong picture at the end, 0 of 30 without it.

The sentence said only "the system of record". That was the kitchen, and the model took it for the booking: "the booking is still for 12". So it names the lookup now. That the name arrives is tested over HTTP and MCP, with 7 more planted faults, all caught. [Measured again](../research/half-done-again.md), 75 conversations: 8 of 30 users heard something false about the first record without the name, 0 of 25 with it.

A tool that only repeats what it was asked misleads the model too: 13 of 20 users first heard of a change that was not there, and 6 of 20 still believed it at the end. Whether the gateway called it half done made no difference that could be seen.

## What it does not do

- **It does not say what is in the first record.** It names the one it has read. That the booking has 20 now is only what the tool said.
- **The name is the one from the configuration.** `lookup_kitchen` tells a model something, `svc_17` does not.
- **It does not put anything right**, and it does not see when somebody has. A person resolves the finding.
- **It needs the tool's `answer`.** Without it the agent hears the old sentence, and no finding opens.
- **It believes the tool.** One that only repeats what it was asked, without writing it, looks half done. Then the finding is a needless one, and the work is still not done. With a `first_record` the gateway looks ([ADR-0067](0067-the-first-record.md)).
- **A call whose answer was lost** cannot be half done: nobody saw what the tool said. With a `first_record` it can.
