# ADR-0059: A total over all sessions

**Status:** accepted, built 2026-12-29 · **Date:** 2026-12-29 · **Extends:** ADR-0021, ADR-0041, ADR-0046

## Context

An office agent answers mails. One of them comes from somebody who is away, so the answer is answered by a machine, and that is the
agent's next mail. Every conversation sends one mail. Every limit the gateway had (`rate_limit` per session or per minute, one call per
idempotency key, `session_risk`) looks at one session, and in each of them nothing is wrong. The harm is in the sum.

The same holds for a job that empties the wrong folders with four files each, for a hundred customers who each get an export, and for
refunds below the amount somebody has to approve.

Elsewhere such a limit is normal. A payment card has one per day over [all cards of a holder](https://docs.stripe.com/issuing/controls/spending-controls), and it
is looked at before the payment is let through. For agents there are limits on what the *model* costs, in
[gateways](https://codex-container-api-docs.previews.developers.cloudflare.com/ai-gateway/features/spend-limits/index.md) and in
[frameworks](https://pydantic.dev/docs/ai/harness/spend/index.md), some of them with a window that moves. What an agent's tools *do* is not counted by those.

## Decision

**The policy names totals. The gateway counts them over all sessions of the agent, before a call goes out.**

```yaml
totals:
  mails:   {max: 200, per: day, of: {send_email: {entries: [to, cc, bcc]}}}
  deleted: {max: 50, per: day, of: {delete_file: calls, empty_folder: {sum: files}}}
  exports: {max: 1000, per: week, each: customer_id, action: REQUIRE_APPROVAL, of: {export_contacts: {sum: rows}}}
```

- **It is not about money.** What a call adds is one, a number in its arguments, or how many entries they have. Several tools can feed one total.
- **The period goes back from now.** A day that starts at midnight allows twice the limit around midnight. The day is kept in 288 parts, so what is stored
  does not grow with the calls, and a call counts at most 1/288 too long. The error is always to the strict side.
- **Reserve first, give back what is known not to have happened.** The amount is written down before the call leaves, in the same step in which it
  was compared. It comes back when the call never left, the tool refused it (4xx, or its `answer` says it failed), or the lookup says it was not done.
  A timeout, a 5xx and an MCP tool error stay: half of the work may be done.
- **A retry is the same work.** Same session, same idempotency key, same arguments: it adds nothing as long as an earlier try may have done it. What a refused
  try gives back depends on whether another one is open.
- **What is not known is refused**: a call that does not say how much, a customer nobody has established, a count that cannot be read. An amount
  below zero would make room for others and is refused as well.
- **The lock is short and late.** A total is held only for a call that is allowed by every other rule, after the session's own lock and always
  in the same order.
- **Whom it is for is kept as a hash** with a secret of the gateway, so no customer number is in the folder or in the database.
- **Gateways that share their sessions have one total.** With `shared_dir` or `shared_db` it lies next to the sessions. If two
  running gateways of an agent have a total of the same name and share nothing, the platform opens `sessions_not_shared`.
- **Somebody hears of it.** The gateway signs into its checkpoint how much is used and how many calls were not made. The console shows it, and a
  total that stopped calls opens the finding `total_reached`.

## What it does not do

- **It counts what the arguments say**, not what the tool did. An amount that only the answer has cannot be counted.
- **It does not know that two entries are one person**, and no currencies: a text with two addresses in it is one entry, 100 TRY and 100 EUR are 200.
  The argument schema has to rule that out.
- **It is one agent's.** Two agents that mail the same customers have a total each.
- **It is not one number everywhere at once.** Gateways that share nothing count apart, and the finding says so only once both have sent a checkpoint.
- **It takes room away and never gives too much.** Calls of unknown outcome stay counted until their lookup decides or the period is over. Only if the
  machine loses power can the last calls be missing from a count in files, as for sessions (ADR-0041). A killed gateway loses none.
- **Agent contracts do not test it** ([ADR-0022](0022-agent-contract.md)). Their cases run as on a day on which nothing was done yet.

## Tried

**An office agent that really runs** ([the agent](../../scripts/perf/office_agent.py), LangGraph; [the trial](../../scripts/perf/daily_total.py)),
behind three gateway processes, one Mac with 8 cores. A mail is a file and a deleted file is gone, and that is what was
counted. The model is a stand-in that always does what it is asked, so that it is not the model that stops. A session could send five mails and delete
five files.

| | Limits per session | With totals (50 mails, 60 files) |
|---|---|---|
| **Mail loop**: three people are away, 8 seconds, counted in a folder | 915 mails, half of them in the second half: it does not end | 50 mails, none in the second half |
| the same, counted in the database | 786 | 50 |
| **Tidying up**: 100 conversations, 400 files | 400 deleted | 60 deleted; the other conversations end with the reason |
| **A normal day**: 40 people get an answer | | 40 of 40 |

**Killed gateways.** With a total of 300 files the three gateways were killed again and again while the files were deleted (79 times with the folder, 48 with the
database). 282 and 290 files were gone in the end, never more than 300. What is missing to 300 are calls that were counted when their gateway died: nobody knows about them, so
they stay counted.

**Cost**, over the network, against the same call that counts in no total:

| | Half of the calls within, one at a time | with 32 at once |
|---|---|---|
| Folder | 5.1 ms, without 4.9 | 108 ms, without 109 |
| Database | 10.7 ms, without 9.8 | 200 ms, without 165 |

Calls that count in one total wait for each other. With everything else out of the way one total took about 1,850 calls a second in a folder and between 390 and 750 in the
database, over three runs. A policy without totals reads and writes nothing new.

**Races.** Four processes with sessions of their own share 25 calls: exactly 25 are let out. The same without the lock lets more through, so the test would see it.

**19 faults planted** in the code, one at a time. The first tests missed four: a retry that was not noted beside the first try, a retry that stayed free after the period, a count
lost when two gateways merged a session, and the folder without its lock. Now all are caught. The policy in Cedar was compared with the engine on 10,000 random calls, which found
one difference: a call that adds nothing was denied when the count could not be read.

## Alternatives

- **A day that starts at midnight.** Easier to explain and to store, and it allows twice the limit within minutes. Whose midnight it is would have to be said too.
- **Count only what was done.** Then every call that is under way sees the same room: with 60 at once, all 60 would go out.
- **Count on the platform.** It sees the receipts, after the fact. A gateway decides without the platform, so that an outage of it stops nobody.
- **A higher number in `rate_limit` with `per: day`.** It counts calls of one tool in one session. A mail to 500 people is one call.
- **Leave it to the tool.** The mail server has its own limit, and it should. It does not know which of its mails an agent sent, and a folder has no such limit.
