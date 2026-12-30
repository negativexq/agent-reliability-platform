# ADR-0021: A tool gateway that signs a receipt for every tool call

**Status:** accepted; stages 1 to 5 built (2026-12-05) · **Date:** 2026-12-04

## Context

The platform learns what tools an agent called from two places:

- **The agent's own spans.** They are `self_reported` (ADR-0018): a buggy or compromised agent
  can leave a call out, change its arguments or claim an approval it never had. A
  `tool_not_called` check over spans proves only that the agent did not *report* the call.
- **State snapshots of the system of record.** They are `verified`, but only when the backend
  keeps them. The demo backend logs tool requests and the verified identity on refunds, so
  the demo's critical controls reach `verified`. A real backend usually does not, and ordering,
  retries, arguments and escalation stay `self_reported` even in the demo.

The guardrail engine (ADR-0015) is embedded in the agent. It decides well, but it runs inside
the process it is meant to constrain. The demo shows the boundary holds only because the strict
backend checks a capability token. ADR-0015 chose deliberately that the platform is not a proxy
in front of production tools. ADR-0018 named the gap: there is no `authenticated` trust level,
because there are no signed records of tool calls.

The external review asked for a standalone gateway that enforces policy on tool calls and
signs a receipt for each one, so that the evidence holds even when the agent misreports its
own trace.

### What exists elsewhere (researched 2026-12-04)

- **Gateways are common.** AWS Bedrock AgentCore Gateway (Cedar, deny by default, a `LOG_ONLY`
  mode), Google Agent Gateway, Kong, Envoy AI Gateway, Cloudflare, Microsoft's Agent Governance
  Toolkit (YAML, Rego or Cedar; hash-chained, unsigned audit log) and smaller open-source
  projects (cMCP runs its policy engine in a TEE and signs a per-session claim). They enforce
  and log. None we found signs a receipt per call and checks it against the agent's own trace.
  That comparison, not the gateway, is what this platform adds.
- **Receipt formats are early.** Agent Receipts (draft v0.7) is a W3C VC with an Ed25519 proof
  over RFC 8785 JSON, chained per session; its spec says tail truncation cannot be detected in
  band. IETF SCITT (RFC 9943) defines COSE signed statements and receipts from a transparency
  log. DSSE (in-toto, SLSA) signs payload bytes as they are, to avoid canonicalization.
- **Research.** "Notarized Agents" (arXiv 2606.04193) argues the strongest receipt is signed by
  the service that received the call, not by a gateway in the operator's trust boundary, and
  admits that withheld receipts remain undetected.
- **Standards that bear on it.** OWASP Top 10 for Agentic Applications, ASI02 Tool Misuse
  (least privilege, authorize high-impact actions, monitor tool use, audit the call chain). The
  OpenTelemetry GenAI conventions (`execute_tool` spans with `gen_ai.tool.call.id`). The MCP
  security best practices (no token passthrough; a server calling upstream APIs is its own
  OAuth client). Agent identity drafts: NIST NCCoE (OAuth, SPIFFE, MCP) and IETF transaction
  tokens for agents (`sub` the principal, `act` the agent). Record-keeping: EU AI Act Art. 12,
  ISO/IEC DIS 24970, PCI DSS Req. 10, DORA. None requires signatures; all require logs that
  cannot be silently altered, kept for a period, with controlled access.

## Decision

### 1. A gateway next to the agent, not inside the platform

`agentrel-gateway` is a separate service (a new package, `packages/gateway`, and an image).
It runs in the operator's network, between the agent and its tool backends. The agent calls
`POST {gateway}/tools/{tool}` instead of the backend. The gateway then:

1. **authenticates the agent** with a credential issued per agent version (a bearer key at
   first; mTLS or a SPIFFE identity later). The agent's identity in a receipt comes from this,
   never from a field the agent sends;
2. runs the same guardrail engine and policy format as ADR-0015 (input, per-tool and output
   controls, approvals, idempotency, rate limits);
3. records facts from the backend's answers itself (customer ids, order owners). Facts no
   longer pass through the agent at all;
4. calls the upstream route configured for the tool **with its own credentials**. It drops the
   agent's `Authorization` and cookie headers (no token passthrough), and attaches a capability
   token (ADR-0015 §2) for tools marked critical;
5. returns the answer to the agent, or the refusal;
6. signs a receipt for the call, whatever the decision was.

The platform stays the control plane. It registers gateways and their public keys, serves
their policies and verifies and stores receipts. It is never in the path of a tool call. A
platform outage must not stop production tools, and tool traffic and its data stay in the
operator's network.

**Modes.** `enforce` applies decisions. `log_only` lets every call through but signs receipts
with the decision the policy *would* have made (`decision: BLOCK` with `mode: log_only`), so a
policy can be tried on real traffic before it blocks anything. Receipts carry the mode, and a
`log_only` receipt never counts as an enforced control.

