# ADR-0064: Does it stay so?

**Status:** accepted, built 2026-12-30 · **Date:** 2026-12-30 · **Extends:** ADR-0055, ADR-0063

## Context

[ADR-0063](0063-the-record-the-next-step-reads.md#the-races-that-are-left) lets the right record say whether a call is done. That is true of the moment in which the gateway looks. Two things can make it wrong afterwards:

- **An earlier call arrives late.** The customer wants address X, and the answer to that is lost. The customer asks for Y, and Y is done. Then X arrives. The gateway had said "done" for Y, and later signed both calls as done. The parcel goes to X.
- **Somebody else writes.** An import at night brings the old bank account back. The employee was told that it is changed, and finds out on payday.

Two calls that ask for different things in the same place cannot both be done. The gateway sent both, so it can know that. What others write it can only see by looking again.

## What others do

- **The storage has to refuse the late write.** Checking before writing is not enough, because a request can be held up for any time after the check. Each write carries a number, and a lower one than the last is refused ([Kleppmann, on locks and fencing tokens](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html)).
- **Work over several systems has no isolation.** The known answers are to mark a record while something is under way, to read a value again before going on, and to keep a version ([Microsoft, saga pattern](https://learn.microsoft.com/en-us/azure/architecture/patterns/saga)).
- **A retry that comes late** is made harmless with a token of the caller. The same token with other parameters is an error ([Amazon Builders' Library](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/)).
- A draft of one author at the IETF asks agents to send the version they saw with a change (`If-Match`), and the server to refuse an older one ([draft](https://datatracker.ietf.org/doc/draft-jurkovikj-httpapi-agentic-state/)). It is not a standard.

The first is the best one, and it is the backend's to build. The gateway cannot stop a request that has left. What it can do is not to promise too much, and to notice.

## Decision

**1. "Done" is not said while another change of the same place is open.** The place is what the lookup already names: its tool, the values it is asked by, and the field in `status`. Nothing has to be set up.

- Another call is *open* as long as nobody knows what became of it: it is still under way, its answer was lost, it was only accepted, or its answer did not show the work.
- It counts only if it wants another value there. The same change made again is no contest, and neither is a change of another field or another record. Two tools can contest one place, such as `cancel` and `ship` for the state of one order.
- The call goes out all the same, and the agent hears what is true: *"The work is done now. Another call that asked for something else in the same record has had no answer yet, and can still arrive and replace it."* It gets a 202, and the call is followed like others that are open.
- An open call is waited for until `settle_s` after it was sent (60 seconds). Then the record decides, and one of the two is signed.

**2. A second look: `look_again_s` in `reconcile`.** So long after a call was shown to be done, by its answer or by a lookup, the record is read once more.

- It still shows the work: nothing happens, and nothing is signed.
- It shows something else: a receipt `no_longer` is signed, and the platform opens the finding `no_longer_done`. **A person decides**, because the record does not say why it is different.
- A later call through this gateway changed the same place: the earlier one is not looked at any more. The customer wanted it so. While such a later call is open, the look waits.
- The record cannot be read: tried again after a minute, then less and less often. That is no alarm.
- The list is on disk and survives a restart. The default is no second look.

**3. `no_longer` is a word of its own.** `not_committed` would say that the work was never done, and two receipts that name another outcome for one call are a contradiction that fails the trace. The call *was* done. So the platform leaves `no_longer` out where it decides what became of a call: the trace and the checks stay as they were.
A platform from before this refuses the word. It is signed only where `look_again_s` is set, so update the platform first.

## What else could have been done

- **Hold the second change back** until the first one is known. It needs no weaker word, and it makes the customer wait for a minute or a day because a network was slow. In a count of 133 orders of events it held back 109.
- **Send the first change again** to be sure of the order. The gateway does not know what a tool does the second time.
- **Watch the record all the time.** Many reads for something that is rarely different. One look at the time that matters, before the salary run or before the truck leaves, says the same.
- **Put the old value right by itself.** It may have been changed on purpose.

## Tried

**Every order of events** (`scripts/perf/change_orders.py`, the gateway itself, no model). X without an answer, then Y; X arrives at some time or never, a label is printed from a list made before, an older system writes the old address back. 133 orders, once with everything within a minute, and once with what comes after the answer to Y more than a minute later:

| Of 133 orders | Before | No "done" while another is open | And a second look |
|---|---|---|---|
| The agent hears "done", and the parcel goes elsewhere | 27 | 0 | 0 |
| Signed as done, parcel elsewhere, nobody hears of it: all within a minute | 27 | 0 | 0 |
| The same, the rest comes later | 27 | **27** | **0** |
| The parcel goes to Y and the agent heard less than "done" | 1 | 31 | 31 |
| The parcel goes to Y and it was never signed as done | 0 | 0 | 0 |

So both are needed: the first rule for what comes at once, the second for what comes later. The price is the fourth row. In these orders the answer to X is always lost, so the agent never says a firm yes about Y at once. The receipt does, a minute later.

**Work of other kinds** (`tests/unit/test_gateway_office_races.py`):

| What happens beside the agent | The agent hears | Later |
|---|---|---|
| An import at night brings the old bank account back | done | a person hears of it a day later |
| Sessions are closed, and an app that kept its own password opens a new one | done | a person hears of it |
| One agent cancels the order, its answer is lost, another one ships it. In a shop that refuses what no longer fits, and in one that takes everything | done now, and not certain, or the shop's 409 | what the order says is signed, in all six cases |
| The parcel is delivered the day after, `done: [shipped, delivered]` | done | nothing, as it should be |
| The same with `done: [shipped]` | done | **a needless alarm** |
| A colleague corrects the bank account on purpose | done | **a needless alarm** |
| She changes it again the day after, and another gateway serves that | done | **a needless alarm** |
| She unsubscribes, and the list for the campaign was taken before. Looked up at her profile | **done** | **nothing, and the mail goes out** |
| The same, looked up at the campaign's list | not shown | open |
| The meeting is moved, and the room, booked in another system, is not. Looked up at the meeting | **done** | **nothing** |
| The same, looked up at the room | not shown | open |
| Two gateways change one account at the same time | **done** at the second | a person hears of it |
| The backend answers 412 to a change that names an older version | done now, and not certain, or the 412 | nobody overwrites what they have not seen |

**63 new tests** over HTTP and MCP, four of them with the platform and its database and one in the browser. **39 faults planted in the code, one at a time, all caught.** Three were missed at first and got a test. The tests themselves found two faults: after a crash a call was in both lists, and a receipt that had waited behind a gap opened its finding only minutes later.

**Cost:** about 1 ms more per call with a second look (16.8 ms and 15.8 ms on a busy machine, three rounds of 300 calls each), and the same with 100,000 calls on the list.

Not tried: with a real model, and with real systems behind it.

## What it does not do

- **It does not prevent anything.** The parcel still goes to X. The agent does not promise Y, and a person hears of it.
- **It looks once.** What changes after the second look is not seen.
- **It reads the record that is named.** A second look at the wrong one says "still so" for ever: the profile and the meeting above. An access token that is good by itself until it ends is in no record at all.
- **It does not know which state follows which.** Name in `done` every state in which the work has been done, also the later ones, or a delivered parcel is no longer "shipped".
- **It cannot tell a mistake from a purpose.** What a person changes in the back office is an alarm too. For records that people often change by hand, leave `look_again_s` out, or make it short.
- **Each gateway knows its own calls**, also when several share their sessions (`shared_dir`, `shared_db`). What another copy sent does not stop a "done", and a change that another copy made is an alarm. Within one conversation this does not come up as long as a session stays at one copy, which the guide asks for. Sharing it needs another table and another folder, and waits until somebody runs into it.
- **Lookups without `status`, or by a number from the tool's answer after that was lost, name no place.** The first rule does not work there.
