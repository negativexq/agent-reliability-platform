# ADR-0042: Signing keys that stay in a vault

**Status:** accepted, built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0021, ADR-0025, ADR-0033

## Context

Receipts, release decisions and the audit log are worth as much as the key that signs them. The key was a file next
to the gateway, or a variable in the platform's environment. Whoever reads that once can sign for ever, somewhere else,
and nobody sees it.

## Decision

The key may be an ed25519 key in the **transit engine of HashiCorp Vault or OpenBao**. It signs and does not give the
key out. One class (`agentrel_guardrails.vault.VaultSigner`) does it for the gateway and the platform, over plain HTTP
calls and without a new dependency.

- **Every signature is checked with the public key before it is used.** At the start one is made for a try. So a wrong
  key, a wrong version or a wrong answer shows at once.
- **A key that can be given out is refused** (`exportable`, `allow_plaintext_backup`). It would not be better than a file.
- **The version is fixed** (`key_version`). A rotated key is another key: register its public half, then change the number.
- **The token** comes from the environment or from a file that the vault's agent renews, which is read for each request.
  It is sent to the configured address only; a redirect is not followed.

When the vault does not answer, it is asked three times. Then:

| | |
|---|---|
| Gateway, seen at a checkpoint | Calls are refused before they go out (`503 signer_unavailable`), and go on by themselves when it answers |
| Gateway, seen after a call was made | It stops. The call's intent is on disk, and the next start signs it as of unknown outcome, as after a crash |
| Release decision | Not recorded (`503`): try again |
| Withdrawal of a release | Recorded **without** a signature. Taking back must not wait; the signed list of withdrawals names it later |
| Audit log | Readable; signed in the next hour |

## Consequences

- Signing is in the way of each call. The gateway signs one receipt at a time, since each names the one before, so the vault's
  answer time limits it: 5 ms per signature are at most 200 calls a second for one gateway. Several gateways
  ([ADR-0041](0041-several-gateways-one-session.md)) each have their own chain.
- Whoever takes over the gateway can still have things signed while they are in. They cannot take the key along,
  and the vault's own log shows each use.
- End users in receipts are hashed with a secret that is not the signing key (`user_key`).
- `custody` stays the operator's word. The platform sees a public key and cannot tell where the other half is.
- **Tried against a stand-in that follows the API documentation, not against a real Vault.** The check at the start is there
  for what the stand-in gets wrong.

## Alternatives

- **AWS KMS.** Signs with ed25519 too, but takes 4,096 bytes of a message at most, and a receipt can be longer. The format would
  need a digest in between, which every verifier has to know.
- **PKCS#11.** The way to an HSM directly. It needs a native library per vendor. Vault can sit in front of one.
- **Sign batches.** One signature for many receipts would take the vault out of the way, and a receipt would no longer
  verify by itself.