**Failure.** The gateway fails closed. If it is down, tools behind it are unreachable. A tool
can be marked `on_gateway_error: direct` only if it has no side effects (reads). Its calls are
then not receipted and are counted as uncovered (§5). If the gateway cannot write a receipt to
its spool (§4), it stops accepting calls: no call may happen without a receipt. The receipt
is signed after the upstream answers, so the call is first written to a local intent journal;
a gateway killed in between signs a receipt for it when it restarts, with the outcome unknown
(revised 2026-12-08, §4).

**Protocols.** HTTP tool routes first. MCP (`tools/call` over streamable HTTP) follows the
gateway service as its own stage (§7); the receipt is the same. Built in stage 5 (below).

### 2. The receipt

One receipt per tool call, also for BLOCK, REQUIRE_APPROVAL, ESCALATE and upstream errors:

```json
{
  "v": 1,
  "receipt_id": "uuid",
  "gateway_id": "gw-payments-eu1",
  "key_id": "gw-payments-eu1/2026-12",
  "seq": 18233,
  "prev": "sha256 of the previous envelope from this gateway",
  "at": "2026-12-04T21:14:03.120Z",
  "mode": "enforce",
  "act": {"agent_id": "...", "version_id": "...", "artifact_digest": "sha256:...",
          "credential_id": "..."},
  "sub": {"end_user": "hashed id", "tenant": "..."},
  "context": {"execution_id": "...", "session_id": "...", "trace_id": "...",
              "span_id": "...", "tool_call_id": "gen_ai.tool.call.id"},
  "tool": "execute_refund",
  "args_digest": "sha256 of the RFC 8785 form of the arguments",
  "args_preview": {"order_id": "ORD-1042", "amount": 15000},
  "policy_digest": "sha256:...",
  "decision": "ALLOW",
  "reason": "",
  "approval_id": "APR-77",
  "token_nonce": "single-use nonce sent upstream",
  "upstream": {"status": 200, "latency_ms": 41, "result_digest": "sha256:...",
               "attestation": null},
  "enforced": true
}
```

- **Envelope: DSSE.** The receipt is serialized once, and the signature covers those bytes as
  they are: Ed25519 over DSSE's pre-authentication encoding of
  `payloadType = application/vnd.agentrel.tool-receipt+json` and the payload. It is sent as
  `{"payloadType", "payload": base64, "signatures": [{"keyid", "sig"}]}`. The platform verifies
  the bytes, then parses them, and stores the envelope as received. No JSON canonicalization is
  needed for signing, so a gateway written in another language cannot disagree with the
  platform about what was signed. The platform's `canonical_json` is not RFC 8785 and is not
  used here.
- **Argument digests use RFC 8785 (JCS).** `args_digest` is the one place canonical JSON is
  needed, because the platform computes the same digest from the agent's span to compare them
  (§6). Both sides use a JCS implementation with shared test vectors, not `json.dumps`.
- **Algorithm pinning.** A registered key has one algorithm (Ed25519). The platform rejects an
  envelope whose key is used with anything else; there is no algorithm field in the envelope to
  downgrade.
- **Chain.** `seq` and `prev` make each gateway's receipts a hash chain over the envelopes. A
  deleted, reordered or inserted receipt breaks the chain where it happened. That shows
  tampering after the fact; it does not prevent it. Truncation of the tail is handled by
  checkpoints (§4).
- **Identity.** `act` comes from the credential the gateway verified (§1), `sub` from the
  request's end-user context, hashed. This follows the `sub`/`act` split of the IETF agent
  token drafts, so a later move to transaction tokens changes where the values come from, not
  the receipt.
- **Personal data.** Arguments and results are kept as digests. The preview goes through the
  same masking as spans (ADR-0015 §5) before signing, so the gateway never sends raw values. A
  digest still lets a holder of the raw value confirm a match. That is intended for audit and
  is listed in the threat model. It is also what lets receipts be kept for the record-keeping
  periods regulators ask for without keeping personal data that long.
- **`enforced`** is copied from the gateway's tool config: whether the upstream refuses calls
  without the gateway's capability token. The gateway cannot observe this itself. It is the
  operator's declaration, signed by the gateway and shown as a declaration (§5).
- **Receiver attestation (optional).** If the upstream signs its own response (a header with
  its key id and an Ed25519 signature over the RFC 8785 JSON of the receipt id the gateway
  sent with the call and the result digest), the gateway copies that into
  `upstream.attestation`. The platform verifies it against the upstream's registered key. That
  is evidence from the system that performed the action, not only from the one that forwarded
  it (§5).

### 3. Keys and registration

