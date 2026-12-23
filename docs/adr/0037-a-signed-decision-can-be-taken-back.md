# ADR-0037: A signed decision can be taken back

**Status:** accepted, built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0016, ADR-0025

## Context

A release decision is signed so that it can be checked where the platform cannot be asked (ADR-0025). That
ADR ended with "there is no revocation". A signed PASS is true for as long as the file exists.

That is wrong on the day somebody finds out what the tests did not know: the image logs card numbers, a
dependency has a hole, the model behind it was replaced. A reviewer could reject the release, and the platform
then refused it. But the reject was for one release and one set of evidence:

- a second release of the same image, made from the same runs, passed at once, without a person;
- the operator of an on-premise installation still held a valid PASS and had no way to learn otherwise.

## Decision

- **The artifact is withdrawn, not a release of it.** What was found out is about the image. Every decision
  about it until then is void, in all of its releases.
- **Inside, a withdrawal is a decision.** Each release of the artifact gets a new one, BLOCK, and the newest
  decision is the one that everything already reads: the deployment gate, the console, the CLI, a pipeline.
  Nothing has to learn a second question. What was decided before stays in the history.
- **After it, only a person can let the artifact through.** The tests passed before too, so passing them
  again proves nothing about the reason. Every later decision needs a reviewer, also under a policy that asks
  for none, and that decision names the withdrawal it was made after. The next withdrawal voids it again.
- **Outside, there is a signed list.** `GET /api/v1/attestation-withdrawals` lists every withdrawn artifact
  with the id of its last withdrawal, signed at that moment with the key that signs decisions. A signed
  decision counts when the artifact is not on the list, or when the decision itself names that withdrawal.
- **A check without the list is refused.** `agentrel attestation verify` asks for `--withdrawals`, as it asks
  for the artifact. `--no-withdrawals` goes on without, and the answer says that nobody asked.
- **A list that cannot answer is no answer.** Not from this platform or workspace, older than the decision,
  older than seven days (`--max-age-days`), from the future, or not readable: refused. Without an age limit,
  whoever can hold back the new list could show the old one for ever. Certificate revocation lists carry their
  dates for this reason ([RFC 5280](https://www.rfc-editor.org/rfc/rfc5280)), and The Update Framework calls it
  a [freeze attack](https://theupdateframework.github.io/specification/latest/).
- **A reviewer or an admin withdraws**, with a reason; the creator of the release may too, because it only
  makes things stricter. No key for one use can. The reason and the name are in the audit log. They are not in
  the signed statement or the list, which leave the organization.
- **It cannot be undone.** Somebody who withdrew by mistake evaluates again and has it signed off. The
  history then shows both.

Nothing that runs is stopped. The release page says where the artifact still serves. Rolling back is a decision
of its own, and a rollback never brings a withdrawn artifact back.

## Alternatives

- **Decisions that expire.** Simple for a verifier, and no list. But a good release would stop being valid
  because a date passed, and a bad one would stay valid until then.
- **Ask the platform when verifying.** Always fresh. ADR-0025 exists for the places where that is not possible.
- **A list of decisions instead of artifacts.** It grows with every evaluation, and a decision made between
  two lists is missing from it. An artifact and one id is enough, also for decisions the list never saw.
- **Rotate the signing key.** It voids every decision, not one.

## Consequences

- Whoever verifies outside needs a second file, and a new one every week. It can travel with the decision or
  be published where the operator can fetch it.
- For up to that age, a verifier with an older list still accepts. A shorter `--max-age-days` narrows that.
- `verify` in scripts written before this fails until it gets a list or `--no-withdrawals`. This is on purpose.
- The key signs both. Whoever steals it can sign a PASS and an empty list; the answer to that is a new key.
- A withdrawn image that is built again with one changed byte is another artifact. The name of the version
  does not matter, the digest does.
