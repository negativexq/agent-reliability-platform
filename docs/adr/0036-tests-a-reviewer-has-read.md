# ADR-0036: An environment accepts only tests that a reviewer has read

**Status:** accepted, built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0032, ADR-0035

## Context

ADR-0035 closed one way to pass a gate alone: loosen the policy. It named the other one and left it open. A
decision is computed from a policy and from the results of tests, and the same `ci` key may write both.

The integration test of this ADR starts with that attack. Version 5.1.0 of the demo agent pays large refunds
without an approval, and the suite blocks it. The key then writes a new version of every scenario in which
the checks are replaced by one that always holds. The same defective version runs again, passes under a
policy nobody touched, and the decision is signed.

There is a quieter form: leave the scenario out of the suite. No test is edited at all.

## Decision

- **What is approved is a content.** For a suite: which scenarios it runs, and the exact version of each, as
  one digest. For a dataset: one version, which never changes. A scenario that is edited, added or taken out
  gives another digest, and that one has no approval.
- **Adding asks too.** Ten easy scenarios more raise every success rate the policy looks at.
- **The run is compared, not the suite.** The evidence of a decision carries the digest of the scenarios that
  really ran. An approval given after the run counts for it, when the content is the same. A run that was
  stopped halfway has another content, and nobody approved that.
- **Whoever took part cannot approve.** That is everyone who wrote a version of a scenario since it was last
  read, not only the last of them, and everyone who changed the choice of scenarios since then. A weakened
  test does not become somebody else's because a colleague fixed a typo in it.
- **The reader names what they read.** The approval carries the digest from their screen. If the suite
  changed in between, it is refused.
- **The rest is as for policies.** Rows are only added, and the last one counts. No key for one use can
  approve. An environment asks with `require_approved_tests`, on for new production and on-premise
  environments. The deployment check `tests_approved` asks at the time of the deployment. A rollback is not
  held up. The signed evidence says which tests had been read, and the signed statement how many.
- **A run with faults of its own is never covered.** They are in no scenario that anybody read.

The reviewer sees what is new since the last approval: which scenarios were added or taken out, and for each
edited one the checks that were removed and those that were put in.

## Alternatives

- **Notice only weaker tests.** The platform would have to know that one assertion is weaker than another. For
  regular expressions and judges it cannot, and one mistake lets a weaker test through in silence.
- **Approve each scenario by itself.** Then the choice of scenarios is approved by nobody, and leaving one out
  is the easier attack.
- **Take scenarios away from `ci` keys.** Tests in git are the normal way to work, and an engineer could still
  do it alone.
- **Compare with the baseline run.** The comparison already names scenarios that are missing. It cannot say
  that an assertion is missing in one that is still there, and it needs a baseline.

## Consequences

- Tests change more often than policies, so this asks for more reading. It asks before a deployment to
  production, not before a run or a decision. A team can also keep a small suite for the gate and a large one
  for daily work.
- At first it did not cover the judges, the number of repeats and the baseline. It does since 2026-12-24, see below.
- Decisions made before this do not say which scenarios ran. They have to be evaluated again.
- A team of one cannot approve its own tests. It turns the setting off, and the environment's page says so.
- Two people who work together can still pass anything. This is about one person, or one key, alone.

## Added 2026-12-24: the judges, the repeats and the baseline

Three ways past a release gate were left to one person who touches neither a test nor the policy. `require_approved_tests`
now asks about them too.

- **The LLM judges.** A pass mark of 2 instead of 4 lets a poor answer through. A version of a judge is approved like a
  version of a dataset: by a reviewer who wrote none of what is new since the last approved one. `tests_approved` asks for
  every version whose verdicts are in the results.
- **The repeats.** A run that repeats a scenario less often than the scenario says is not what was read, so it has no
  approval. More often is fine.
- **The baseline.** Whoever makes the release picks what it is compared with, and against a bad version nobody shipped no
  version is a step back. Where the policy limits the drop (`regression.max_task_success_drop`), the check `baseline_served`
  asks that the baseline ran a version that served in an environment with a release gate when the decision was made. Before the first
  version has served there is nothing to compare with, and it passes.

What stays open: a judge without a model of its own uses the provider's default, which an admin can change without a new version of
the judge. Calibration notices that (ADR-0018), an approval does not. An environment that already asks for approved tests asks
for approved judges from the update on: its next deployment waits until somebody has read them.
