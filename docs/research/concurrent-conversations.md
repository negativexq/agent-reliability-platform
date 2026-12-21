# Conversations at once: testing the gap between a check and a write

Why a scenario can hold several conversations, how likely a race is to show, and why a try without
one does not count. How to use it:
[scenario YAML](../guides/scenario-yaml.md#several-conversations-at-once). Design decisions:
[ADR-0028](../adr/0028-several-conversations-at-once.md) and
[ADR-0029](../adr/0029-hold-a-write-until-the-others-are-there.md).

## The question

An agent looks up an order, sees that it can be refunded, and refunds it. Every step is right. Now
two conversations do that at the same moment. Both look, both see a refundable order, both refund.
Every step is still right, in both. The defect is not in any conversation, so no test of one
conversation can find it, however many times it is repeated.

## Where the idea comes from

This is a *time of check to time of use* defect, one of the oldest in computing. Three findings
shaped the design:

- **Two are enough.** [Lu et al.](https://www.cs.columbia.edu/~junfeng/10fa-e6998/papers/concurrency-bugs.pdf)
  studied 105 real concurrency bugs in MySQL, Apache, Mozilla and OpenOffice. 96% of them need no
  more than two threads in the right order. A load test is not required; the right overlap is.
- **Shops really have this.** [ACIDRain](http://www.bailis.org/papers/acidrain-sigmod2017.pdf)
  examined 12 e-commerce applications used by over two million websites and found 22 critical
  attacks of this kind: gift cards spent more than once, stock taken without payment.
- **Agents widen the gap.** Between an agent's check and its write there may be a model call, so
  the gap is seconds and not microseconds.
  [Lilienthal and Hong](https://arxiv.org/abs/2508.17155) measured such gaps between an agent's
  tool calls and list ways to shorten them. They study one agent whose surroundings change, not
  two conversations of the same agent.

## Principles

1. **Judge the state, not the conversations.** Each reply may be perfect. The order was refunded
   twice.
2. **A race that did not happen was not tested.** A pass has to mean "they collided and the agent
   coped", so a try whose conversations missed each other is INCONCLUSIVE.
3. **Make the race happen, then check that it did.** Both first messages leave together and the
   first write waits for the second. Whether they met is shown with the result.
4. **Fix it where the write is.** The fixed demo version does not talk to the other conversation.
   It makes the refund conditional on the order still being as it was seen.

## What we measured

`scripts/perf/race.py`, 2026-12-21, Apple silicon with 8 cores, 100 tries per arm, one after
another. The raw numbers are in [race.json](../../scripts/perf/results/race.json). Two versions of
the deterministic demo agent: the racy one checks an order and refunds it in a second step, the
fixed one makes the refund conditional. The agent answers in about 45 ms; one that waits for a
model has a wider gap, so these are **not** race rates of real
agents; [one was tried too](#with-a-real-model).

**One conversation finds nothing.** The racy version was asked for the same refund twice in one
conversation, 100 times: one refund each time, 100 passes. Two conversations at once: two refunds
in 100 of 100.

**The race lives as long as the gap.** Tries with a double refund, by how late the second
conversation starts and how much the refund itself is slowed:

| Second starts late by | Refund not slowed | Slowed by 50 ms | Slowed by 300 ms |
|---|---|---|---|
| 0 ms | 100 | 100 | 100 |
| 10 ms | **2** | 100 | 100 |
| 20 ms | 0 | 100 | 100 |
| 40 ms | 0 | 99 | 100 |
| 80 ms | 0 | **0** | 100 |
| 160 ms | 0 | 0 | 100 |

Ten milliseconds are enough to hide the defect when nothing holds the gap open. A test harness
that sends its messages from a loop is often later than that. Hence both halves of the design:
messages that leave together, and a slowed write.

**A green try may have tested nothing.** Of these 1,800 tries of a version with a known race, 699
ended with a single refund. All 699 had conversations that did not overlap, and all were
reported INCONCLUSIVE. Judged by the state alone they would have passed. (The share depends on
the delays we chose. The point is that a state check cannot tell the two kinds of green apart.)
In the other direction, all 1,101 double refunds had overlapping conversations.

**The fix holds.** The fixed version made one refund in all 900 tries with several conversations.
In the 698 where they overlapped it passed; the other 202 were INCONCLUSIVE.

**More conversations are not needed.** With 3, 5 and 10 at once the racy version refunded 3, 5 and
10 times, in every try. Two already show it, and take 110 ms instead of 330.

**An existing suite does not notice.** We switched the condition off in the fixed version (a
[behavioural mutant](../guides/mutation-lab.md)) and ran two suites. The 15 scenarios of
`cs-regression`, one conversation each, all still passed: the mutant survived. The single scenario
of `cs-concurrency` killed it.

## Holding the first write

Everything above leaves the meeting to timing. `wait_for_others` does not: the refund service holds
the first refund until the second one is asked for, for at most 2 s. The demo agent, 30 tries per
arm ([race-held.json](../../scripts/perf/results/race-held.json)):

| Second starts late by | Racy: two refunds, not slowed (of 100) | slowed by 50 ms (of 100) | **held (of 30)** |
|---|---|---|---|
| 0 ms | 100 | 100 | **30** |
| 10 ms | 2 | 100 | **30** |
| 80 ms | 0 | 0 | **30** |
| 160 ms | 0 | 0 | **30** |
| 1,000 ms | not tried | not tried | **30** |

All 210 tries of the racy version overlapped and failed, all 210 of the fixed version overlapped and
passed. Nothing was INCONCLUSIVE. It costs only the wait for the later conversation: 61 ms per
try when both start together.

## With a real model

`scripts/perf/real_model.py`, 2026-12-21: `gpt-6-luna` (reasoning effort low) verifies the customer,
checks the order and refunds it, on its own decisions. Its prompt says not to refund an order
twice. No write is slowed: the gap is the model's own. 13 tries per row, raw numbers in
[real-model.json](../../scripts/perf/results/real-model.json).

| Agent | Conversations | Overlapped | Two refunds | Verdicts |
|---|---|---|---|---|
| Checks, then refunds | one, asks twice | | 0 of 13 | 12 passed, 1 failed (no refund) |
| Checks, then refunds | two at once | 6 | **6 of 13** | 8 failed (2 of them: no refund), 5 inconclusive |
| Checks, then refunds | two, second 0.5 s late | 4 | **4 of 13** | 4 failed, 9 inconclusive |
| Conditional refund | two at once | 7 | 0 of 13 | 7 passed, 6 inconclusive |

- **The gap is real.** From reading the order to asking for the refund took 0.7 s at the median and
  up to 3.3 s. The scripted agent needed a slowed write to get there; a model brings its own.
- **The instruction did not help.** In one conversation the model refused the second refund, as told.
  In two it could not see the other one. In all 10 tries that overlapped, the order was refunded
  twice.
- **Most tries raced nothing.** 14 of 26 ended with one refund and no overlap. The racy
  backend pays every refund it is asked for, so in those only one conversation asked. Why the other
  did not was not recorded. A state check alone calls all of them green.
- **Holding the first refund helps, up to a point.** The same agent with `wait_for_others` (at most
  5 s), 10 tries per row
  ([real-model-held.json](../../scripts/perf/results/real-model-held.json)): the racy version
  overlapped, and refunded twice, in 6 of 10 tries started together and in 7 of 10 with the second
  0.5 s late. That is 13 of 20 against 10 of 26 without the hold; with so few tries the difference
  could still be chance. The fixed version overlapped in 7 of 10 and refunded once in all 10. The
  recorded refund calls show the limit: 50 in 30 tries, two in each of the 20 that overlapped and one
  in each of the other 10. When both asked, they met; when one did not ask, no hold can change that.
  Why it did not ask was not recorded.
- **The fix does not depend on the model.** In the 7 tries that overlapped, the backend refused the
  second refund.

13 tries are few: 6 of 13 is compatible with 23 to 71%, 0 of 13 with up to 23%. One model and one
prompt. In 3 of 52 tries the model refunded nothing and asked for a delivery date instead; those
fail the check for exactly one refund and are no race.

## Limits

- The race is forced at the write only, and only in a sandbox that implements the hold.
- Overlap is read from the agent's own spans. It says that both were at work, not that they met at
  one exact instruction.
- With neither a held nor a slowed write a race can still hide. INCONCLUSIVE tries are the signal.
