# Tool gateways and signed receipts

A tool gateway sits between an agent and the tools it calls, and signs a receipt for every call
it sees. The platform verifies the receipts and keeps them, so what the agent did is on record
from a component the agent does not control. The design is in
[ADR-0021](../adr/0021-tool-gateway-and-signed-receipts.md).

**What exists today (stage 1):** the receipt format and its library, gateway registration with
public keys, `POST /tool-receipts`, the hash chain with checkpoints, and immutable storage. **Not
yet:** the gateway service itself, the `authenticated` evidence level, tool checks that read
receipts, and the receipt-to-trace comparison. Until those land, receipts are stored and can be
read, but no evaluation or gate uses them.

## The receipt

A receipt is JSON in a [DSSE](https://github.com/secure-systems-lab/dsse) envelope, signed with
Ed25519:

```json
{
  "payloadType": "application/vnd.agentrel.tool-receipt+json",
  "payload": "<base64 of the receipt JSON>",
  "signatures": [{"keyid": "gw-pay/1", "sig": "<base64 Ed25519 signature>"}]
}
```

The signature covers `DSSEv1 <len(type)> <type> <len(payload)> <payload>` over the payload's
bytes as sent. Nobody re-serializes the JSON to check it, so a gateway written in another
language cannot disagree with the platform about what was signed.

A receipt payload (`kind: "call"`) holds the gateway and key ids, its place in the chain
(`seq`, `prev`), the time (`at`), whether the policy was enforced (`mode`), who called (`act`,
from the credential the gateway checked) and for whom (`sub`), the trace context including
`tool_call_id` (`gen_ai.tool.call.id`), the tool, `args_digest`, a masked `args_preview`, the
policy digest, the decision, the upstream's status and result digest, and `enforced`.
`kind: "close"` ends an execution and says how many calls the gateway saw for it. The schema is
`CallReceipt` / `CloseReceipt` in
[`receipts.py`](../../packages/guardrails/src/agentrel_guardrails/receipts.py).

`args_digest` is `sha256:` of the arguments in [RFC 8785](https://www.rfc-editor.org/rfc/rfc8785)
canonical JSON, because the platform will compute the same digest from the agent's span to
compare the two. Integers beyond 2^53 are refused: a JSON number cannot carry them exactly.

## The chain and checkpoints

Each gateway numbers its receipts from 1. `prev` is the digest of the previous envelope
(`sha256` of the signed `DSSEv1 …` bytes), so a receipt removed, changed or inserted later
breaks the chain where it happened. A chain alone cannot show that its last receipts were
never sent, so the gateway also signs a **checkpoint** every minute (payload type
`application/vnd.agentrel.gateway-checkpoint+json`) naming its last `seq` and digest. Receipts
missing up to the checkpoint are listed as gaps.

The platform keeps, per gateway:

- `verified_seq`: receipts 1..n are all present and each links to the one before;
- `gaps`: missing sequence numbers up to the highest one received or named by a checkpoint.
  Receipts can arrive late and out of order; a gap closes when they come in;
- `events`: what a correct gateway never sends. `conflict` is a second, different receipt for
  a sequence number or receipt id (a gateway restarted without its saved head, or a forgery
  with a stolen key). `link_mismatch` is a receipt whose `prev` is not the stored digest.
  `checkpoint_mismatch` is a checkpoint that names a different digest than the stored receipt.

## Registering a gateway

An admin registers the gateway with the agent it serves and its public keys. `custody` is
where the private key is kept (`file`, `kms` or `tee`), as you declare it; the platform cannot
check it, so it is shown next to the key.

```bash
curl -X POST $AGENTREL_URL/api/v1/gateways -H "Authorization: Bearer $ADMIN_KEY" \
  -H 'Content-Type: application/json' -d '{
    "name": "gw-pay", "agent": "customer-service",
    "keys": [{"key_id": "gw-pay/2026-12", "public_key": "<base64, 32 bytes>", "custody": "file"}]
  }'
```

The answer holds a **gateway key** (shown once). It can send this gateway's receipts and
nothing else: every other endpoint, the MCP server included, refuses it. The API key list in
the console marks it as one.

Generate the signing key on the gateway; the private key never leaves it:

```python
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agentrel_guardrails import receipts

key = Ed25519PrivateKey.generate()
print(receipts.public_key_b64(key))  # register this
```

## Sending receipts

```python
chain = receipts.ReceiptChain("gw-pay", "gw-pay/2026-12", key, seq=saved_seq, prev=saved_prev)
envelope = chain.call({...})          # one per tool call, whatever the decision
api.post("/tool-receipts", {"envelopes": [envelope, chain.checkpoint()]})
```

Save `chain.seq` and `chain.prev` with each receipt and pass them back after a restart, or the
next receipt reuses a sequence number and is rejected as a conflict.

`POST /tool-receipts` takes up to 500 envelopes and answers per envelope: `accepted`,
`duplicate` (the same receipt again; resending is safe) or `rejected` with a code:

| Code | Meaning |
|---|---|
| `invalid_envelope`, `unsupported_type` | not a DSSE envelope of a receipt or checkpoint |
| `unknown_key`, `bad_signature` | no registered key of this gateway with that id, or it does not verify |
| `invalid_payload`, `key_mismatch` | signed, but not a valid receipt, or it names another key than the one that signed it |
| `wrong_gateway`, `wrong_agent`, `unknown_version` | the receipt is for another gateway or agent, or names a version of another agent |
| `key_revoked`, `key_not_valid` | the key could not have signed it at that time |
| `clock_skew` | dated more than 5 minutes ahead of the platform's clock |
| `conflict` | another receipt already holds this sequence number or receipt id (also recorded as a chain event) |

A rejected envelope will not be accepted later; drop it from the spool and alert.

## Rotation and revocation

Register the new key (`POST /gateways/{id}/keys`), switch the gateway to it
(`chain.rotate(key_id, key)`), and keep the old one registered: it still verifies old receipts.
Revoke a key (`POST /gateways/{id}/keys/{key}/revoke`, optionally with the time it was
compromised) and nothing it signs from then on is accepted. Receipts it signed before the
revocation are accepted for one hour after it, so a spool can drain, but only if they were
signed within that hour of arriving; otherwise a stolen key could backdate new ones. Whatever
is refused shows up as a gap.

A gateway key (the API key) is replaced with `POST /gateways/{id}/api-keys` and the old one
revoked under `/api-keys`.

## Reading receipts

`GET /gateways` and `GET /gateways/{id}` show the keys and the chain's state;
`GET /gateways/{id}/receipts?after_seq=` lists receipts in order, each with the envelope as
received, so anyone can verify it again with the gateway's public key.