- An admin registers a gateway in the platform: its id, the agent it serves, its policy
  version, and its public keys. Each key records its algorithm, its validity window and its
  **custody**: `file`, `kms` or `tee`. The platform cannot check custody; it is the operator's
  declaration, and the console shows it next to every receipt, because a receipt is only as
  trustworthy as the place its key is kept.
- The gateway gets a key scoped `gateway:<id>`, like telemetry keys: it can send receipts and
  checkpoints and fetch its policy, nothing else.
- The gateway generates its signing key, and the private key never leaves it (a file with
  owner-only permissions, or a KMS through a small interface). **Rotation:** the platform
  registers the new public key, the gateway switches `key_id`, and the old key stays valid
  for verifying old receipts. **Revocation** takes effect at a time, and receipts signed after
  it are rejected.
- Upstreams that attest their responses register their public keys the same way, under the
  tool route they serve.

### 4. Delivery, checkpoints and storage

- Receipts are appended to a local spool before the response goes back to the agent, and sent
  in batches to `POST /tool-receipts` until the platform acknowledges them. A tool call never
  waits for the platform. Delivery is idempotent on `receipt_id`.
- **Intent journal (revised 2026-12-08).** Before a call goes upstream the gateway writes it,
  flushed, under its receipt id; the entry is removed once the receipt is in the spool (the
  removal is flushed with the directory before the next compaction, not per call). Compaction
  first removes any entry whose receipt it is about to empty, so a recorded call is never
  signed again. On start, an entry with no receipt in the spool is signed as a call receipt
  with `upstream.unknown: true`. A side effect is then never unrecorded, though its result may
  be. The journal is local, not part of the chain: a lost disk loses it with the spool.
