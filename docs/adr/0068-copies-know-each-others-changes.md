# ADR-0068: The copies of a gateway know each other's changes

**Status:** accepted, built 2026-12-30 · **Date:** 2026-12-30 · **Changes:** [ADR-0064](0064-does-it-stay-so.md), its limit "Each gateway knows its own calls" · **Builds on:** ADR-0041, ADR-0046

## Context

An employee asks for a new bank account, TR-1. The answer is lost on the way. She asks for TR-2 instead, and another copy of the gateway serves that. TR-2 is written, the record shows it, and the agent says "done". Then TR-1 arrives. On payday the money goes to TR-1.

One gateway by itself does not say "done" there ([ADR-0064](0064-does-it-stay-so.md)): it knows that TR-1 is still open. Two copies did not tell each other. They shared the limits of a session ([ADR-0041](0041-several-gateways-one-session.md), [ADR-0046](0046-sessions-in-postgresql.md)) and not this.

It went wrong the other way too. She changes the account today, and again tomorrow through the other copy. The first copy looked a second time, found another number and called a person, for something that she wanted.

ADR-0064 left it "until somebody runs into it", because a session should stay at one copy. That is not enough: the two calls can belong to two conversations, or to two people.

## What others do

This is an old question with known answers, and each has a price:

- **Lock the record until the work is known.** A lock in a database ends with a crash or with a time limit, and the work may arrive after that ([Kleppmann](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html)). Here a lost answer would hold everybody up for a minute.
- **Mark a record as being changed**, so that others know that it is not final. The saga literature calls it a *semantic lock* ([Microsoft](https://learn.microsoft.com/en-us/azure/architecture/patterns/saga)). It stops nobody by itself. It lets the others know.

The second is what is needed here, because the gateway only wants to know what it may say.

## Decision

**Copies that share their sessions share their changes too.** Nothing new has to be set: it is on with `shared_dir` or `shared_db`, for every tool whose `reconcile` has a `status`. Other tools cost nothing more.

1. **A change is announced before it leaves**, and the others are asked **after** its answer has come. So of two changes at the same moment at least one sees the other. Often both do, and then both agents hear "done now, and it may not stay". The wrong side would be that neither does.
2. **It is taken back when it is known what became of it.** If nobody can say, it counts until it can no longer arrive: the tool's timeout and `settle_s`. So a copy that was killed holds nobody up for longer than that.
3. **A change that was done is remembered** for as long as a copy may still look a second time at an earlier one: the longest `look_again_s` of the tools with that lookup, and a day more. If no tool looks again, nothing is kept.

| The other copies cannot be told or asked | What happens |
|---|---|
| before the call leaves | It does not leave: 503 `sessions_unavailable`, as for the session itself |
| after the tool has answered | The agent hears that the work is done now and that nobody can say whether it stays. It gets a 202, and the call is looked up later. It waits 2 seconds at most |
| when it is known what became of the call | The others count it as open until it could no longer arrive |
| at the second look | It is made later. That is no alarm |

What is not known is not said to be done. That is the rule for all four.

**What is written down names nobody.** The place and the value are hashed with a key made from `user_key`, which only the copies have. A row is: which call, which place, which value, when it was sent, until when it counts, and whether it was done. In the folder that is one small file for each place, under `changes/`. In PostgreSQL it is the table `agentrel_gateway_changes`, which goes by the clock of the database.

## What else could have been done

- **Send all calls for one record to one copy.** The balancer would have to know what a record is, for every tool.
- **Hold the second change back** until the first one is known. Refused in ADR-0064 for one gateway, and for the same reason here.
- **Ask the platform.** It has all receipts, and has them later. The gateway has to answer now, and also while the platform is away.
- **Keep all changes for ever.** Then nothing has to be worked out. But the table would grow with every call, for something that nobody reads.

## Tried

**Every order of events**, with X through one copy and Y through the other (`scripts/perf/change_orders.py --copies`). 133 orders, everything within a minute:

| Of 133 orders | One gateway | Two copies, before | With a shared folder | With PostgreSQL |
|---|---|---|---|---|
| The agent hears "done", and the parcel goes elsewhere | 0 | **27** | 0 | 0 |
| Signed as done, and the parcel goes elsewhere | 0 | **27** | 0 | 0 |
| It goes to Y, and the agent heard less than "done" | 31 | 1 | 31 | 31 |

Two copies that share are now as careful as one gateway, and pay the same price for it. When the rest comes more than a minute later, all four sign 27 wrong ones, and the second look finds every one of them (ADR-0064).

**Work of other kinds** (`tests/integration/test_gateway_copies_open_changes.py`), each with the folder and with PostgreSQL: a bank account that is changed twice, on one day and on two; an order that one copy cancels and the other one ships; the same change asked for twice; an import that brings an old value back; a copy that is killed while its call is under way; a database that goes away between the change and the question. Four processes write to one place at once, and nothing is lost. Without the lock the same test loses some.

**27 faults were planted in the code, one at a time.** 26 were caught. The one that was missed is a real case: the same change asked for twice, where the *first* one is known *last*. It would have hidden an alarm. It has a test now.

**Cost** (`scripts/perf/open_changes.py`): the gateway's own time for one call, in front of an office that answers at once. One Mac with 8 cores, PostgreSQL 17 in Docker:

| Median (p95), ms | One at a time, before | after | 16 at once, before | after |
|---|---|---|---|---|
| A change with a record, one gateway | 1.7 (1.9) | 1.8 (2.1) | 18 (21) | 18 (21) |
| … with a shared folder | 1.8 (2.0) | **2.6** (2.9) | 18 (21) | **30** (39) |
| … with PostgreSQL | 3.0 (3.7) | **6.1** (7.5) | 23 (30) | **35** (47) |
| A letter that nobody looks up, PostgreSQL | 2.1 (2.6) | 2.2 (2.7) | 13 (16) | 13 (16) |

So a change costs up to 3 ms more, and a reading call or a tool without a record nothing. 200 changes at the same moment all got their answer.

Not tried: with a real model, because it hears the same sentences as in ADR-0064 and one new one. Not tried on two machines with a network disk.

## What it does not do

- **It still prevents nothing.** TR-1 arrives all the same. The agent does not promise TR-2, and a person hears of it.
- **Only gateways of one agent that share.** Two agents, or two copies without `shared_dir` or `shared_db`, know nothing of each other. The platform opens a finding when copies do not share.
- **An older copy beside a new one does not announce its changes.** Update all of them.
- **With a folder the clocks of the machines have to agree.** With PostgreSQL they need not.
- **Many different changes of one record at the same moment** can all end with "not certain", also the one that stays. The receipt says a minute later which one it was.
- **An account that may not create tables** needs the new one made by hand, before the update. The SQL is in the [guide](../guides/tool-receipts.md#sessions-in-postgresql). Without it the gateway refuses every call, and its log names the table that is missing.
