# Conversations at once: testing the gap between a check and a write

Why a scenario can hold several conversations, how likely a race is to show, and why a try without
one does not count. How to use it:
[scenario YAML](../guides/scenario-yaml.md#several-conversations-at-once). Design decisions:
[ADR-0028](../adr/0028-several-conversations-at-once.md).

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
3. **Make the race likely, then count it.** Both first messages leave together and a slowed write
   holds the gap open. How often it worked is shown with the result.
4. **Fix it where the write is.** The fixed demo version does not talk to the other conversation.
   It makes the refund conditional on the order still being as it was seen.

## What we measured

`scripts/perf/race.py`, 2026-12-21, Apple silicon with 8 cores, 100 tries per arm, one after
another. The raw numbers are in [race.json](../../scripts/perf/results/race.json). Two versions of
the deterministic demo agent: the racy one checks an order and refunds it in a second step, the
fixed one makes the refund conditional. The agent answers in about 45 ms; one that waits for a
model has a wider gap, so these are **not** race rates of real agents.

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

## Limits

- The race is made likely, not forced. The platform does not pause an agent at a chosen step.
- Overlap is read from the agent's own spans. It says that both were at work, not that they met at
  one exact instruction.
- With no slowed write and a fast agent, a race can still hide. INCONCLUSIVE tries are the signal
  to slow the write.