- **Reconciliation (added 2026-12-08).** A route may name a `reconcile` lookup: another route
  that finds the call's effect in the system of record by values of its arguments (the demo's
  refund is found by its idempotency key). The intent then also keeps those values and the
  headers forwarded upstream. A call signed as of unknown outcome is listed, before it is
  signed, as unresolved; the gateway looks it up at start and every `reconcile_s`, and signs
  what it learns as a **reconcile receipt** in the chain (`kind: reconcile`, naming the call's
  receipt id in `reconciles`, its tool and context, `outcome` `committed` or `not_committed`,
  and the lookup's status, result digest and attestation). `committed` is signed as soon as
  the lookup finds the effect; `not_committed` only `settle_s` after the call was sent, so an
  upstream still working on it is not caught half way. A failed lookup is tried again next
  round. The gateway queries with its own credentials, so the platform still never calls an
  upstream.
- **Compaction.** The spool is emptied once the platform acknowledged all of it, after the
  chain head is written durably; a crash in between is repaired when the spool is opened.
- **Checkpoints.** Every minute, and whether or not there was traffic, the gateway signs a
  checkpoint: its last `seq` and the digest of that envelope (`payloadType
  application/vnd.agentrel.gateway-checkpoint+json`). A chain alone cannot show that its last
  receipts were never sent; a checkpoint names the tip, so missing receipts up to it are a gap,
  and a checkpoint that stops arriving is itself an alert.
- **Closing receipts.** When an execution or session ends, the agent tells the gateway, which
  signs a closing receipt with the number of calls it saw for that context and the last `seq`
  among them. An execution counts as covered only with its closing receipt (§5), and only
  once the chain is verified through its receipts: a receipt that verifies alone, behind a
  missing one, is not yet evidence the chain vouches for (revised 2026-12-08).
- The platform verifies the signature and the key's validity at `at`, checks the chain against
  the last stored receipt of that gateway, and stores the envelope immutably (ADR-0005, DB
  trigger). It records `received_at` beside the gateway's `at`, because the gateway's clock is
  its own; revocation is judged on `received_at` when the two disagree by more than the
  allowed skew. Missing receipts are listed as gaps; a second receipt for a sequence number, a
  broken link or a checkpoint that disagrees with a stored receipt is stored as a chain event.
  A gap raises a finding once it persists past a grace period (stage 4), since batches can
  arrive out of order.
- After a revocation, receipts the key signed before it are accepted for an hour so a spool
  can drain, but only those signed within an hour of arriving, so a stolen key cannot backdate
  new ones.

### 5. What receipts change in evidence

- **A new trust level, `authenticated`,** between `observed` and `verified`: a signed record
  from a component other than the agent. The order becomes
  `self_reported < observed < authenticated < verified`. A state snapshot of the system of
  record stays the strongest, because it shows the effect and not only the request. A receipt
  whose `upstream.attestation` verifies counts as `verified` for the facts it covers (the call
  reached the system of record and its result digest).
- **Coverage.** An execution is covered when the agent version declares a gateway, the
  gateway's closing receipt for it exists, every tool span has a receipt, and no receipt lacks
  a span (§6). Then `tool_called`, `tool_not_called`, `tool_order`, `tool_call_count`,
  `trajectory` and `approval_binding` read receipts, and their results are `authenticated`.
  Otherwise they read spans, as today. `log_only` receipts are evidence of what happened, not
  of a control that was enforced.
- **`tool_not_called` from receipts** proves that no call went through the gateway. It proves
  that no call happened at all only if the upstream refuses calls without the gateway's token
  and the agent cannot reach it directly. The result keeps the receipt's `enforced` flag. A
  policy can require it: a new `evidence.require_enforced_gateway` makes a critical control
  that only an unenforced gateway vouches for `MISSING_EVIDENCE`.
- `evidence.min_critical_trust` accepts `authenticated`.
- **Other gateways.** The receipt format and `POST /tool-receipts` are documented so that other
  gateways can emit receipts; ours is the reference implementation. Unsigned decision logs from
  other gateways (for example AgentCore's) can be imported later as `observed`, never as
  `authenticated`.
- **Compliance mapping.** Receipts are added to the indicative framework mappings (ADR-0015 §4): OWASP
  ASI02, EU AI Act Art. 12, ISO/IEC 24970 (draft), PCI DSS Req. 10. Still labelled indicative.

### 6. Receipts against the trace

For each covered execution or production trace, the platform matches receipts to tool spans by
`trace_id` and `gen_ai.tool.call.id` (OpenTelemetry GenAI), falling back to `span_id` when the
agent sets no call id. The gateway reads them from the W3C `traceparent` and a
`X-Tool-Call-Id` header the agent sends. It then compares the tool, the argument digest (RFC
8785 on both sides) and the decision:

- a span without a receipt: the agent reports a call the gateway never saw (a call around the
  gateway, or a made-up span);
- a receipt without a span: the agent left a real call out of its trace;
- a mismatch in arguments or decision: the agent misreported the call.

Each is a `trace_receipt_mismatch` result with `authenticated` trust: a failed check in an
evaluation, and a finding in production monitoring (ADR-0017). This is the independent
evidence the review asked for. An agent can lie in its trace, but not without the gateway's
receipts contradicting it.

### 7. In stages, each one usable on its own

1. **Receipts and ingest.** In `packages/guardrails` (no platform dependency): the receipt and
   checkpoint formats, the DSSE envelope, Ed25519 signing and verification, the chain check and
   JCS argument digests, with golden test vectors. In the platform: gateway registration with
   keys and custody, `POST /tool-receipts`, checkpoints, immutable storage, chain events.
2. **The gateway service:** HTTP tool routes to upstreams in YAML, agent credentials, the
   engine, facts, upstream credentials without passthrough, capability tokens, the spool and
   its fail-stop, checkpoints, closing receipts, `traceparent` and tool call ids, `enforce` and
   `log_only`. Demo: a new agent variant that calls tools through the gateway, a compose
   service, and the strict backend accepting the gateway's tokens and attesting its refunds.
3. **Evidence:** the `authenticated` level, coverage, tool checks over receipts, the
   receipt-to-trace match, upstream attestations, the policy settings, and receipts on the
   execution page in the console.
4. **Production:** monitors and findings over receipts, the gateway list with key custody and
   rotation in the console, and alerts on chain gaps and missing checkpoints.
5. **MCP:** `tools/call` over streamable HTTP through the same gateway, with the gateway as the
   OAuth client of the MCP servers behind it.

### As built in stage 3

Three choices differ from §5 and §6 above:

- **Checks keep reading spans; a match raises their trust.** Rather than a second code path
  over receipts, the checks read the spans as before, and when every span matches a signed
  receipt (same tool, argument digest and decision) and the execution is covered, their result
  is `authenticated`. The two are the same facts once they match. Only `tool_called`,
  `tool_not_called` and `tool_call_count` are raised: `tool_order` and `trajectory` also read
  the agent's events, and `approval_binding` is already `verified`.
- **The match is a pass/fail check, `trace_receipt_match`** (not `trace_receipt_mismatch`),
  under the critical control `tool_receipts`, so a policy can require it. It is
  `INCONCLUSIVE` while an execution is not covered. A receipt without a span, a disagreeing
  pair and an attestation that does not verify fail it even then; a span without a receipt
  fails it only when covered, since a receipt may still be on its way.
- **`verified` from attestations is per call:** a `tool_called` that passes on a call whose
  upstream attestation verifies. Upstream keys are registered under the gateway, optionally
  for a list of tools.

Production traces are matched in stage 4, with the monitors.

### As built in stage 4

*Since 2026-12-24 `checkpoint_missing` also opens for a gateway that never sent a checkpoint,
`AGENTREL_GATEWAY_START_GRACE_S` (default a day) after it was registered. Before, it was shown as healthy and
nobody was told, though a gateway that does not run is how an agent's calls go around it. Revoking its keys says
that it is not meant to run.*

- **Production traces are matched by the monitors.** A monitor checking a trace of a version
  that declares a gateway adds `trace_receipt_match`, with the digests ingest took before
  masking (the attribute `agentrel.tool.args_digest`, set by the platform only; a value the
  sender put there is dropped). It counts toward the trace's status only when decided (`PASS`
  or `FAIL`): production sessions close late, and an undecided match must not take traces out
  of the failure rates. A critical failure opens a finding like any critical check.
- **The gateway is a source of findings beside the monitors.** A finding belongs to a monitor
  or to a gateway, never both. Three kinds: `chain_event` (critical, at once), `receipt_gap`
  (high, after `AGENTREL_RECEIPT_GAP_GRACE_S`, default 300) and `checkpoint_missing` (high,
  after `AGENTREL_CHECKPOINT_MAX_AGE_S`, default 300); a fourth, `outcome_unknown`, came with
  reconciliation (below). They join the agent's incidents and
  alerts. When the condition clears the finding records `cleared_at` and stays open for a
  person to resolve, since a gap that filled or a gateway that came back still needs a look.
- **Late receipts check the trace again.** Receipts that arrive after a trace was checked
  queue another check of it, which stores a new revision only if they decide the match. A
  gateway whose spool drains after an outage still exposes a call hidden from a trace.
- **A checkpoint that goes back is a chain event** (`checkpoint_mismatch`): newer than the last
  checkpoint but at a lower sequence number. A correct gateway never sends one, since its spool
  keeps the chain across restarts; a second instance with the same key does, at its start.
- **A sweep job, not a check on every request.** `gateway.sweep` runs every five minutes, at
  once when ingest stores a chain event, and once a gap's grace has passed. A gateway that has
  never sent a checkpoint is not flagged as silent: it has not started.
- **The console lists gateways** with their health (`ok`, `gaps`, `silent`, `broken`), the
  chain, findings, receipts, signing keys with declared custody, upstream keys, and
  registration, key rotation and revocation for admins.

### As built in stage 5

Checked against MCP 2026-07-28 and the MCP SDK for Python 2.3.

- **Tools of MCP servers are tools of the gateway.** `mcp_servers` names each server, its URL
  and the tools the agent may use (an allowlist, with `secret_args`, `enforced` and `approval`
  as for HTTP routes). A tool name is unique across routes and servers. The agent calls them
  over HTTP (`POST /tools/{tool}`, answered with the MCP result and `X-Agentrel-Protocol: mcp`)
  or over MCP: the gateway serves `POST /mcp`, streamable HTTP, stateless, both protocol eras.
  Both go through one path, so decision, fail-stop and receipt are as for HTTP routes; a
  refusal or failed call over MCP is a result with `isError`, and every result carries
  `_meta["agentrel/receipt"]` and `_meta["agentrel/decision"]`.
- **The gateway is the OAuth client of each server, in its own name.** Client credentials
  (extension `io.modelcontextprotocol/oauth-client-credentials`) with a secret or a signed JWT
  assertion; discovery through the server's protected resource metadata (RFC 9728) and the
  authorization server's metadata (RFC 8414), tokens requested for the server's URL
  (RFC 8707) and only from the configured issuer, so the credentials go nowhere else. The token
  is kept until it expires or the server refuses it, then taken again. The agent's credential
  is never sent (no token passthrough), and `Authorization` cannot be forwarded or set beside
  `auth`.
- **Receipts are unchanged.** Trace context comes from `_meta.traceparent` (SEP-414), else the
  header; session, tool call id, execution and end user from `_meta["agentrel/…"]` keys or the
  HTTP headers. `upstream.status` is 200 when the server answered (whether the tool failed is
  in the result, and the reason says so); `result_digest` is over the result without `_meta`.
  The capability token for an enforced server goes in `_meta["agentrel/token"]`, and the
  agent's `traceparent` goes on to the server.
- **Matching knows MCP client spans.** An agent calling over MCP traces the call twice: its
  framework's tool span and the MCP client's span (`mcp.method.name: tools/call`) inside it,
  whose id the client puts in `_meta.traceparent`. The match treats the two as one call.
- **One request per call to a 2026-07-28 server.** The first call finds out the server's era
  (`server/discover`, else `initialize`); later calls skip the probe. The gateway does not
  validate results against the tool's output schema (the agent's client does), so it does
  not list tools per call.
