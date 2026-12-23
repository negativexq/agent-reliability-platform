# The audit log, and checking it

Every change in a workspace leaves an entry: who, what and when. A change made with an API key names the
key, with `via: mcp` when a coding agent's tool did it and `via: ci` for a pipeline's key. The console lists them under **Administration → Audit log**.

![The audit log's chain: each entry is bound to the one before it, a checkpoint signs the last hash, and a copy of the checkpoint kept elsewhere shows also a log that was computed anew](../diagrams/audit-chain.svg)

## Is it still what was written?

Press **Check the log**, or ask from outside:

```bash
agentrel audit verify --key acme-release-2026=<public key>
```

| Result | Exit code | Meaning |
|---|---|---|
| `intact` | 0 | Nothing was changed, as far as the chain and the signatures given can tell |
| `broken` | 1 | An entry was changed, removed or put in, or the log is not the one that was signed. It says which |
| `incomplete` | 4 | Nothing contradicts the log, but a checkpoint was signed with a key you did not give |
| `empty` | 4 | There is nothing to check. A log that was deleted whole looks the same: check with a checkpoint you kept |

The command computes every hash itself and does not use the platform's own verdict. An entry put into the
database by hand has no place in the chain: the console reports it, and an exported log does not contain it.

## Sign it

Set `AGENTREL_ATTESTATION_KEY`, the key that also
[signs release decisions](deployments.md#signed-release-decisions), or name one in a vault. The worker then signs the log once an
hour when something was added. Without a key the log is chained but not signed, and someone who rewrites
all of it goes unnoticed.

## Keep a checkpoint somewhere else

This is the part that matters most. Whoever can rewrite the log can also delete the checkpoints stored
beside it. So let a pipeline keep one, for example every night:

```bash
agentrel audit checkpoint -o audit-checkpoint.json     # a CI key is enough; store it as an artifact
```

and check against it later:

```bash
agentrel audit verify --checkpoint audit-checkpoint.json --key acme-release-2026=<public key>
```

Get the public key with `agentrel attestation key` once, when you set this up, and keep it with the
checkpoints. `agentrel audit export -o log.json` saves the whole log, and `agentrel audit verify log.json`
checks the file without the platform.

## When it says broken

1. Do not restart from a clean log. Export it first: the damage is evidence too.
2. Compare the entries it names with a backup from before.
3. Look at who had the database password or access to its host. The platform itself cannot do this.

Why it works like this: [ADR-0033](../adr/0033-an-audit-log-that-shows-changes.md). What it notices and
costs: [measurements](../research/audit-chain.md).
