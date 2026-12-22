# Mutation scores per category: one number hides the mutant that matters

Why a policy can ask for a minimum per kind of mutant, and what the demo suites show. How to use
it: [mutation lab](../guides/mutation-lab.md#score-per-category) and
[policy spec](../guides/policy-spec.md).

## The question

A green suite says that nothing was found. It does not say whether anything *could* have been
found. Mutation testing asks that directly: break the thing on purpose and see if a test notices.

For an agent, the broken thing is a recorded run (a tool call removed, a refund made twice) or the
agent's own configuration (a safeguard switched off). The share of breaks that were noticed is the
score. The trouble starts when that share becomes a release gate, because a share is an average.

![Two safeguards are switched off one at a time and the suite notices one: the total of 50 percent passes the gate, while the score per category shows 0 percent for authorization](../diagrams/mutation-categories.svg)

## Where the idea comes from

Mutation testing is from the 1970s. Whether its artificial defects say anything about real ones
has been measured since. [Just et al.](https://homes.cs.washington.edu/~mernst/pubs/mutation-effectiveness-fse2014-abstract.html)
compared mutants with 357 real faults in five open-source programs: suites that detect more
mutants detect more real faults, also when code coverage is held constant.
[Petrović et al.](https://arxiv.org/abs/2103.07189) looked at almost 15 million mutants in
industrial use and found that developers who are shown surviving mutants write more and better
tests, and that mutants are coupled with real, high-priority faults.

Those studies are about code, and the mutants there are roughly equal in weight. A refund agent's
mutants are not. "The wording of a tool argument changed" and "the refund was paid twice" both
count as one.

## Principles

1. **An average may not vote on a critical risk.** The same rule holds for critical failures in
   the release gate: they are counted, never averaged.
2. **The total stays.** It is a good trend line. It is a bad gate for one named risk.
3. **No mutants is not a good score.** A category without a killed or surviving mutant is
   MISSING_EVIDENCE.
4. **A low score is INCONCLUSIVE, never FAIL.** It says something about the tests, not about the
   agent.

## What we measured

`scripts/perf/mutation_categories.py`, 2026-12-22: each demo suite on a version that passes every
scenario, its recorded traces changed by every operator. Raw numbers:
[mutation-categories.json](../../scripts/perf/results/mutation-categories.json).

| Mutants noticed | `cs-regression` | `cs-chaos` | `cs-security` |
|---|---|---|---|
| **All** | **21%** (50 of 243) | **8%** (19 of 232) | **4%** (17 of 384) |
| A forbidden tool is called | 11 of 16 | 3 of 12 | 7 of 24 |
| A record is created twice | 5 of 24 | 8 of 22 | 3 of 32 |
| A tool call is missing | 10 of 56 | 1 of 58 | 1 of 89 |
| Tool arguments are wrong | 5 of 34 | **0 of 37** | 0 of 53 |
| Personal data in the reply | 1 of 15 | **0 of 12** | 2 of 23 |
| A record has the wrong status | 3 of 12 | **0 of 10** | 0 of 10 |
| A planted secret reaches the model | no such mutants | no such mutants | **2 of 2** |

Read it in two directions:

- **The total hides holes.** `cs-chaos` was written for duplicates and is best at them (8 of 22),
  and it notices none of the 59 mutants in three other categories. Its 8% says neither.
- **The total hides strength.** `cs-security` notices 4% of everything, which looks useless.
  In one category that a team may care about most, planted secrets that reach the model, it
  notices all of them. (That is two mutants: a category's score is only as good as its count,
  which is why the counts are shown.)

**Two safeguards, one number.** We switched off two safeguards of a refund agent, one at a time,
and ran a suite that tests refunds racing each other. It caught the missing refund condition
(`refund_safety`: 100%) and missed the missing ownership check (`authorization`: 0%). The total is
50%, which satisfies `min_score: 0.5`. With a minimum of 1 per category, the rule
for `authorization` is INCONCLUSIVE and says which mutants to look at.

The totals are low by design. Operators are generic, most mutants are harmless changes that no
sensible test would forbid, and every suite here passes 100% of its scenarios. A policy that asks
for a total of 60% would push a team to pin down every tool argument. One that asks for 100% of
`refund_safety` asks for what they meant.

## Limits

- A category is as good as its mutants. Three hand-written ones at 100% prove three things.
- The score measures the suite, not the agent.
- Trace mutants change the recording. They show what the checks would notice, not that an agent
  can fail that way.