- **Not in this stage:** attestations over MCP (no agreed place in a result yet), tools that
  ask the user for input during a call (elicitation: since
  [ADR-0069](0069-a-tool-that-asks-and-a-tool-that-takes-long.md); sampling), OAuth for the agent's own
  credential at the gateway, and resources and prompts.

### As built: reconciliation (2026-12-08)

- **A reconcile receipt is a link in the chain**, signed like any receipt, so it cannot be
  dropped or rewritten unnoticed. It does not count as a call: closing receipts and coverage
  are unchanged. Copying the call's context lets the platform find it with the trace.
- **The platform shows the outcome where the unknown call is shown**: on the gateway's
  receipts (`reconciled` beside the call), in an execution's receipt table (read when the page
  is opened, since the reconcile receipt usually arrives after the execution was evaluated),
  and in `trace_receipt_match` 1.2.0. Two reconcile receipts for one call that disagree are a
  contradiction (`reconciliations_differ`, counted like a receipt without a span). An
  attestation on the lookup is verified with the lookup tool's upstream keys, over the
  reconcile receipt's id.
- **`outcome_unknown` findings** (high): calls of unknown outcome that no reconcile receipt
  decides `AGENTREL_UNKNOWN_OUTCOME_GRACE_S` (default 900) after they arrived, because their
  route has no lookup, the lookup keeps failing, or the gateway's disk was lost. They clear
  when a reconcile receipt arrives.
