# ADR-0035: An environment accepts only a policy that a reviewer has read

**Status:** accepted, built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0006, ADR-0016, ADR-0032

## Context

A release decision is computed from a policy. Who may write the policy therefore decides, one step
earlier, who may ship. Policies are written by engineers, and by pipelines that keep them in git: a `ci`
key can do it, on purpose (ADR-0032).

The review of 2026-12-22 tried what follows from that. Version 2.0.1 of the demo agent stood at REVIEW
under a policy that asks for a person. With a `ci` key, a second version of the same policy was written
that asks for almost nothing. A new release under it got PASS, and the decision was signed. No person took
part. The defective 2.0.0 was still blocked, and production in the demo also needs an admin to deploy.

Since then the audit log names the key. That helps afterwards. It does not stop anything.

The same key cannot do the other obvious things: only an admin can lower an agent's risk level or create
an environment, and a policy for a lower risk than the agent's fails (`policy_covers_agent_risk`).

## Decision

- **A reviewer approves a policy version.** The approval is a row of its own: version, digest, who, when,
  a comment. Versions do not change, so an approval stays true for what was read. The next version has none.
- **The author cannot approve it**, as the creator of a release cannot review it. The author of a version
  that a key wrote is the key's member. No key for one use can approve, whoever it belongs to.
- **An environment can require it** (`require_approved_policy`). Its deployment check `policy_approved`
  fails when the release was decided under a version nobody approved. It is asked when somebody deploys,
  so an approval that was withdrawn counts as none. One that cannot be read counts as none too.
- **It is on for new production and on-premise environments**, and an admin can turn it off. Existing
  environments keep what they have, and their page says that any policy is accepted.
- **The decision says it as well.** The evidence, which is signed, gets `policy.approval`: who and when, or
  that there is none. Whoever reads the file elsewhere sees what the platform saw. It is left out of the
  fingerprint a release review is bound to: approving the policy does not undo a review.
- **A rollback is not stopped by it.** It restores what was let in before, and during an incident that must
  work. The check is shown as a warning.

The pipeline stays as it is. It writes the policy, runs the tests and asks the gate. Only the first
deployment after a change of the policy waits for a person, and the refusal says for which version.

## Alternatives

- **Ask only when a version is looser than the one before.** Fewer clicks. But the platform would have to
  know, for every field and every pair of fields, which way is looser: a lower `min`, a suite less, a
  category renamed. One mistake in that list lets a looser policy through in silence. Reading a policy that
  changed is little work, and policies change rarely.
- **Take policies away from `ci` keys.** Then policies in git are applied by hand, or with a full key,
  which can do more. An engineer could still do it alone.
- **Bind each environment to one policy.** It names the policy and not its text, so a new version of it
  passes. Together with approvals it adds little: a policy is approved for every agent at or below its risk
  level, and the approval says so. It can be added when someone runs very different agents side by side.
- **Refuse the release decision itself.** A release does not know where it will go, and a test environment
  does not need this.

## Consequences

- **It does not close the tests.** A `ci` key can also write scenarios. Whoever has it can leave out an
  assertion instead of a rule, and the policy still passes. A policy can make that harder
  (`critical_constraints` with `min_cases` and `cover`, `required_suites`), and a comparison with a baseline
  names the scenarios that changed. A suite whose content is approved like a policy is the next step:
  [ADR-0036](0036-tests-a-reviewer-has-read.md), built the same day.
- A team of one cannot approve its own policy. It turns the setting off, and the environment's page says so.
- A full key of a reviewer can approve a policy, as it can approve a release (ADR-0032).
- The demo gets one more step: its reviewer approves the policy before production.

## As built

- `policy_approvals` is append-only: `approve` or `withdraw`, and the last row of a version counts. The
  approval names the digest that was read. The check compares it with the digest in the decision's evidence.
- `POST /policy-versions/{id}/approval`, `agentrel policy approve`, and the policy's page, which shows a
  reviewer every value that changed since the last approved version. It compares the whole definition, so
  a field the page has no words for is listed too.
- `PATCH /environments/{slug}` changes this one setting (admin, recorded as `environment.update`).
  An environment without a release gate cannot ask for it: it takes no release, so there is no policy.
- The evidence names the reviewer. The signed statement, which leaves the platform, only has the time
  (`policy.approvedAt`), as it counts release reviews and does not name who gave them.
- A version with the same text as an approved one is still a new version, and is approved again. The page
  says that nothing changed.

## Done when

1. The case above is a test that failed before: policy loosened with a `ci` key, signed PASS, and the
   deployment to production is `BLOCKED` by `policy_approved`.
2. The author, a `ci` key and an MCP key are each refused when they approve; a second person is not.
3. A new version of an approved policy is not approved, and a withdrawn approval blocks the next deployment.
4. A rollback works without an approval and says so.
5. Existing environments, signed decisions and their digests stay valid.
6. The policy page, the environment page and the deployment page show it at 1280, 900 and 375 pixels.

All six are done: `tests/integration/test_policy_approval.py`, `tests/browser/test_policy_approval_console.py`.
