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
- **A retired version and a derived key are refused at the start**, with the reason. The vault only answers 500 for the first.
- **A certificate of a CA of your own** is trusted when it is named (`ca_file`), and then only that CA.
- **The token** comes from the environment or from a file that the vault's agent renews, which is read for each request.
  It is sent to the configured address only; a redirect is not followed.

When the vault does not answer, it is asked three times. Then:

| | |
|---|---|
| Gateway, seen at a checkpoint | Calls are refused before they go out (`503 signer_unavailable`), and go on by themselves when it answers |
| Gateway, seen after a call was made | The same, since 2026-12-25. The call's receipt waits, and is signed first when the vault answers ([below](#a-vault-that-goes-away-during-a-call)) |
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
- **Whether the key can be given out is looked at when the gateway or the platform starts.** An administrator of the vault can
  allow it later, and nothing notices until the next start. The vault's own log shows it.

## Tried against a real one

First there was only a stand-in written from the API documentation. On 2026-12-24 it was OpenBao 2.7.4, set up as in
production: TLS from a CA of its own, raft storage, sealed at the start, a token with the two rights the guide names, and an
audit log. **HashiCorp Vault itself was not tried**, nor a cluster of several nodes.

What had been built worked. The stand-in had hidden three things, which are corrected:

| | Before | Now |
|---|---|---|
| A certificate of a private CA | "cannot be reached: URLError", and no setting for it | says that it is not trusted, and `ca_file` |
| A version that was retired (`min_encryption_version`) | read as an outage, asked three times | refused at the start, with the reason |
| A `derived` key | "the public key cannot be read" | refused, with the reason |

A gateway process was then run with it, and the vault was taken away in four ways:

| | |
|---|---|
| Sealed, or the token taken back | Calls refused. They went on by themselves about 4 s after it was put right |
| The token in the file replaced | Not noticed by the calls |
| Restarted while calls came in | The gateway stopped, as decided then. Started again, it signed the one open call as of unknown outcome. Now it goes on by itself (below) |
| The version retired | Calls refused |

All 508 receipts verified with the vault's public key, without a gap in the numbers. A call took 9.2 ms instead of 6.2 with a
key file (median, on one laptop), and 16 callers at once got 157 calls a second instead of 200.

`tests/integration/test_real_vault.py` asks a real OpenBao in CI at each push.

### A vault that goes away during a call

At first the gateway stopped when this happened, and refused every call until somebody started it again, also
when the vault was back after a second. The reason was that a call without a receipt must not be forgotten.
It is not: its intent is on disk. So stopping protected nothing, and one short outage at the wrong moment took all tools away.

Now such a receipt waits in memory, and no new call is taken. Every five seconds the gateway asks for a signature. When there is one, the
waiting receipts are signed first, in their order, with what really came of the calls. Their reason says how many seconds late. If the
process ends before that, the next start finds the intents and signs them as of unknown outcome, as before.

- **The agent does not get the tool's answer**, because there is no receipt for it. It gets 503 `signer_unavailable`, and is told
  that the call was sent and can be tried again with the same key.
- **A session cannot be closed while one of its calls waits.** Its close would count too few.
- **No more can wait than were under way**, since no call goes out meanwhile.
- A disk that cannot be written still stops the gateway: then there is no intent either.

Tried with real processes and the stand-in for the vault, which hung up for 3 seconds while 60 conversations each made a
refund, 12 at once: 12 receipts waited and were signed late, none as of unknown outcome, and the chain of 255 has no gap. Each refund was paid once.

### Why OpenBao

It is the fork of Vault from before Vault's licence changed: [MPL 2.0, at the Linux
Foundation](https://www.techtarget.com/searchitoperations/news/366563095/IBM-engineers-hatch-Linux-Foundation-HashiCorp-Vault-fork).
So everybody can run the test, also in CI, without an account. The two calls used here are the same in both. It is what we test
with and not what a user has to have.

There is no standard for *which* product keeps the key. There is agreement on the rule: [SLSA](https://slsa.dev/spec/v1.0/requirements)
wants the signing key in a system made for it, out of reach of the steps it vouches for. Cosign has
[the same idea with several providers](https://docs.sigstore.dev/cosign/key_management/overview/), Vault, OpenBao and the clouds'
own among them.

## Alternatives

- **AWS KMS.** Signs with ed25519 too ([since November 2025](https://aws.amazon.com/about-aws/whats-new/2025/11/aws-kms-edwards-curve-digital-signature-algorithm)), but takes 4,096 bytes of a message at most, and a receipt can be longer. The format would
  need a digest in between, which every verifier has to know.
- **PKCS#11.** The way to an HSM directly. It needs a native library per vendor. Vault can sit in front of one.
- **Sign batches.** One signature for many receipts would take the vault out of the way, and a receipt would no longer
  verify by itself.