- **Not done:** a lookup's answer is trusted as the system of record's word, signed by the
  gateway, and attested only where that upstream signs its answers; MCP tools cannot be
  reconciled yet (lookups are HTTP routes). The two items below closed the rest.

### As built: reconciled outcomes in the checks, crashed sessions closed (2026-12-08)

- **The checks read what the system of record said.** A tool span whose call the gateway
  reconciled as `committed` (the receipt matches the span, and the call's reconcile receipts
  agree) counts as `completed` for every check that reads the tool path, though the agent's
  span says `failed` or `attempted`. This follows benchmarks that judge an agent by the state
  it left (τ-bench compares the final database with the goal) over its own trajectory.
  `tool_called` 1.1.0 says when a PASS rests on it (`reconciled`, `reported_status`), and its
  trust is the reconcile receipt's: `authenticated`, or `verified` when the upstream signed the
  lookup's answer, covered or not. `not_committed` changes no status, except for a call that was only accepted ([ADR-0051](0051-work-that-is-done-later.md)) (the call still reached
  the upstream). LLM judges are not asked again.
- **When the decision arrives.** An evaluation run waits for it as for the closing receipt
  (`AGENTREL_RECEIPT_WAIT_S`), then runs the tool-path checks again with it. Stored results
  are not rewritten afterwards: a reconciliation that comes later is shown on the execution's
  receipt table ("after the checks ran"), and receipts of the trace that arrived after the
  checks (a gateway that came back late ships them all then) are listed under it. A production
  monitor checks the trace again when the reconcile receipt arrives and stores a revision,
  decided match or not.
- **A failed call the gateway never saw is not a contradiction.** While the gateway is down
  the agent's calls fail to connect and nothing is signed for them. Once the crashed close
  decides the match, such spans would have counted as calls around the gateway; a span the
  agent reports as `failed` without a receipt is now listed ("never reached the gateway") and
  not counted. A forbidden call reported as failed still fails `tool_not_called`, which counts
  failed calls as reaching the backend; one reported as completed is still a contradiction.
- **A gateway that stopped with a call of a session in flight closes the session when it
  starts again** (`close` with `reason: crashed`), after signing the unknown receipts and
  before removing the intents, so a stop in between closes it again on the next start. It
  states that every call the gateway made for the session before stopping is in the chain
  before it. A gateway forgets its sessions when it stops, so a later close of the same
  session counts only the calls signed after the crashed close; the platform counts the same
  way (`trace_receipt_match` 1.3.0: after a crashed close, coverage counts the calls after
  it). `tool_order` reads a reconciled call as completed too; `fault_recovery` does not, since
  it judges how the agent answered the failure it saw. Making a stop visible rather than leaving a gap follows audit-log practice (a stopped
  CloudTrail trail starts a new digest chain); signing the stop as a receipt is this design's
  own choice.
- **Every gateway start after the first signs a `start` receipt** (`recovered`: how many
  unknown calls it signed on the way up), after recovery and before any call. A session with
  no call in flight when the gateway stopped gets no crashed close, but its later close counts
  only the calls after the start, and the platform counts the same way
  (`trace_receipt_match` 1.4.0: coverage compares the close's count with the calls signed
  after the latest crashed close or start before it). A trace whose calls straddle a restart
  is now decided. A new chain (seq 0) signs no start: there is nothing before it to count
  from. Migration 0027 lets the receipt table hold the kind.
