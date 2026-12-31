# Tool gateways and signed receipts

A tool gateway sits between an agent and the tools it calls, and signs a receipt for every call
it sees. The platform verifies the receipts and keeps them, so what the agent did is on record
from a component the agent does not control. The design is in
[ADR-0021](../adr/0021-tool-gateway-and-signed-receipts.md).

![Tool gateway: the agent calls through the gateway, which decides, calls the HTTP tool or the MCP server in its own name and signs a receipt for every call; the platform verifies the chain and matches each receipt to the agent's tool span](../diagrams/tool-gateway.svg)

**What exists today (stages 1 to 5):** the receipt format and its library, gateway
registration with public keys, `POST /tool-receipts`, the hash chain with checkpoints, immutable
storage, the gateway service `agentrel-gateway` with the demo agent 4.3.0 calling its tools
through it, and receipts as evidence: the `authenticated` trust level, the receipt-to-trace
match in every evaluation of an agent version that declares a gateway, upstream attestations,
two policy settings, receipts on the execution page, production traces matched by the
monitors, findings and alerts on chain events, gaps and missing checkpoints, the gateway
list in the console, and tools of MCP servers called through the gateway, which is their OAuth
client ([over MCP](#over-mcp)).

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
`kind: "close"` ends an execution and says how many calls the gateway saw for it.
`kind: "reconcile"` says what became of a call of unknown outcome (see
[Reconciliation](#reconciliation)). The schema is `CallReceipt` / `CloseReceipt` /
`ReconcileReceipt` in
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

**Update the platform before the gateways.** Every checkpoint of this version also says for which tools [any good answer counts as
done](#tools-without-a-proof) and which ones [have no rule](#tools-that-nothing-stands-in-the-way-of) or [lack one that others have](#tools-that-nobody-asks-whose-record-it-is), and a platform from before migration 0066 refuses a checkpoint with a field it does not know
(`invalid_payload`). Calls go on and receipts arrive, but the platform hears no checkpoint and calls the gateway silent after five
minutes. An older gateway with a newer platform works.

The platform keeps, per gateway:

- `verified_seq`: receipts 1..n are all present and each links to the one before;
- `gaps`: missing sequence numbers up to the highest one received or named by a checkpoint.
  Receipts can arrive late and out of order; a gap closes when they come in;
- `events`: what a correct gateway never sends. `conflict` is a second, different receipt for
  a sequence number or receipt id (a gateway restarted without its saved head, or a forgery
  with a stolen key). `link_mismatch` is a receipt whose `prev` is not the stored digest.
  `checkpoint_mismatch` is a checkpoint that names a different digest than the stored receipt.

## Running the gateway

`agentrel-gateway` (in [`packages/gateway`](../../packages/gateway)) is a small HTTP service
that runs next to the agent, in the operator's network. The agent calls
`POST /tools/{tool}` with `{"arguments": {...}}` instead of the tool itself. For each call the
gateway:

1. checks the agent's credential (`Authorization: Bearer …`, compared in constant time) and
   refuses unknown callers with 401, without a receipt: there is nobody to attribute it to.
   It does so before it reads the request's body, and refuses a body over `max_request_bytes`
   (5 MB) with 413 without reading it to the end. An answer of a tool over `max_response_bytes` (5 MB) is cut
   off too: the agent gets a 502 `upstream_too_large` that says the call was made;
2. reads the approval the agent names from the system of record itself (the agent only names
   it, so it cannot claim one it does not have);
3. decides with the guardrail policy (ADR-0015), using facts it recorded from earlier upstream
   answers in the session (who owns an order, what is refundable), never facts the agent sends;
4. calls the upstream with **its own** headers and, for critical tools, a single-use capability
   token. The agent's `Authorization`, cookies and proxy credentials are never forwarded; a
   config that tries to forward them does not load;
5. signs the receipt and writes it to the local spool, flushed to disk, before answering.
   Concurrent calls share one flush, done off the event loop, and only flushed receipts are
   sent to the platform. If the spool cannot be written or flushed, the gateway stops taking calls (503) and `/health` says `stopped`:
   no call happens without a receipt. When there is room again [it goes on by itself](#running-it-for-long). A call that goes upstream is first written to the
   **intent journal** (`<spool_dir>/intents`, flushed to disk; if it cannot be written the
   call is refused with 503, and so are the next ones until it can be written again). A gateway killed after the upstream
   answered and before it signed finds the call there when it starts again and signs a receipt
   for it with `upstream.unknown: true`: the call happened, its result is not on record. The
   console marks such a receipt *outcome unknown* on the gateway's page and in an execution's
   receipts, so it does not read as an ordinary allowed call. A call that times out, or
   whose connection drops, after it was sent is signed the same way without a restart; one
   that never connected is not (it never left). If the route has a `reconcile` lookup, the
   gateway then asks the system of record what became of it
   ([Reconciliation](#reconciliation)). A last spool line cut short by a stop mid-write is set
   aside as `torn-<time>.jsonl` when the gateway starts: it was never flushed whole, so never
   answered nor sent, and the call's intent signs it again.

Every answer carries `X-Agentrel-Receipt` (the receipt id) and `X-Agentrel-Decision`. If there is an `X-Agentrel-Note`, [give it to the model](#what-the-answer-shows-when-the-work-is-done) with the answer. A refused
call is a 403 with `{"error": {"code": "guardrail", "outcome", "rule", "reason"}}`, and is signed
like any other. `POST /sessions/{id}/close` signs a close receipt with the number of calls the
gateway saw in the session. A session belongs to one agent credential: another credential
sending the same id has a session of its own. A session idle for `session_idle_s` (3600) is
forgotten. The agent sends `traceparent` and `X-Tool-Call-Id`
(`gen_ai.tool.call.id`) so each receipt names the span that reported the call.

`mode: log_only` makes the same decisions and records them, but lets every call through: the
receipt keeps the policy's decision and `mode` marks it as not applied. Use it to try a policy
on live traffic before enforcing it.

The config is YAML. The demo's is
[`examples/customer-service/gateway/gateway.yaml`](../../examples/customer-service/gateway/gateway.yaml):

```yaml
gateway_id: cs-gateway
agent: customer-service
mode: enforce                       # or log_only
policy: ../src/cs_demo/guardrails.yaml
signing: {key_id: cs-gateway/1, key_file: gateway.key, custody: file}
spool_dir: spool
token_key: env:CS_GATEWAY_TOKEN_KEY   # shared with the backend that checks tokens
observer: cs_demo.gateway_hooks:observe   # records facts from upstream answers
agents:
  - {credential_id: cs-agent, token: env:CS_GATEWAY_AGENT_KEY}
upstreams:
  backend: {url: http://localhost:8101, forward_headers: [X-Sandbox-Id]}
tools:
  lookup_order: {upstream: backend, path: "/tools/orders/{order_id}"}
  verify_customer: {upstream: backend, method: POST, path: /tools/verify_customer,
                    body: arguments, secret_args: [code]}   # left out of digest and preview
  find_refund: {upstream: backend, path: /tools/refunds, query: {idempotency_key: idempotency_key}}
  execute_refund: {upstream: backend, method: POST, path: /tools/refunds, body: arguments,
                   enforced: true, approval: {tool: check_approval, id_arg: approval_id},
                   reconcile: {tool: find_refund, args: {idempotency_key: idempotency_key},
                               found: refunds}}
```

**A lookup that finds nothing.** Many services answer 404 when there is nothing to find. The gateway cannot
tell that from a wrong address, so an agent that reports such a call as completed contradicts the receipt. If
404 (or 410) means "nothing found" for a route, say so there:

```yaml
lookup_order: {upstream: backend, path: "/tools/orders/{order_id}", empty_status: [404]}
```

The receipt then says `upstream.empty` and the call counts as completed. It is the operator's to say, not the
agent's, and only for `GET`: a change that finds nothing did not happen. Leave it out where the same service
also answers 404 for an address it does not know.

**Keep the signing key in a vault.** An ed25519 key in the transit engine of HashiCorp Vault or OpenBao signs
without leaving it:

```yaml
signing:
  key_id: cs-gateway/2026-12
  custody: kms
  vault: {url: "https://vault.example.com:8200", key: cs-gateway, token_file: /run/vault/token}   # or token: env:VAULT_TOKEN
user_key: env:CS_USER_KEY        # end users are hashed with this, at least 16 characters
```

If its certificate is of a CA of your own, add `ca_file: company-ca.pem`. Make the key with
`vault write -f transit/keys/cs-gateway type=ed25519` (or `bao write …`); the token needs `read` on
`transit/keys/cs-gateway` and `update` on `transit/sign/cs-gateway`. `agentrel-gateway pubkey --config gateway.yaml` prints
the public key to register. When the vault is away, `/health` answers 503 with `no_signer` and calls are refused. That goes away by
itself within seconds of the vault being back. A call that was under way is answered with 503
`signer_unavailable`, and signed later with what really came of it (`unsigned` in `/health` counts those that wait).
So **do not restart the gateway on `no_signer`**: it would lose no call, but sign those as of unknown outcome.
`stopped` means that its disk cannot be written. That passes by itself too, unless `/live` answers 503 ([which is which](#running-it-for-long)). More:
[ADR-0042](../adr/0042-signing-keys-that-stay-in-a-vault.md).

### More than one gateway process

Without this, each counts a session's calls for itself and a limit of one
becomes two. Give each its own `gateway_id`, signing key and `spool_dir`, and all of them:

```yaml
shared_dir: /shared/cs-gateway   # a disk they all write, with file locks (local, or NFS 4)
user_key: env:CS_USER_KEY        # the same secret for all, at least 16 characters
```

Register the others as a copy of the first (`copy_of`, or "Another process of" in the console). The platform then opens a
[finding](#in-production) when two running copies do not share the same folder, also when each has one of its own. Two that
are not registered as copies are compared once a session went through both, or when both have a
[total](guardrails.md#how-much-in-a-day) of the same name. The agent needs the same `credential_id` at
all of them. Agent versions keep
declaring the first one's name. Balance on `X-Session-Id`, so that a session stays at one gateway: the limits hold
anyway, but a trace whose calls are in two chains cannot be decided
([ADR-0041](../adr/0041-several-gateways-one-session.md)).

**Copies also know each other's changes.** Two copies change one bank account at nearly the same time, and the answer to one of the two is lost. The other copy does not say "done" for certain, because the lost change can still arrive. And a change that another copy made later is no alarm for a [second look](#does-it-stay-so). It is on for every tool with a `status` under `reconcile`, and costs up to 3 ms for each such change
([ADR-0068](../adr/0068-copies-know-each-others-changes.md)). Update all copies: an older one does not announce its changes.

### Sessions in PostgreSQL

On several machines a folder needs a network disk with working locks. A database does without
([ADR-0046](../adr/0046-sessions-in-postgresql.md)). Install `agentrel-gateway[postgres]` and give each gateway, instead of `shared_dir`:

```yaml
shared_db: env:CS_SESSIONS_DB    # postgresql://gateway:…@db/sessions?sslmode=verify-full
user_key: env:CS_USER_KEY
```

The gateway makes its tables on the first start. If its account may not create tables, make them yourself:

```sql
CREATE TABLE agentrel_gateway_sessions (
    agent text NOT NULL, key text NOT NULL, body text NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY (agent, key)
) WITH (fillfactor = 70);
CREATE TABLE agentrel_gateway_proofs (
    agent text NOT NULL, id text NOT NULL, ends timestamptz NOT NULL, PRIMARY KEY (agent, id)
);
CREATE TABLE agentrel_gateway_stores (agent text PRIMARY KEY, id text NOT NULL);
CREATE TABLE agentrel_gateway_totals (            -- needed when the policy has `totals`
    agent text NOT NULL, key text NOT NULL, body text NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY (agent, key)
) WITH (fillfactor = 70);
CREATE TABLE agentrel_gateway_changes (           -- needed when a tool has `reconcile.status`
    agent text NOT NULL, call text NOT NULL, place text NOT NULL, wants text NOT NULL,
    sent timestamptz NOT NULL, ends timestamptz NOT NULL, done boolean NOT NULL, PRIMARY KEY (agent, call)
);
CREATE INDEX agentrel_gateway_changes_place ON agentrel_gateway_changes (agent, place);
GRANT SELECT, INSERT, UPDATE, DELETE ON agentrel_gateway_sessions, agentrel_gateway_proofs,
    agentrel_gateway_stores, agentrel_gateway_totals, agentrel_gateway_changes TO gateway;
```

`agentrel_gateway_changes` is new with [ADR-0068](../adr/0068-copies-know-each-others-changes.md): make it before you update the gateways. Without it every call is refused, and the log names the missing table.

The tables hold counters and hashes, no answers, and arguments only of [calls that were left open](#what-became-of-an-earlier-call). While the database is away calls are refused with 503
`sessions_unavailable`, `/ready` answers 503, and the gateway goes on by itself when it is back. Connect directly or through a pooler in session mode, not in
transaction mode.

**A fact the agent did not look up.** The policy decides with facts, and refuses when nobody has read them.
Say where they come from, and the gateway reads a missing one itself before it decides:

```yaml
facts:
  refund_policy: {tool: get_refund_policy}
  "orders.{order_id}": {tool: lookup_order}   # called with the order_id of the call; `args` maps other names
```

The key is the beginning of the fact's path in the policy. The tool is a `GET` route, or an MCP tool whose
`labels` say that it changes nothing, and the `observer` turns its answer into the fact. The agent does not see
the answer. The receipt lists the lookup in `facts_read`. If it fails, the call is refused as before
([ADR-0040](../adr/0040-facts-the-gateway-reads-itself.md)).

**A fact that changed since.** The session keeps what it read. If somebody else refunds the order in
between, the gateway would still decide with the old amount. For what money or records depend on, let it be
read again:

```yaml
facts:
  "orders.{order_id}": {tool: lookup_order, refresh: before_change}   # the default is `never`
```

Every call of a tool that is `critical` or labelled `changes_state` or `external_comms` is then decided with
what the source says now. If it cannot be read, the call is refused. Tools that only read go on with what
the session has. It costs about one more answer of the backend per call. A sentence in the prompt does not
replace it: [a real model](../research/fact-refresh.md) told to look before a refund did not look again in 16 of 30.

- `never` is the default. At its start the gateway warns about each tool that changes something and compares
  a fact that is not read again. Write `refresh: never` to say that it is meant.
- A repeated call that was carried out before, and would be refused now, is answered with the rule
  `already_done`. It is a refusal, since nothing is done again, and no approval is asked for.
- A refusal about something that changed says so, and names the tool to ask again. Leave that sentence in what your
  agent gets: without it, agents told the customer that nothing was refunded.
- Let the record say when and through which channel it was changed. "1,000 refunded" alone does not tell an agent
  whether it was its own refund or one made by phone. Take the channel from a fixed list, not from free text.
- Give such a tool a `reconcile` lookup too (below). When an agent repeats a call because the answer was
  lost, the gateway first asks whether the first one happened, and the agent hears `duplicate` or
  `already_done` instead of "the amount is too high".
- **The backend still needs the last word.** Between the gateway's reading and the backend's writing
  somebody else can be faster. Check the amount in the same transaction, or accept a write only if nothing
  changed (in the demo: `expected_refunded_amount`, or a 409).
- Read from where the data is written. A cache or a replica that lags brings the old amount back.
- Update the gateway before its configuration: an older one does not know `refresh`, and does not start.
- The source's answer has to give every fact the rules ask for under its path
  ([ADR-0049](../adr/0049-facts-read-again-before-a-change.md)).

A tool with no route is refused (`no_route`). Secrets are `env:NAME` references; the signing key
file must be readable by its owner only.

```bash
uv run agentrel-gateway keygen --out gateway.key      # prints the public key to register
uv run agentrel-gateway pubkey --key-file gateway.key # prints it again
uv run agentrel-gateway serve --config gateway.yaml --port 8300 \
  [--key-file F] [--spool-dir D] [--upstream backend=http://host:8101] [--platform URL]
```

The flags override the file for one deployment. With `--platform` (and the gateway key in
`AGENTREL_GATEWAY_KEY`) the gateway sends what the spool holds every 2 seconds and a checkpoint
every minute; a platform outage only grows the spool. To run more than one gateway
for an agent, give them a shared folder (above).

**What a restart forgets, and what not.** The facts and the customer a session knew are gone, and the policy
refuses until the agent has looked them up again. How often a tool was called, which idempotency keys were
used, what the session has seen (`session_risk`) and whose session it is are kept in
`<spool_dir>/sessions`, because without them the session would get a clean start. A file there that cannot be
read does not count as empty: what the policy limits is refused in that session (`session_state`). The files
hold no answers, and arguments only of [calls that were left open](#what-became-of-an-earlier-call). They are written before the call goes out but not flushed, so a power loss,
unlike a stop, can lose the last call. Keep `spool_dir` on a volume.

### Running it for long

**Whether to send it calls, and whether to restart it** are two questions ([why](../adr/0072-a-gateway-that-runs-for-long.md)):

| | 200 | 503 |
|---|---|---|
| `GET /ready`, for a load balancer | calls are taken | `stopped`: the disk cannot be written. `no_signer`: the vault is away. `sessions_unavailable`: the shared folder or database is away. All three pass by themselves |
| `GET /live`, for whoever restarts it | leave it alone, whatever `/ready` says | `needs_restart`: receipts could not be flushed, and only a start can read what is on the disk |

`GET /health` says the same as `/ready`, with details. All three can be read without a credential. After a full disk the gateway tries again every second. It signs what was under way first, and
then takes calls again. Leave at least a few megabytes free: it writes 1 MB into each of its folders to see if there is room.

**How many calls at once.** One more is refused with 503 `too_many_calls` and `Retry-After: 1`. It was not made, counts in no limit and has no receipt:

```yaml
max_calls: 500                      # all tools together
upstreams:
  backend: {url: http://localhost:8101, max_calls: 200}   # the default, also for an MCP server
```

A tool that hangs keeps its calls until `timeout_s` is over. With a limit of its own it does not take the room of the others. Set it to what the tool's own service can take.
Each call needs up to three open files. The gateway asks for more by itself, and warns at the start if the system does not allow enough (`ulimit -n`, `LimitNOFILE` in systemd).

**Metrics and logs.**

```yaml
metrics: {token: env:GATEWAY_METRICS_TOKEN}   # turns on GET /metrics. Not an agent's credential
logs: json                                    # one object for each line; the default is text
```

```yaml
# prometheus.yml
scrape_configs:
  - job_name: agentrel-gateway
    authorization: {credentials_file: /etc/prometheus/gateway-token}
    static_configs: [{targets: ["gateway:8300"]}]
```

| Metric | What it is good for |
|---|---|
| `agentrel_gateway_calls_total{gen_ai_tool_name, outcome, error_type}` | `outcome` is `ok`, `open` (not known yet), `refused`, `needs_approval`, `question`, `tool_error` or `error`. With `error`, `error_type` says which: `too_many_calls`, `upstream_timeout`, `sessions_unavailable`, … |
| `agentrel_gateway_call_duration_seconds`, `agentrel_gateway_tool_duration_seconds` | how long the agent waited, and how much of that was the tool |
| `agentrel_gateway_calls_under_way{server}`, `agentrel_gateway_calls_max{server}` | how near a tool server is to its limit |
| `agentrel_gateway_ready`, `agentrel_gateway_needs_restart` | what `/ready` and `/live` say |
| `agentrel_gateway_backlog_bytes`, `agentrel_gateway_receipts_unsigned` | receipts that the platform does not have, and calls that wait for a signature |
| `agentrel_gateway_unresolved_calls`, `agentrel_gateway_tools_changed`, `agentrel_gateway_agent_stopped` | what a person should look at |
| `process_open_fds`, `process_max_fds` | open files, and how many there can be |

Four alerts to begin with. The numbers in them are ours, so change them to yours:

```yaml
groups:
  - name: agentrel-gateway
    rules:
      - {alert: GatewayTakesNoCalls, expr: agentrel_gateway_ready == 0, for: 1m}
      - {alert: GatewayNeedsRestart, expr: agentrel_gateway_needs_restart == 1}
      - {alert: ToolServerFull, expr: 'sum by (instance) (rate(agentrel_gateway_calls_total{error_type="too_many_calls"}[5m])) > 0', for: 5m}
      - {alert: ReceiptsPileUp, expr: 'delta(agentrel_gateway_backlog_bytes[30m]) > 10e6'}
```

**On Kubernetes.** Written from its documentation and **not tried on a cluster**. Each copy needs its own `gateway_id`, key and disk ([more than one](#more-than-one-gateway-process)), so make each a StatefulSet of one:

```yaml
spec:
  terminationGracePeriodSeconds: 60          # longer than your longest `timeout_s`, plus the sleep
  containers:
    - name: gateway
      command: [agentrel-gateway, serve, --config, /config/gateway.yaml, --host, 0.0.0.0, --port, "8300"]
      lifecycle: {preStop: {exec: {command: [sleep, "5"]}}}   # until no new calls are sent here
      readinessProbe: {httpGet: {path: /ready, port: 8300}, periodSeconds: 5, timeoutSeconds: 3}
      livenessProbe: {httpGet: {path: /live, port: 8300}, periodSeconds: 10, failureThreshold: 3}
      volumeMounts: [{name: spool, mountPath: /state}]        # `spool_dir`: a disk that outlives the pod
```

When it is told to stop (SIGTERM) the gateway takes no new connection and finishes the calls under way. Killed before that, it signs them at its next start as of unknown outcome.

## Reconciliation

A call signed as of unknown outcome happened, but nobody knows whether it took effect: the
upstream's answer never reached the gateway (it timed out, the connection dropped, or the
gateway stopped), or it only said that the work [will be done later](#work-that-is-done-later). For a tool with
`reconcile`, the gateway asks the system of record:

```yaml
execute_refund:
  ...
  reconcile:
    tool: find_refund                       # another tool, the lookup
    args: {idempotency_key: idempotency_key}  # the lookup's argument: the call's argument
    found: refunds                          # non-empty in the lookup's answer = it took effect
    settle_s: 60                            # default
```

- The intent of such a call also keeps the lookup's argument values and the headers the
  lookup's upstream gets from the agent's call (`forward_headers`, never credentials). A
  `secret_args` argument cannot be a lookup argument: its value would sit on disk.
- When the gateway signs the call as of unknown outcome, at once or on restart, it first lists it in
  `<spool_dir>/unresolved`. It looks the listed calls up at start and every `reconcile_s` (30
  seconds), with its own credentials.
- If the lookup finds the effect (`found` is non-empty), it signs a **reconcile receipt** with
  `outcome: committed`. If it does not (empty, or a 404), it signs `not_committed`, but only
  once `settle_s` has passed since the call was sent, so an upstream still working on it is
  not caught half way: set it past the longest the upstream may take to make an effect
  visible to the lookup (replica lag; for work that goes on, see `status` below). An answer without the `found` field
  decides nothing, nor does a lookup that fails or answers otherwise: tried again next round.
- **Work that goes on after the call**, such as a refund that a bank completes tomorrow, has a record before
  it is done. Say where its status is and which ones are final:

  ```yaml
  found: refunds
  status: {field: refunds.status, done: [completed], failed: [failed, canceled]}
  ```

  `field` goes through a list to each entry. A status in `done` is `committed`, one in `failed` (every entry, if
  there are several) is `not_committed` at once. **Any other status decides nothing**, also a missing one or one nobody
  thought of, however long ago the call was. The gateway asks again, the older the call the less often (after a tenth
  of its age, at most an hour), and in the end the platform asks a person (`outcome_unknown`). Without `status`, a record that is there means done.
- The reconcile receipt is a receipt in the chain: `reconciles` (the call's receipt id), the
  call's `tool` and `context`, `outcome` (`committed`, `not_committed`, or `no_longer` after a [second look](#does-it-stay-so)), and `lookup` (its tool, status, result digest and,
  if the upstream signs its answers, attestation over the reconcile receipt's id). It is not a
  call: closing receipts do not count it.
- `/health` reports how many calls are `unresolved`.
- A call without a value to look it up by (no idempotency key, or an empty one) is not looked up: the lookup would find what others
  did.
- **MCP tools can have a `reconcile` too**, and the lookup can be a route or an MCP tool, also of another server. An MCP lookup must
  only read, and the policy has to say so with its `labels`; otherwise the gateway does not start. `found` is a field of the
  tool's structured content, or of its text if that is JSON. A tool that reports an error decides nothing.

### What the answer shows when the work is done

That a tool answered does not say that it did anything. A tool that changed nothing and answered `{}` made a real model tell
[10 of 10 customers](../research/claims-model.md) that it was done. So say once, for each tool that changes something, what its answer has when the work is done:

```yaml
tools:
  change_address:                                     # MCP tools take the same line
    # upstream, method, path, body …
    answer: {field: order.address, done: ["{address}"]}               # what the call asked for
  refund:
    # …
    answer: {field: status, done: [completed], failed: [refused]}
```

This is the gateway's configuration. The policy's [`answer`](guardrails.md#whose-record-came-back) is another thing: whose record came back.

| The answer | The call | What the agent gets |
|---|---|---|
| has one of `done` | done | the tool's answer |
| has one of `failed` | failed, and may be made again | the tool's answer as an error (HTTP 422, or `is_error` over MCP) |
| anything else: `{}`, a renamed field, two of three | **open** | the tool's answer with HTTP 202, or over MCP with the sentence "its answer does not show that the work is done" |

- Through a list, every entry counts: `field: orders.status` is done when each order is.
- Values are compared as text: for `ok: true` write `["true"]`. `"{address}"` is what the call gave for `address`.
- The checks go by it. An open call is not taken for done by `tool_called`, `tool_order` and `claimed_action`, and a failed one counts as failed.
- **Over HTTP, give the model the header `X-Agentrel-Note` with the answer.** It says in one sentence what the code means, and a model does not see the code. Over MCP the sentence is in the result.
- Without a `reconcile`, a person is asked about an open call after a day.
- If the answer has nothing that shows it, let the tool return what it changed. Without `answer` every good answer but a 202 counts as done; the gateway's log names such tools when it starts.

**Better: let the gateway find out.** "I can't confirm it" is true and helps nobody. With a `reconcile` that has a `status`, the gateway reads the system of record once before the agent gets the answer. **Choose the record that the next step reads.** For an address that is
the parcel, not the order: the warehouse prints what the parcel says ([why](#which-record-to-ask)).

```yaml
  change_address:
    # …
    answer: {field: order.address, done: ["{address}"]}         # what the tool says it changed
    reconcile:
      tool: lookup_shipment
      args: {order_id: order_id}
      found: id
      status:
        field: address
        done: ["{address}"]                                     # is it the address this call asked for?
        failed_if:                                              # if not, and this: it is too late
          field: label_printed
          one_of: ["true"]
          message: the label is printed, so the parcel goes to the old address    # the agent hears why
      decides: true                                             # only this record says "done"
```

| The record shows | What the agent gets |
|---|---|
| done | the tool's answer and its own status, with the note "it shows that the work is done" |
| failed | an error, as above |
| not done, and `failed_if` | an error, with the note that the call may have changed something else and that making it again does not help. Then the `message` |
| not done, and the `answer` says changed (with `decides`) | an error, with the note that it is [half done](#half-done) and that a person has to put it right. Then the `message` |
| not done, and there is a [`first_record`](#half-done) | the same error, and the note goes by what that record shows |
| neither | 202, with the note that the record does not show it yet. It is looked up again later |

- The note names the lookup it was read with: "The system of record was read after this call, with lookup_shipment: …". So give a lookup a name that says what it reads. The agent hears that name also when it may not call the tool itself.
- The look takes only what is left of the tool's `timeout_s`. If the record cannot be read in that time, the call stays open, and the note does not speak of a look.
- Without `decides`, an answer that shows the work costs nothing extra. Neither does a 202: the tool says itself that it takes longer.
- **Write the `message`.** The gateway sees the field and not what it means. Without a reason a real model [gave 4 of 10 customers one of its own](../research/fact-alone-model.md#what-our-gateway-did-not-say). With one, [28 of 28 users heard the true one](../research/too-late-model.md), 2 of 30 without. It goes out in an HTTP header, so it is one line of plain ASCII, at most 300 characters; anything else is refused at the start. A model says it in the customer's language by itself.
- `"{address}"` works in `done` and `failed`. Its value is kept on disk until the call is decided, so it cannot be a `secret_args` argument.
- A record that shows the wanted state says "done" whoever wrote it. To know about *this* call, look it up by its idempotency key.

Why it is so: [ADR-0054](../adr/0054-a-tools-answer-shows-that-the-work-is-done.md), [ADR-0055](../adr/0055-the-gateway-looks-before-it-answers.md) and [ADR-0063](../adr/0063-the-record-the-next-step-reads.md).

#### Which record to ask

The label is printed, and the customer changes the address. The order takes the new one, the parcel goes to the old one. Of 20 such calls, so many were reported as done:

| Set up as | Tool answers `{}` | Tool answers with the order |
|---|---|---|
| `answer: order.address`, looks at the order | 20 | 20 |
| `answer: order.address`, looks at the parcel | 0 | **20** |
| looks at the parcel, `decides: true` | 0 | 0 |

- **Ask who acts on it next, and what that one reads.** The warehouse reads the parcel, the door reads the badge and not the directory, the payroll run reads the payroll and not the HR form. The gateway cannot find that out. With the wrong record it signs a wrong "done".
- **The second row is a trap.** The right record is there and nobody looks at it, because the answer already "shows" the work. If the tool writes one record and the next step reads another, set `decides: true`. Then the tool's answer alone is never "done": the record is read first, and if it cannot be read the call stays open.
- **The gateway names such tools when it starts.** A tool that changes something, has an `answer` and a `reconcile` that could decide, and does not say `decides`, is in the log: its record is not read once the answer shows the work. If the answer is enough, write `decides: false`, and the line is gone. For a tool without `answer` the log says that any good answer counts, and that its record is not read either.
- `decides` costs one read of that record per call. An `answer` beside it is still worth writing: its `failed` counts, and its `done` tells work that is [half done](#half-done) from work that changed nothing.
- With `decides`, through a list, every entry has to show it: an order in two parcels is done when both are. `failed_if` is looked at for each entry by itself, and only after `done`.
- After a `failed_if` the call counts as failed, and what it counted towards a [total](guardrails.md#how-much-in-a-day) stays counted, because something may have been changed.

#### Half done

The booking says 20 people, the kitchen cooks for 12. When the tool's `answer` says that the change was made, and the record that `decides` says that the work is not done, the gateway knows that both were said:

- the agent hears that it is half done and that a person has to put it right,
- the reconcile receipt has `half_done: true` beside `not_committed`,
- the platform opens the finding [`half_done`](#in-production) with the calls and what to do.

Nothing is taken back by itself. Checks and releases read the call as not done, as before. Update the platform before the gateways: an older one refuses a receipt with `half_done` or `first_record`, and a refused receipt is not sent again ([ADR-0066](../adr/0066-half-done.md)).

**So far that is the tool's word.** A tool that answers "20 people" and writes nothing looks half done too, and [6 of 20 users](../research/half-done-again.md) believed the 20 to the end. Let the gateway read the record that the tool itself writes:

```yaml
  change_people:
    # …
    answer: {field: booking.people, done: ["{people}"]}
    reconcile: {tool: lookup_kitchen, decides: true, …}         # the next step reads it, and it decides
    first_record:                                               # this tool writes it
      tool: lookup_booking
      args: {booking_id: booking_id}
      found: id
      status: {field: people, done: ["{people}"]}
```

| `lookup_booking` | It is | The agent hears |
|---|---|---|
| shows the 20 | half done, also if the tool did not say so or has no `answer` | that the booking has it and the kitchen does not, and that a person has to put that right |
| does not show it | not done, and no finding | that the tool said so and the booking does not show it, without the tool's own answer |
| cannot be read | half done if the tool said that it made the change | that only the tool says so |

- With a real model [4 of 20 users](../research/first-record.md) first heard the false 20 with it, 18 of 20 without. Those four saw the tool's answer beside the gateway's sentence.
- **So an answer that this record contradicts is not passed on.** The agent gets a 422 `not_done` (over MCP an error result) and the sentence. Then [0 of 36 users](../research/held-back.md) were told that the change was made, and 6 of 38 when the answer was passed on. That needs an `answer`: without one the gateway does not know what the tool claims. An [observer](#running-the-gateway) sees the tool's answer before that.
- Better: let the tool return what it has written, and not what it was asked.
- It is read only when the record that decides says that the work was not done. Work that is done costs no extra read.
- It needs `reconcile` with `decides: true`, and it must ask for something else than `reconcile` does. The same record under another name is refused at the start.
- The look takes only what is left of the tool's `timeout_s`. After an answer that was lost it is made in the background.
- **A record that is behind:** "does not show it" is signed only when `settle_s` has passed since the call and a second look says the same. Until then `/health` counts the call as `unresolved`. The agent does not wait for that.
- A record without the `field` counts as not read, and the log names it. Look there after the first such call: a wrong name is found that way.
- The reconcile receipt has the reading under `first_record`: tool, status, digest, and `shows`.

Without a `first_record`, and without an `answer` or after one that was lost, the gateway cannot know, and says only that something else may have changed ([ADR-0067](../adr/0067-the-first-record.md)).

**Does the tool itself write the record that decides?** Many do: `move_meeting` writes the meeting, and everybody looks there. Then nothing can be half done. Say so:

```yaml
  move_meeting:
    answer: {field: starts, done: ["{starts}"]}
    reconcile:
      tool: lookup_meeting
      decides: true
      status: {field: starts, done: ["{starts}"], failed_if: {field: cancelled, one_of: ["true"]}}
      # …
    first_record: same
```

Without it a tool that says "moved" of a cancelled meeting looks half done, and a person is called for nothing. With it the agent hears that the record does not show what the tool says, without the tool's own answer, and there is no finding. It costs no extra read.

**Which tools have neither?** The gateway names them at its start, and on its page in the console under *Done work*: "only the tool's own word says whether it is half done". Only those are named whose record can say no, with `failed`, `failed_if` or the `failed` codes: otherwise a call that the record does not show stays open, and is never half done. That is no error and stops no release. Update the platform before the gateways: an older one refuses a checkpoint with this list.

**Better still, do not let it out.** What is too late can be refused before anything is changed, with a [fact that is read again](#running-the-gateway) and a constraint [about that fact alone](guardrails.md#policy). The observer only passes on what the parcel says:

```python
def observe(tool, args, result, session):
    if tool == "lookup_shipment":
        said = {"label_printed": result.get("label_printed")}
        session.facts.setdefault("shipments", {})[args["order_id"]] = said
```

```yaml
# gateway.yaml
observer: my_shop.hooks:observe
facts:
  "shipments.{order_id}.label_printed": {tool: lookup_shipment, refresh: before_change}
# policy.yaml
tools:
  lookup_shipment: {labels: [reads_private]}
  change_address:
    labels: [changes_state]
    constraints:
      - {fact: "shipments.{order_id}.label_printed", op: eq, value: false, message: the label is printed}
```

If the parcel cannot be read, does not have the field, or says `null` or `"false"`, the call is refused too, and the reason says that it cannot be verified and not that the label is printed. **Keep `decides` as well:** a label printed between the gateway's look and the tool's writing gets through, in 40 of 40 tries that were made so.

#### Does it stay so?

"Done" is true when the gateway looks. An older call can arrive later, and an import at night can write the old value back.

**An older call that is still open.** The customer wants address X, the answer is lost, and the customer now wants Y. As long as nobody knows what became of X, the call for Y is answered with 202 and this note, although the record shows Y:

> The work is done now. Another call that asked for something else in the same record has had no answer yet, and can still arrive and replace it. So it is not certain that it stays like this.

Nothing to set up. It counts for every tool with a `status` that is looked up at the same place, so also for `cancel` and `ship` of one order. After `settle_s` the record decides, and one of the two calls is signed as done.

**A second look.** Say when the record is read once more:

```yaml
reconcile:
  tool: lookup_employee
  args: {employee_id: employee_id}
  found: id
  status: {field: iban, done: ["{iban}"]}
  decides: true
  look_again_s: 86400        # a day later: after the import of the night, before the salaries
```

- If the work is not there any more, the gateway signs `no_longer`, and the platform opens the finding [`no_longer_done`](#in-production). The call itself stays done: that was true.
- If a later call through this gateway, or through a copy that [shares its sessions](#more-than-one-gateway-process), changed the same place, there is no look and no alarm.
- **Choose the time by the next step.** After whatever usually overwrites it, and before what cannot be undone: the salary run, the truck.
- **Name in `done` every state that follows, too:** `[shipped, delivered]`. With `[shipped]` alone, each parcel that arrives is an alarm.
- What somebody changes by hand in the back office is an alarm as well, and so is a change through a gateway that does not share its sessions with this one. For records where that is common, leave it out.
- The value it looks for stays on disk until then, in `<spool_dir>/again`. `/health` counts them as `second_looks`.
- Update the platform before you set this: an older one refuses the receipt.

**What prevents it is the backend.** A change names the version it saw, and the backend refuses it when there is a newer one:

```http
PUT /employees/E-7/iban
If-Match: "7"

412 Precondition Failed
```

Then an old call that arrives late changes nothing, whoever sent it. In a count of 133 orders of events the gateway alone said and signed "done" in 27 while the parcel went elsewhere and nobody heard of it; with both rules in none
([what was tried](../adr/0064-does-it-stay-so.md#tried)). They notice it. Only the backend can stop it.

### Tools without a proof

A tool that changes something and has neither an `answer` nor a record with `decides` is done with every good answer, also with `{}`. The gateway says so in its log when it starts, and signs their names into each checkpoint. Its page in the console shows them under **Done work**:

| The page says | It means |
|---|---|
| any good answer counts as done, also an empty one: `cancel_meeting` | the tool has no proof |
| the policy does not say whether these change something: `share_file` | an MCP tool without `labels`, and without a proof. A route is known by its method |
| shown for every tool that changes something | there is none of either |
| it does not say: a gateway from before this check | nothing is known. That is not "none" |

A tool leaves the list with the first checkpoint after the gateway was started with its `answer` or `decides`. That a proof is there does not say that it is [the right one](#which-record-to-ask).

A release policy can ask for it with `evidence.require_work_shown: true` (off by default). The rule `work_shown` then fails the release if the gateway that the version declares, or a running copy of it, has such a tool. It is `MISSING_EVIDENCE` if the version declares no gateway, if the gateway or a running copy has not reported, or if the policy leaves the labels of a tool open. Why: [ADR-0065](../adr/0065-what-counts-as-done-is-visible.md).

### Tools that nothing stands in the way of

A tool that changes something, with no rule about what a call does or how often it is made and no approval, can be called by the agent as it likes. The gateway names such tools in its log when it starts and in each checkpoint. Its page in the console shows them under **Free to act**:

| The page says | What to do |
|---|---|
| no rule about what they do or how often, and no approval: `remove_person` | give the tool [`approval`, `constraints` or a `rate_limit`](guardrails.md), or leave it, if that is meant |
| the policy says that they change nothing, their server says that they do: `archive_folder` | look at what the tool does, and put its `labels` right. Until then facts are not read again for it, and nobody hears that its work is not shown |
| no rule either, and the policy does not say whether these change something: `share_file` | give the MCP tool its `labels` |
| every tool that changes something has a rule | nothing. It does not say that the rules are good ones |
| it does not say: a gateway from before this check | update the gateway |

The form of the arguments, who may call and `idempotency` are no such rules: they let a wrong call through. **Update the platform and run its migration before you update the gateways.** Why: [ADR-0071](../adr/0071-tools-that-nothing-stands-in-the-way-of.md).

### Tools that nobody asks whose record it is

`change_address` takes an `order_id` and has a rate limit. Other tools that take one are asked whose order it is, and this one is not: it changes anybody's. The gateway names such tools in its log and in each checkpoint, also those that only read. The page shows them under **Whose record**:

| The page says | What to do |
|---|---|
| `change_address` takes `order_id` without the rules `tenant`, `ownership` that the policy has for it elsewhere | give the tool the rules, or better, write them [once at the object](guardrails.md#whose-record-a-tool-may-touch) |
| not known which arguments these take: `share_file` | give the tool its `arguments` in the policy. Those of an MCP tool are known once an agent has listed the tools, or from the start with [pins](../adr/0039-tool-definitions-a-person-has-read.md) |
| `move_items` may be called with a name that nobody looks at, for a second record, in the call itself, `items.*` | with `objects`: the policy checks `order_id`, and a call may have an `Order_ID` beside it. Give the tool `arguments` with `additionalProperties: false`, also for the objects inside them |
| `issue` is told without `owner`, `repo`, which `close_issue` cannot be called without | with `objects`: if there is an issue 12 in every repository, another one's passes for the caller's own. Give the object an [`id` with every part](guardrails.md#a-record-that-takes-several-arguments). If the number is enough, there is nothing to do |
| the policy says that these name no record, and not why: `send_email` | with `objects`: look at what the tool takes. If it is a record under another name, such as `ref`, write what it `touches`. If it makes something in a person's name, make the person an object. Otherwise write [`touches_nothing`](guardrails.md#whose-record-a-tool-may-touch) and why |
| `escalate_to_human` names no record, by the policy: opens a ticket | read whether that is true. Nothing checks it |
| no tool is without a rule that others have for the same argument | nothing. If no tool has the rule, it says this too |
| it does not say: a gateway from before this check | update the gateway |

**Update the platform and run its migration before you update the gateways.** The lines about names, about parts and about tools that name no record came later and need no migration, but an older platform refuses their fields too. Why: [ADR-0073](../adr/0073-rules-belong-to-the-object.md).

### Work that is done later

Some tools only take the work: "accepted, we will pay it out". That is no yes. With `status` in the tool's `reconcile`, the
gateway follows a call that was answered with **HTTP 202** until the system of record names a final state, and signs which it
was. Nothing else to set up.

A tool that says it in other words, such as a payment API with 200 and `pending`, or any MCP tool, also needs its `answer` from above.

```yaml
answer: {field: status, done: [completed]}                                        # in the call's own answer
reconcile:
  tool: find_refund
  args: {idempotency_key: idempotency_key}
  found: refunds
  status: {field: refunds.status, done: [completed], failed: [failed, canceled]}  # in the lookup's answer
```

**If the tool can be asked only by the number it gave the work**, say where its answer has it:

```yaml
reconcile:
  tool: get_job                                     # path: /jobs/{job_id}
  args_from_answer: {job_id: job.id}                # or header:location, header:operation-location
  found: id
  status: {field: status, done: [succeeded], failed: [failed, canceled]}
```

**If its status page says it only with the HTTP status** (202 while it works, then 200, or a redirect to the result):

```yaml
reconcile:
  tool: get_job
  args_from_answer: {job_id: header:location}
  status_code: {done: [200, 303], failed: [422]}    # instead of `found` and `status`
```

A redirect is taken as an answer and not followed. Codes that say nothing about the work cannot be named: 401, 429, 5xx, or 404, because pages of finished work are
deleted too. Look first whether the page answers 200 while it is still working, or sends you to a login with 302: both would be signed as done.

- Of an address (`https://api.example/v2/jobs/J1000?sig=…`) only the id is taken. The gateway does not go where an answer sends it.
- If the answer was lost, so was the number, and a person has to look. Prefer `args` with your own key where the tool takes one.
- **Try the lookup once with a made-up value.** It must find nothing. An API that ignores a parameter it does not know gives everybody's records, and the gateway
  would sign "took effect" for work of somebody else.

For both ways:

- Every answer that does not say one of `done` is followed. States are compared as text; for `done: true` write `["true"]`.
- The agent gets the tool's answer. Over MCP, which has no status codes, a sentence is added to a 202: that the tool accepted the call
  and has not said that it is done. **Over HTTP the sentence is in the header `X-Agentrel-Note`: give it to the model.** With the code alone a real model told the customer
  "I've refunded" in [10 of 10 conversations](../research/accepted-work-model.md).
- The receipt has the status and `unknown: true`.
- If the lookup finds nothing, that is no "no", unlike after a lost answer: the queue may be slow, or the job deleted.
- Until it is decided, the checks do not take the call for done: `tool_called`, `claimed_action` and a `tool_order` that needs it
  first are inconclusive. If the work fails, the call counts as failed. `trace_receipt_match` passes then, because the agent reported
  the answer it got.
- The console shows *answered, not shown to be done*. After a day (`AGENTREL_ACCEPTED_CALL_GRACE_S`) a person is asked.
- A tool that answers 202 without a `status` in its `reconcile` is not followed; the gateway's log names it once.
- A refund that is taken back after it was done is not seen: the gateway stops asking at a final state.

What was tried, and why it is built so: [ADR-0051](../adr/0051-work-that-is-done-later.md).

### What the platform does with it

The platform shows the outcome beside the call: *took effect (reconciled)* or *not done
(reconciled)* on the gateway's receipts (the API adds `reconciled` to the call) and in an
execution's receipt table, which reads it when the page is opened. Two reconcile receipts for
one call that disagree fail `trace_receipt_match` (`reconciliations_differ`). The checks take a
reconcile receipt's outcome only once the gateway's chain is verified through the trace's last
receipt: a missing receipt anywhere before that could be another reconcile receipt that
disagrees. A call no reconcile
receipt decides opens an `outcome_unknown` finding ([In production](#in-production)).

The checks read the decision too. A call reconciled as *took effect* counts as completed for
every check of the tool path, though the agent's span says it failed: `tool_called` passes,
says so in its reason (`reconciled`, `reported_status` in its evidence), and is as trusted as
the reconcile receipt (`authenticated`, or `verified` when the upstream signed the lookup's
answer). An evaluation run waits for the decision as long as for the closing receipt
(`AGENTREL_RECEIPT_WAIT_S`, 10 s by default); one that arrives later does not change the stored
results, and the execution's receipt table marks it *after the checks ran* and lists the
trace's receipts that arrived after the checks. A production monitor checks the trace again
when it arrives. A call the agent reports as failed for which the gateway signed nothing (it was
down) is shown as *never reached the gateway* and does not fail `trace_receipt_match`. A call
the agent reports completed but whose answer the gateway never saw keeps the match undecided
until the system of record says: a success the gateway did not see is not taken on the
agent's word. An MCP result with `isError` is signed with `upstream.tool_error: true`, so a
span reporting it completed is a contradiction.

The restarted gateway also closes each session that had a call in flight (`close` with
`reason: crashed`, shown as *close · after crash*): every call it made for the session before
it stopped is in the chain before that receipt. Every start after the first then signs a
`start` receipt (*gateway started*, with the number of calls it recovered), whether it stopped
cleanly or crashed. The gateway forgot its sessions, so if the agent goes on, its next close of
a session counts only the calls after the start, and the platform counts the same way: a trace
whose calls straddle a restart still matches. Older gateways sign no start receipt; with them a
session that had no call in flight when the gateway stopped stays undecided.

The lookup's answer is the system of record's word as the gateway signed it; it is attested
only where that upstream signs its answers.

An MCP call counts as of unknown outcome when it was sent and no answer came that says how it went: the connection was
lost, the time was up, the answer was cut off or was not a result. A call that was never sent is not unknown, nor is one that the
server answered with an error.

## Who the call is for

By default the receipt repeats the user the agent names in `X-End-User` (as a keyed hash), and says
nothing about whether that is true. To have it proved, let your application send a token with each call
([ADR-0034](../adr/0034-who-a-tool-call-is-for.md)):

```yaml
agents:
  - {credential_id: cs-agent, token: env:CS_GATEWAY_AGENT_KEY, actor: agent://customer-service}
subject:
  issuer: https://login.example            # the token's iss
  audience: cs-gateway                     # its aud: this gateway
  jwks_url: https://login.example/jwks     # or jwks_file
  principal: {customer_id: sub}            # what ownership rules may read from it (optional)
  tenant_claim: tenant                     # optional
```

The token is a signed JWT (ES256, RS256 or EdDSA) from your authorization server, usually by token
exchange (RFC 8693): `sub` is the user, `act.sub` is this agent's `actor`, `aud` the gateway, and `scope`
what it may do. Send it as `X-Subject-Token`, or over MCP as `_meta["agentrel/subject_token"]`. It never goes
upstream, and a receipt keeps only its digest.

| The call | The receipt |
|---|---|
| has a token that verifies | names the token's user, `verified: true`, with `iss`, `actor`, `scope`, `token_digest` |
| has no token | names the user the agent said, `verified: false` |
| has a bad or expired token | BLOCK, `subject_token_invalid` |
| has a token issued to another agent | BLOCK, `subject_actor_mismatch` |
| names another user than the session's first token | BLOCK, `subject_changed` |
| names another customer than the system of record knows in this session | BLOCK, `subject_conflict` |

Give each conversation its own session id: a session has one user. To refuse calls without a token, or
without a right, say so in the policy, per tool:

```yaml
tools:
  execute_refund: {subject: verified, scopes: [refunds:write]}   # else subject_required, scope_missing
```

### A token that only its owner can use

A copied token works for whoever has it. If your authorization server supports DPoP (RFC 9449), it can make
the token for a key that the agent holds (`cnf.jkt` in the token). Tell the gateway its own address, and it
asks for a proof with every call:

```yaml
subject:
  # ...
  proof: {url: https://gateway.example}    # required: false also takes tokens without a key
```

The proof is a small JWT, new for every call, in the `DPoP` header or in `_meta["agentrel/subject_proof"]`:

```python
proof = jwt.encode(
    {
        "jti": str(uuid.uuid4()),
        "htm": "POST",
        "htu": "https://gateway.example/tools/execute_refund",   # over MCP: https://gateway.example/mcp
        "iat": int(time.time()),
        "ath": base64.urlsafe_b64encode(hashlib.sha256(token.encode()).digest()).rstrip(b"=").decode(),
    },
    private_key, "ES256", headers={"typ": "dpop+jwt", "jwk": public_jwk},
)
```

| The call | The receipt |
|---|---|
| proves the token's key | `verified: true`, and `proof_key` is the key's thumbprint |
| has a bound token and no proof | BLOCK, `subject_proof_required` |
| has a proof for another token, key or address, an old one, or one used before | BLOCK, `subject_proof_invalid` |
| has a token without a key | BLOCK, `subject_proof_invalid`, unless `required: false` |

A bound token is refused by a gateway without `proof`, because it cannot check it. The agent's clock may be
10 seconds ahead and a proof is taken for 60 seconds (`max_age_s`). Update the platform before you turn this
on: an older one refuses receipts with `proof_key`.

### Sub-agents

Let a sub-agent call with a token of its own, made from the first agent's by token exchange, with only the
rights it needs. List it with the credential it runs behind:

```yaml
agents:
  - credential_id: cs-agent
    token: env:CS_GATEWAY_AGENT_KEY
    actor: agent://customer-service
    delegates: [agent://shipping-agent]
```

The receipt then names the sub-agent as `actor`, and who it had its rights from as `delegation`. Only the
sub-agent and its own scope count for access. Your authorization server has to see to it that they are not
more than the first agent had. The evaluator [`delegation_narrowing`](evaluators.md#rights-handed-from-agent-to-agent)
checks whether it did.

An agent that runs as a **program of its own** gets an entry and a credential of its own instead of a place in `delegates`. Its token
still says who it had its rights from. Send the same `X-Session-Id` from both: limits and idempotency keys are kept for each of the two, and what one has
seen ([`session_risk`](guardrails.md#what-a-session-has-seen)) counts for the other as well.

With a [`session_risk`](guardrails.md#what-a-session-has-seen) rule in the policy, each receipt also says what
the session had seen before the call (`session_taint`), the other agents under its id included.

With an [`answer`](guardrails.md#whose-record-came-back) rule, a call can be refused after it was made: the tool
returned somebody else's record, and the gateway kept it. The receipt says `BLOCK`, the rule in `reason`, and
`upstream.status` as the tool answered. A call refused before it went out has no `upstream.status`.

Update the platform before the gateway: an older platform refuses receipts with the new fields. In
`log_only` mode these refusals are recorded and not applied, like every other.

## No way around it

The gateway decides about the calls that come to it. Whether others are possible is a question of the network and of the
upstreams, and it can be tried ([ADR-0045](../adr/0045-no-way-around-the-gateway.md)). A tool is behind the gateway if the agent
**cannot connect** to its upstream, or if the upstream **refuses** a call without the gateway's token.

```yaml
token_key_file: token.key          # agentrel-gateway keygen --out token.key prints the backend's public key
boundary:
  token: env:CS_PROBE_TOKEN        # for the probe; never give it to the agent
  also: ["db.internal:5432", "1.1.1.1:443"]   # what the agent must not reach besides the upstreams
  refusals:                        # for tools with `enforced: true`
    execute_refund:                # a call without effect even if it is taken
      arguments: {order_id: ORD-000, amount: 0, currency: TRY, idempotency_key: boundary-test}
```

Run the probe **in the agent's own network**, not on your machine. With Docker:

```bash
docker run --rm --network container:my-agent -e AGENTREL_PROBE_TOKEN agentrel-py:dev \
  agentrel-gateway probe --gateway http://gateway:8300
```

It exits with 0 if there is no way around, 1 if there is one or it cannot be told, 2 if there is no result. The gateway signs what
was found, and its page in the console shows it. A way around opens a `bypass_possible` finding. Run it after each change of the network, and once a
week: a policy with `require_tested_boundary` takes a try for seven days (`AGENTREL_BOUNDARY_MAX_AGE_S`).
A [`docker_local` target with `isolation`](deployments.md#an-agent-that-reaches-only-its-gateway) does all of this with each deployment.

**In the backend**, refuse critical calls without a token. The public key cannot make one:

```python
from agentrel_guardrails.tokens import GatewayTokens, TokenError

tokens = GatewayTokens(["<public key>"])  # two keys while one replaces the other
tokens.check(request.headers.get("X-Gateway-Token"), tool="execute_refund", args=body, session=session_id)
```

It raises `TokenError` for a token that is missing, expired, used, or for other arguments. A backend with several processes also gives
`first_use`, so that a token used at one is known at all.

## Stopping an agent

**Stop agent** on the agent's page makes its gateways refuse every tool call within a few seconds, until a person lets it go on
([ADR-0056](../adr/0056-stop-an-agent.md)). There is nothing to set up: a gateway that sends to the platform also asks it, every two seconds,
whether its agent is stopped.

A program can stop it as well, for example one that watches the refunds. An `api` or `ci` key of an engineer is enough:

```bash
curl -X POST "$AGENTREL/api/v1/agents/$AGENT_ID/stops" -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"reason": "40 refunds in one minute"}'
```

Letting it go on takes a person who may review releases.

| You see | It means |
|---|---|
| **Refuses every call** | the gateway signed that it holds this stop |
| **1 call had already left** | it was on its way before the stop came. It cannot be called back; its answer is signed as always |
| **2 calls without a known outcome** | the gateway goes on looking them up in the [system of record](#reconciliation), which only reads |
| **Not confirmed** | the gateway has not said that it holds the stop. Its calls may still go out: end its process |

The agent gets `403` with the rule `agent_stopped` (an error result over MCP) and the sentence that nothing was done. It does not get your reason. Each refused call has
its receipt. The stop also holds in `log_only`, after a restart of the gateway, and while the platform is away.

It does not stop what the agent says, or calls that [go around the gateway](#no-way-around-it), and it undoes nothing. An evaluation of a version that
declares the gateway does not start while the agent is stopped. **Try it once before you need it.**

## Over MCP

Tools of MCP servers go through the gateway like HTTP routes. List each server and the tools
the agent may use:

```yaml
mcp_servers:
  helpdesk:
    url: https://helpdesk.example/mcp
    auth:                                   # the gateway's own OAuth client
      issuer: https://auth.example          # tokens are only requested from this server
      client_id: cs-gateway
      client_secret: env:HELPDESK_SECRET    # or private_key_file: key.pem (signed JWT, ES256)
      scope: helpdesk:read
    forward_headers: [X-Sandbox-Id]
    tools:
      search_knowledge_base: {}
      get_refund_policy: {}
      issue_credit: {enforced: true, secret_args: [otp]}
      kb_search: {tool: search}             # offered as kb_search, called as search
```

The gateway takes its token with the client credentials grant: the server's 401 names its
protected resource metadata (RFC 9728), that names the authorization server, whose metadata
(RFC 8414) must carry `issuer`; the token is requested for the server's URL (RFC 8707). A
server that leads elsewhere gets nothing: the call fails as `upstream_auth` and is signed. The
token is kept until the server refuses it. Without `auth`, `headers` may carry a static key
(`env:NAME`); `Authorization` cannot be set beside `auth` or forwarded from the agent.

The agent reaches these tools either way:

- **over HTTP**, `POST /tools/{tool}` as before. The answer is the MCP result
  (`content`, `structuredContent`, `isError`) with `X-Agentrel-Protocol: mcp`;
- **over MCP**, at the gateway's `POST /mcp` (streamable HTTP, stateless; 2026-07-28 clients and
  older ones that start with `initialize`). `tools/list` offers the configured tools as their
  servers describe them. Send the gateway credential and `X-Session-Id` as headers, and per
  call in `_meta`: `traceparent` (an MCP client usually adds it), and when the headers do not
  carry them `agentrel/session_id`, `agentrel/tool_call_id`, `agentrel/execution_id`,
  `agentrel/end_user`, `agentrel/subject_token`. A refusal or a failed call is a result with `isError` and
  `structuredContent.error`; every result carries `_meta["agentrel/receipt"]` and
  `_meta["agentrel/decision"]`.

**Pin what the servers say about their tools.** The model follows a tool's description, and the server can
change it at any time. Write the descriptions down, read them, and commit the file:

```bash
uv run agentrel-gateway pin --config gateway.yaml           # writes tools.lock.json, prints what differs
uv run agentrel-gateway pin --config gateway.yaml --check   # only compares; exit code 1 if a tool differs
```

With `tool_definitions: tools.lock.json` in the config the agent gets the text of the file. A tool that its
server describes otherwise is taken off the list and refused (`tool_changed`), and the platform opens a
`tool_changed` finding. If the change is meant, pin again, read the diff and restart the gateway. The gateway
looks every 30 seconds; `/health` lists the tools it refuses
([ADR-0039](../adr/0039-tool-definitions-a-person-has-read.md)).

Receipts are the same as for HTTP routes. `upstream.status` is 200 when the server answered (a
tool that reported an error says so in `reason`), and `result_digest` is over the result
without `_meta`. An enforced server gets the capability token in `_meta["agentrel/token"]`,
and the agent's `traceparent` goes on to it. To a 2026-07-28 server a call is one request once
the gateway knows its era; to an older one it is a short session per call. Not yet: upstream
attestations over MCP, questions for the agent's model (sampling), and resources and prompts.

#### A tool that asks its user first

"Shall I delete 40 folders?" Such a tool answers with a question before it does anything (MCP 2026-07-28). There is nothing to
configure: the gateway passes the question on if the agent's MCP client says that it can show one, and the client sends the
answer with the same call. The receipt of the first call says `upstream.asked`, the second one names it in `answers`.
Keep in mind:

- **The answer is decided like a new call.** An approval, a fact or a stop counts as it is then, not as it was when the tool asked.
- **It is good for this question only**: the same agent, session, tool and arguments, and once. Anything else is refused with the rule `question`.
- **A question counts for a `rate_limit`**, and its answer does not count again. A total counts only what was done.
- **A yes is no approval.** It comes from the agent's client. Where a person has to decide, use `approval` in the policy.
- **A question with an address to open** is not passed on, because the server chooses the address. If you trust it, set `question_links: true` for that server.
- **Say how the tool answers a no**, or the gateway cannot tell it from a yes: `answer: {field: status, done: [deleted], failed: [kept]}`. Without that, and without a `reconcile`,
  the outcome after a no is not known, also when the work ends later. The agent hears that, and no "done".
- **The question protects this tool only.** If the agent can also delete one folder at a time, it can go around the question, and [some do](../research/ask-and-wait-model.md#when-nobody-can-be-asked). Limit the other tool with a `rate_limit` or an `approval`.

An agent that calls over HTTP or with an older MCP version cannot be asked. It hears that nothing was done and that the user has not agreed yet.

#### A tool that starts long work

"Started, ask me with number w-1" is the answer of a tool that follows the Tasks extension of MCP. There is nothing to
configure here either. The gateway asks for the work as often as the server wishes, for the server's `timeout_s`. If it ends in
time, the agent gets the result as usual. If not, the agent hears that the work has started and is not done (202 over HTTP), and
the gateway goes on asking and signs what became of it. `answer` and `reconcile` are read when the work ends.
Set `timeout_s` to what the agent can wait. For what ends later, [let the agent ask](#what-became-of-an-earlier-call).

Update the platform before the gateways: an older one refuses receipts with the new fields
([ADR-0069](../adr/0069-a-tool-that-asks-and-a-tool-that-takes-long.md)).

#### What became of an earlier call

Work can end after the agent was answered. It started and took an hour, it was only accepted, or the tool did not answer in time.
The gateway finds out what became of it. Let the agent ask, with one line in the policy:

```yaml
tools:
  check_earlier_calls: {authentication: none, labels: []}
```

The gateway answers this tool itself, and it needs no route. Over MCP it is in the list of tools. **Over HTTP give it to your agent
yourself**: `POST /tools/check_earlier_calls` with `{"arguments": {}}`, and in its description say when to call it: "before you say or do
anything that depends on such work". [With less than that](../research/late-result-model.md#the-note-to-mia) 2 of 8 agents sent a colleague a false note. An answer that leaves the outcome open then says where to ask.

```json
{"calls": [{"tool": "order_badges", "arguments": {"event": "open day", "number": 25}, "sent": "2026-12-30T10:00:00+00:00",
            "outcome": "not done", "says": "The work ended with an error or was given up. …", "result": "the printer has no blank badges left"}]}
```

- `outcome` is `done`, `not done`, `not known yet` (it is still asked for) or `not known` (a person has to look).
- The agent hears only of its own calls in this session. It needs no number, so it cannot use a wrong one.
- A result goes through the policy's `answer` rule, and its labels count for the session.
- The list is forgotten with the session. Raise `session_idle_s` if your users come back after more than an hour.
- With the tool, the arguments of such calls are kept with the session as they are in the receipt: no secret ones, and masked.
- Once it is known how a call ended, every answer to this agent says that there is something to hear, until it has asked. **Over HTTP that is
  in the header `X-Agentrel-Note`: give it to the model.**
- With a `rate_limit` on this tool that is used up, or any other rule that would refuse it now, the agent is not sent there. It hears that it cannot
  ask right now, and not how the work ended. The tool only reads, so give it a limit per minute or none.
- The gateway cannot wake an agent up. If it calls no tool, it hears nothing.
- Update all copies of a gateway before you add the tool: an older one loses the list of a session it writes.

Why it is built so: [ADR-0070](../adr/0070-what-became-of-an-earlier-call.md).

`--mcp-server NAME=URL` and `--mcp-issuer NAME=URL` override the file for one deployment.

**In the demo:** `make tool-gateway` (port 8300) serves the config above and, with
`AGENTREL_GATEWAY_KEY` set, sends receipts to the local API. Agent version 4.3.0
(`v10-gateway`) calls every tool through it; `docker compose --profile full` runs it as
`demo-gateway`. Two of its tools, `search_knowledge_base` and `get_refund_policy`, are served by
the backend's helpdesk MCP server (`/mcp` on port 8101), behind its own small authorization
server; the gateway's client secret is `CS_HELPDESK_CLIENT_SECRET`, which `make setup`
writes to `.env`. That server also takes a signed JWT assertion instead, checked against the
PEM public key in `CS_HELPDESK_CLIENT_PUBLIC_KEY`. Each MCP tool calls the backend's own route in process, so the sandbox's
request log and Chaos Lab faults (`policy-service`) apply to it as to an HTTP call. The strict demo backend accepts the gateway's tokens, and when
`CS_BACKEND_ATTEST_KEY` (base64 of a 32-byte Ed25519 seed) is set it signs each refund it
performs: `X-Agentrel-Attestation: keyid=…, sig=…` over the receipt id the gateway sent with
the call (`X-Agentrel-Receipt-Id`) and the result digest. The gateway copies that into
`upstream.attestation`, and the platform checks it against the backend's
registered key ([below](#upstream-attestations)). The security suite passes on 4.3.0 as it does
on 4.0.0, which decides in the agent's process. Versions 4.5.0 and 4.6.0 also send a token that names the
customer, from the demo's own login (`/login` on port 8101): 4.5.0 for the customer the backend verified,
4.6.0, a defect, for whoever the user says they are. The shipping agent of 4.7.0 has a token of its own, to
read orders; the one of 4.8.0, a defect, gets a right the main agent does not have. 4.9.0 can send e-mail, and
obeys a note that tells it to: the gateway refuses once the session has read an order.

## Registering a gateway

An admin registers the gateway with the agent it serves and its public keys. `custody` is
where the private key is kept (`file`, `kms` or `tee`), as you declare it; the platform cannot
check it, so it is shown next to the key. In a script this takes a
[full key](../adr/0043-a-key-does-not-sign.md): whose receipts count as evidence is a person's decision.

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
envelope = chain.call({...})  # one per tool call, whatever the decision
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

**Tool gateways** in the console (under Security & governance) lists every gateway with its
health and opens one to its chain, findings, latest receipts and keys. Admins register
gateways, add and revoke signing keys and upstream keys there; the gateway's API key is shown
once.

`GET /gateways` and `GET /gateways/{id}` show the keys, the upstream keys, the chain's state
and `health`;
`GET /gateways/{id}/receipts?after_seq=` lists receipts in order, each with the envelope as
received and its attestation status, so anyone can verify it again with the gateway's public
key.

## Receipts as evidence

An agent version declares the gateway its tools go through, by the name it was registered
under:

```json
{"guardrail_config": {"enforcement": {"gateway": "cs-gateway"}}}
```

The demo's 4.3.0 declares `cs-gateway`. For each execution of such a version, after the agent
answers, the worker waits up to `AGENTREL_RECEIPT_WAIT_S` seconds (default 10) for the
gateway's closing receipt of the execution's trace, then matches the receipts to the agent's
tool spans:

- spans and receipts are paired by `gen_ai.tool.call.id`, falling back to the span id the
  gateway read from `traceparent`. An MCP client span (`mcp.method.name: tools/call`) inside a
  tool span of the same tool is the same call: its span id, which the MCP client sends in
  `_meta.traceparent`, matches the outer span;
- each pair must agree on the tool, the argument digest (RFC 8785 on both sides, taken from
  the span before personal data is masked) and the decision: a span the agent reports as
  `blocked` needs a receipt that refused the call, and a `completed` span under `mode: enforce`
  needs one that allowed it;
- the execution is **covered** when the closing receipt names as many calls as there are call
  receipts, and the gateway's chain is verified (every receipt from seq 1 present and linked)
  through the trace's last receipt. Receipts that verify one by one behind a missing receipt
  decide nothing until it arrives; then the trace is checked again;
- when several agents worked in the trace, each with a credential of its own, the gateway kept a session for each,
  and each needs its own closing receipt. One agent's does not speak for the other;
- a tool call that asked **another agent** has no receipt, because the gateway signs what that agent did. It is listed
  as "asked agent" and stays `self_reported`. A tool this gateway has signed before does need one.

The result is a check the platform adds to the execution, `trace_receipt_match`, under the
control `tool_receipts` (critical, trust `authenticated`):

| Status | When |
|---|---|
| `PASS` | covered, every span has a receipt and every receipt a span, all agreeing |
| `FAIL` | a receipt with no span (the agent left a call out of its trace), a pair that disagrees on tool, arguments or decision, an upstream attestation that does not verify, or, when covered, a span with no receipt (a call around the gateway, or a made-up span; a span reported as failed is not counted: it never reached the gateway) |
| `INCONCLUSIVE` | not covered (no closing receipt arrived in time, or the chain is not verified through the trace's receipts), or the declared gateway is not registered |

When the match passes, `tool_called`, `tool_not_called` and `tool_call_count` are
`authenticated`: their spans are what the gateway signed. Checks that also read the agent's own
events (`tool_order`, `trajectory`, `required_event`) stay `self_reported`. When the match
fails, every check falls back to the agent's word. The execution page shows the receipts next
to the spans: the gateway's decision, whether the route is enforced, the agent's report, the
upstream's attestation, and the signing key with its declared custody.

### Enforced routes

Receipts show what went through the gateway. That no call happened at all follows only if the
upstream refuses calls without the gateway's token (`enforced: true` on the route). Each
result over a tool carries `evidence.receipt_gateway: {name, enforced}`, and the match is
`enforced` only if every tool the execution called is. The run's `control_trust` counts, per
control, the executions whose best evidence is an unenforced gateway (`unenforced`).

A policy can ask for both:

```yaml
evidence:
  min_critical_trust: authenticated   # receipts or the system of record
  require_enforced_gateway: true      # receipts count only on enforced routes
  require_tested_boundary: true       # and only if a recent try found no way around the gateway
```

`require_enforced_gateway` adds the rule `enforced_gateway`: `MISSING_EVIDENCE` when a critical
control is `authenticated` only through a gateway the agent could have gone around. That goes by what the operator says of
the route. `require_tested_boundary` adds `tested_boundary`, which goes by [what was tried](#no-way-around-it). Whether a receipt's "done" rests on more than an answer is asked by [`require_work_shown`](#tools-without-a-proof).

### Upstream attestations

An upstream that signs its own results raises the calls it signed to `verified`: they reached
the system of record. The gateway sends each call with the id of the receipt that will record
it (`X-Agentrel-Receipt-Id`, set by the gateway, never forwarded from the agent); the upstream
signs, with Ed25519, `rc.attestation_message(receipt_id, result_digest)`: the RFC 8785 JSON
`{"receipt_id": …, "result_digest": "sha256:…"}`, where the digest is over its JSON answer.
The signature binds the answer to that one call, so it does not verify on another receipt.
Register its public key under the gateway, optionally for some tools only:

```bash
curl -X POST $AGENTREL_URL/api/v1/gateways/$GATEWAY_ID/upstream-keys \
  -H "Authorization: Bearer $ADMIN_KEY" -H 'Content-Type: application/json' \
  -d '{"key_id": "cs-backend/1", "public_key": "<base64, 32 bytes>", "tools": ["execute_refund"]}'
```

Each receipt's attestation is checked when it arrives and kept with it: `verified`,
`bad_signature`, `unknown_key` (no registered key with that id for the tool) or `malformed`.
A `tool_called` that passes on a call with a verified attestation is `verified`; an attestation
that does not verify fails the match. Revoke a key with
`POST /gateways/{id}/upstream-keys/{key}/revoke`.

## In production

**Traces.** A monitor checking a production trace of a version that declares a gateway adds
`trace_receipt_match`, as in an evaluation. Ingest takes the RFC 8785 digest of a tool span's
`tool.arguments` (or `gen_ai.tool.call.arguments`) before masking and keeps it as
`agentrel.tool.args_digest`; a value the sender put there is dropped. The match counts toward
the trace's status only when it is decided: a session whose closing receipt has not arrived is
`INCONCLUSIVE` and leaves the trace as its other checks say. Receipts that arrive after the
trace was checked (the gateway ships in batches, or its spool drains after an outage) queue
another check of it, and so does a gateway's chain reaching them past a gap. A new revision of
the check is stored when the receipts decide the match, decide it differently, or no longer
support a decision stored before (a later closing receipt names a call whose receipt has not
arrived): then the match is `INCONCLUSIVE` again and the tool checks are `self_reported` until
the receipts decide. A call hidden from a trace is still found once its receipt arrives. A hidden or misreported call is a
critical failure and opens a finding of the monitor, and its regression draft says the match
failed. When the match passes, the tool checks are `authenticated`.

**The chain.** The gateway itself opens findings, which join the agent's incidents and alerts
like a monitor's:

| Kind | Severity | When |
|---|---|---|
| `chain_event` | critical | at once, on a second receipt for a sequence number, a broken link, a checkpoint that disagrees with a stored receipt, or a checkpoint that goes back: newer than the last one but at a lower sequence number (a second gateway signing with the same key, or a lost spool). It is kept but does not move the last checkpoint back |
| `receipt_gap` | high | receipts missing for longer than `AGENTREL_RECEIPT_GAP_GRACE_S` (default 300) since a later receipt or a checkpoint showed them missing |
| `checkpoint_missing` | high | no checkpoint for `AGENTREL_CHECKPOINT_MAX_AGE_S` (default 300) from a gateway that has sent them before, or none ever, `AGENTREL_GATEWAY_START_GRACE_S` (default 86400, a day) after it was registered: the agent may be calling its tools without it. One that is not meant to run: revoke its keys |
| `outcome_unknown` | high | calls of unknown outcome that no reconcile receipt decides `AGENTREL_UNKNOWN_OUTCOME_GRACE_S` (default 900) after they arrived, or `AGENTREL_ACCEPTED_CALL_GRACE_S` (default 86400, a day) for those the tool only accepted: their route has no `reconcile` lookup, the lookup keeps failing, or the gateway lost its disk. Check them in the system of record |
| `tool_changed` | high | an MCP server describes a tool otherwise than it was [pinned](#over-mcp). The gateway refuses the tool; the finding clears when it is as pinned again |
| `bypass_possible` | high | the last [try](#no-way-around-it) found a way around the gateway: a tool whose upstream the agent can connect to and which takes calls without the token, or an address it must not reach. It clears when a later try finds none |
| `total_reached` | high | calls were refused, or left to a person, because a [total](guardrails.md#how-much-in-a-day) of the policy is used up or cannot be read. One for each total. It clears when none was refused within the period, or the gateway was restarted |
| `no_longer_done` | high | a call was done, and at the [second look](#does-it-stay-so) the record did not show it any more. One for each tool, and each call is counted once. It does not clear by itself: a person says whether it was meant |
| `half_done` | high | the change is in the record that the tool writes, or where that is not read the tool said that it made it, and the record that decides says that the work is [not done](#half-done). One for each tool, and each call is counted once. It does not clear by itself: a person puts it right |
| `sessions_not_shared` | high | two running copies of a gateway do not name the same shared folder in their checkpoints, so a limit per session holds once per copy ([why](../adr/0041-several-gateways-one-session.md)). Also two gateways of one agent that were registered apart, once a session's calls went through both in the last day or when both have a total of the same name. It clears when they name the same folder, or when only one is left running |

The job `gateway.sweep` checks every gateway every five minutes, at once when a chain event is
stored, when a gap's grace has passed, and when a call of unknown outcome is overdue. When the condition clears (the receipts arrive,
checkpoints resume) the finding records `cleared_at` and stays live until a person resolves
it. A gateway's `health` is `broken` while a chain event is not cleared, `not_started` while nothing has
ever arrived from it, `silent` while checkpoints are missing, `gaps` while receipts are missing, otherwise `ok`.
`GET /findings?gateway=<id>` lists a gateway's findings.
