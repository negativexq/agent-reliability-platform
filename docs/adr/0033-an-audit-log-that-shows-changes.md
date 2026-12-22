# ADR-0033: An audit log that shows when it was changed

**Status:** accepted · **Date:** 2026-12-22 · **Extends:** ADR-0025

## Context

The audit log answers who changed what. Triggers in the database refuse to change or delete an entry,
so nobody can do it through the platform. Whoever administers the database can switch a trigger off,
change an entry and switch it on again, and nothing shows it. A log like that is worth as much as the
trust in everyone who has, or gets hold of, the database password.

It cannot be made impossible: someone has to run the database. It can be made visible.

## Decision

- **Every entry is bound to the one before it.** An entry gets a number in its workspace and a SHA-256
  over the hash before it and its own text. A changed, removed or inserted entry no longer fits.
- **The database links, at commit.** A deferred trigger does it, so no code path can write an entry and
  forget the chain, and a change whose entry cannot be linked is not committed either. At that moment the
  transaction takes no more locks. Waiting for the chain therefore cannot end in a deadlock, which it
  could if the entry were linked when it is written.
- **The check does not ask the database how to check.** The text of an entry is spelled out in the
  platform's query, and hashed in Python. A changed database function changes no verdict.
- **The log is signed.** A chain alone has a hole: with full access, one can compute all of it again. A
  checkpoint is the number and hash of the last entry, signed with the key that signs release decisions
  (ADR-0025), which the database does not hold. The worker signs every hour in which something was added.
- **A checkpoint belongs somewhere else.** Whoever can rewrite the log can delete the checkpoints beside
  it. `agentrel audit checkpoint -o` hands one out, and the worker writes number and hash to its log.
- **Anyone can check without trusting the platform.** `agentrel audit verify` fetches the texts and
  computes the hashes itself.
- **What cannot be said is not a pass.** A checkpoint signed with a key nobody gave makes the result
  `incomplete`, not `intact`.

Entries from before the migration are chained in the order of their time. What happened to them
earlier stays unknown.

## Alternatives

- **A Merkle tree, as in Certificate Transparency.** It proves one entry without reading the others. The
  log here is read as a whole and has thousands of entries, not billions: 100,000 take 1.6 seconds.
- **A ledger database or write-once storage.** Stronger, and one more system for everyone who runs this.
  A checkpoint in a pipeline's artifacts gives most of it.
- **Sign every entry.** It does not show that the last entries are missing, and it needs the key on
  every request.
- **Link in the application.** Simpler to read, but every other writer goes around it.

## Consequences

- Audited changes in one workspace are committed one after another. It costs 0.2 ms each, and at most
  about 1,600 a second with eight writers ([measured](../research/audit-chain.md)).
- Entries of the last hour are chained but not signed. Someone who changes them within the hour and
  computes the chain anew is not noticed.
- Only the audit log is chained. Changing a release or a result in the database does not break it. It
  leaves a decision without a matching entry, which nobody looks for yet; signed decisions have their
  own signature.
- Whoever holds the database and the signing key can forge both. Keep them apart. A key in a KMS is
  the next step.