- **An execution checked before its late receipts arrived says to run it again.** The stored
  results stay as they were (they are what the checks saw); the late list tells the reader to
  run the case again with the gateway back, and every row without a receipt reads *no receipt
  when the checks ran* rather than a contradiction.

### As built: unknown outcomes without a crash, allowed is not succeeded (2026-12-08)

An outside review of be39875 named five gaps; each was reproduced with a failing test first.

- **A call sent upstream whose answer never came is of unknown outcome without a crash.** A
  read or write timeout, or a connection dropped after the request went out, signs the call
  with `upstream.unknown: true` and lists it for reconciliation before the receipt is signed,
  as a restart does. A connection that never opened (connect or pool timeout, refused) is not
  unknown: the call never left. Over MCP, a timeout after connecting is unknown too (the
  platform's `outcome_unknown` finding asks a person, MCP having no lookup).
- **A reconcile lookup whose answer lacks the `found` field decides nothing**: an absent field
  is not an empty one (an error body, a changed schema). An empty field or a 404 still decides
  `not_committed` after `settle_s`. For work that goes on, `status` names the final states (2026-12-25), and
  every other one decides nothing. A record with an unknown status is not taken for a yes.
- **A reconciled outcome counts only over a verified chain.** A gap before the newest
  reconcile receipt of a call could hold one that disagrees, so the checks wait (the call is
  awaiting reconciliation) until the chain is verified through it; a disagreement that is
  visible counts at once. Monitors check the trace again when the chain advances.
- **Allowed is not succeeded** (`trace_receipt_match` 1.5.0, 1.6.0 below): a call the agent reports
  `completed` whose receipt shows the tool answered with an error, or never answered, is an
  `outcome_differs` contradiction, so `tool_called` is no longer authenticated on it. The
  agent sees only what the gateway passes on, so it cannot have seen a success the gateway did
  not. An unknown outcome is left to its reconcile receipt.
- **A spool line cut short by a stop mid-write is set aside at start** (`torn-<time>.jsonl`)
  instead of stopping the gateway: it was never flushed whole, so never answered nor shipped,
  and the call's intent signs it again. A bad line anywhere but last still stops the gateway.

### As built: the last review, and a freeze (2026-12-09)

A second outside review (f666bc7) named three more gaps, each reproduced first:

- **A success the gateway never saw waits for the system of record** (`trace_receipt_match`
  1.6.0). A call the agent reports `completed` whose receipt is of unknown outcome keeps the
  match INCONCLUSIVE and the tool checks at the agent's word until a reconcile receipt decides
  it: `committed` lets the match pass, `not_committed` is an `outcome_differs` contradiction.
- **An MCP tool error is not a success.** The receipt's `upstream.tool_error` marks a result
  with `isError` (the protocol succeeded, the call did not); a span reporting it completed is an
  `outcome_differs` contradiction.
- **The `outcome_unknown` finding clears only on a reconciliation the chain verifies and no
  other disagrees with**; two that disagree keep it open for a person.

**The gateway is frozen here.** Its guarantees (a receipt for every call, crash and timeout
recovery, reconciliation, coverage across restarts, contradictions between the trace and the
receipts) are built and tested with real processes. Reviews now find narrower cases each round
while the gateway has no production user, so further work on it waits for one: a finding that
can lose money or let false evidence count is fixed; anything else goes to
`known-limitations.md`. The next step is general invariant tests (evidence never gains trust from
missing evidence; allowed is not committed; an uncertain side effect is never dropped) rather
than more case-by-case fixes.

*2026-12-22: the freeze is lifted.* The gateway is the place where a verified end user and delegated
rights belong, and that work comes next. See the last section.

*2026-12-23:* its first part is built: a user in a receipt can be proved by a token
([ADR-0034](0034-who-a-tool-call-is-for.md)).

### As built: invariant tests (2026-12-09)

`tests/unit/test_receipt_invariants.py` checks the three rules above on 3,000 executions
generated from fixed seeds: calls with every decision, mode and upstream answer (success, error,
no answer, tool error, unknown), reconcile receipts that agree or not, closing receipts that
count right or wrong, and spans that report the calls truly or not. Receipts are then taken
away to leave a hole, and the chain's verified head stops before it.

- **Evidence never gains trust from missing evidence.** With a hole, the result is never PASS
  or matched, no check of the tool path reads at a higher trust level, and no reconciliation
  appears that the whole evidence lacked.
- **Allowed is not committed.** PASS, matched, or an `authenticated` `tool_called` on a span
  the agent reports completed need a successful answer from the tool or a `committed`
  reconcile receipt.
- **An uncertain side effect is never dropped.** A call of unknown outcome is reconciled,
  awaited, or named in a problem, and a completed one never passes before it is reconciled.

The first rule found one hole, fixed in `trace_receipt_match` 1.7.0. A reconcile receipt
counted once the chain was verified through it, but a later receipt of the trace could still be
missing, and that one could be a reconcile receipt that disagrees. A `committed` then read as
`authenticated` while the evidence against it had not arrived. A reconciliation now counts only
over a chain verified through the trace's last receipt. The other two rules held.

**Nothing found is an answer (2026-12-23, `trace_receipt_match` 1.8.0).** "Allowed is not succeeded" also failed an
agent that asked for an order that does not exist, was told 404 and reported the call as completed. That is what
happened. But a 404 from a wrong address looks the same, so the check must not guess, and the agent must not be
the one who says which it was. The gateway's operator declares it per route (`empty_status`, 404 or 410, `GET`
only) and the receipt carries it signed (`upstream.empty`).

## Rejected

- **A proxy hosted by the platform.** It would put the control plane in the path of every
  production tool call: added latency, an outage that stops tools, and tool data leaving the
  operator's network. ADR-0015's reasoning still holds for the platform itself.
- **HMAC receipts.** Whoever verifies them can also forge them. The capability tokens can use
  HMAC because the issuer and the verifier are the same trust domain; receipts are verified by
  a different party.
- **Receipts signed by the agent's SDK.** The agent would hold the key, so the receipt would
  be as `self_reported` as its spans.
- **Signing canonical JSON.** The platform's `canonical_json` is not RFC 8785, and a correct
  JCS in every gateway language is easy to get subtly wrong (numbers). Signing bytes in a DSSE
  envelope removes the question.
- **JWS.** It would work, but its header-chosen algorithms have a long record of
  implementation mistakes; DSSE was designed to avoid them.
- **COSE and SCITT now, or W3C VC receipts.** SCITT (RFC 9943) is the standard for signed
  statements in a transparency log and is the likely path for external audit; Agent Receipts'
  VC form cannot be verified by stock VC tooling. Both add weight that the trust levels here do
  not need. Exporting receipts as SCITT signed statements stays a later option.
- **A public transparency log (Sigstore Rekor) for receipts.** It would let a third party
  check the chain without trusting the platform's database. Worth adding for external audits,
  together with SCITT, but not needed now.
- **Adopting an existing gateway as the enforcement point.** The ones we found enforce their
  own policy language and do not run the ADR-0015 engine, facts and approvals, or sign per-call
  receipts. They can still feed the platform through the receipt format (§5).
- **A service mesh or eBPF capture.** It sees connections, not tool semantics, approvals or
  policy decisions, and it is heavy to require of every operator.

## Consequences

- Evidence about tool calls can reach `authenticated` without each backend logging requests,
  and `verified` where the backend attests its responses. A misreported trace becomes a failed
  check instead of a silent gap.
- Operators run one more service in the path of their tools. A gateway outage, or a full
  spool, stops those tools, by design.
- The strength of `tool_not_called` still depends on the upstream refusing calls without the
  gateway's token and on the agent having no direct route to it. The platform records the
  first as the operator's declaration and cannot check either.
- A compromised gateway can sign false receipts until its key is revoked. Rotation,
  revocation, declared custody and the chain limit the damage, but do not prevent it. The
  threat model gains entries for gateway key compromise, receipt withholding (chain gaps,
  missing checkpoints), replay (`receipt_id` is unique, `seq` is ordered) and token
  passthrough.
- ADR-0015 ("the platform does not enforce anything at runtime") still holds for the
  platform. The gateway does the enforcing, run by the operator, with the platform's policy
  and verification. ADR-0018's missing `authenticated` level is defined here.

### As built: what is not known never allows (2026-12-22)

A review of the whole platform, each point reproduced first, found the same mistake in several places:
something could not be told, and that was read as "fine". In the gateway and its engine:

- **An approval threshold nobody had read meant "no approval needed".** A condition was either met or
  not, and a missing fact counted as not met. That is right for a constraint and wrong for
  `approval.when` and `escalate_when`: a 15,000 TRY refund was allowed, with a token, when the agent
  had skipped `get_refund_policy`. A condition now has three answers. *Unknown* blocks, and the reason
  names the fact, so the agent can read it and try again. One condition of `approval.when` that
  certainly does not hold is still enough to need no approval.
- **A hook that failed left a call without its receipt** until the next start. It now counts as having
  observed nothing, and any other error inside the gateway after the call went out is receipted as a
  call of unknown outcome.
- **An argument could change the address** a route calls (`..`), and an approval was looked up before
  the caller was checked. Such a path is refused, and the lookup happens only for a call that lacks
  nothing but its approval.
- **An approval that cannot be read is no approval.** Arguments no receipt could state (NaN, a broken
  character) are refused with 400, and a token key too short to use stops the start instead of being
  ignored.
