# Threat model (updated 2026-12-15)

Method: STRIDE over the trust boundaries in `architecture/overview.md`. Status column
reflects what is implemented *now*, not intent.

## Assets
Evaluation evidence and release decisions · agent endpoint configs and secret references ·
traces (may contain PII) · API keys, console sessions and passwords · the release signing key ·
the ability to promote a release.

## Trust boundaries
1. Browser → API (HttpOnly session cookie, ADR-0026); CLI/CI/exporters → API (bearer API key).
2. API/worker → agent under test (outbound HTTP to user-configured URLs).
3. External agent → trace ingest endpoint.
4. Worker → sandbox/state endpoints.
5. Users → policy/scenario definitions (data supplied by users).
6. Worker → container engine (deployment adapters; operator-configured targets only).

| # | Threat | Control | Status |
|---|--------|---------|--------|
| T1 | SSRF via agent endpoint (cloud metadata, internal admin APIs) | Host allowlists (`AGENTREL_ALLOWED_AGENT_HOSTS`; model providers and alert webhooks have their own, `AGENTREL_ALLOWED_MODEL_HOSTS` and `AGENTREL_ALLOWED_ALERT_HOSTS`); resolved IPs checked against link-local/metadata/unspecified ranges at registration and at call time, and again at connect time: the guarded transports connect to the address they checked, so a DNS answer that changes in between (rebinding) cannot reach a forbidden address; no redirects followed | implemented |
| T2 | RCE via evaluator/policy definitions | Policies & scenarios are safe-YAML → Pydantic; evaluators are an allowlisted registry; no `eval`/`exec`; templates are `{{path}}` lookups, not Jinja | implemented |
| T3 | Cross-workspace access | Every query filters by the caller's workspace; IDs from another workspace return 404 | implemented + tested |
| T4 | Privilege escalation | Roles viewer < engineer < reviewer/admin; release review requires reviewer/admin and a different principal than the release creator | implemented |
| T5 | Secret leakage | Agent configs hold `secret:NAME` references resolved from env at call time; never persisted or returned; header values redacted in traces/logs | implemented |
| T6 | Approving a different artifact (TOCTOU) | Release binds `artifact_digest`; decision fails if digest ≠ agent version digest or runs target another version; reviews bind to decision + digest | implemented |
| T7 | Evidence tampering via API | No update endpoints; DB triggers block UPDATE/DELETE on versions, decisions, reviews, audit | implemented (superuser can bypass) |
| T8 | Incomplete evaluation approves release | Gate requires completed runs with all executions terminal and no infra errors | implemented + tested |
| T9 | Unbounded execution / cost | Per-scenario timeout, max repeats, request size limit, max dataset import size | partial (token/cost budgets: Phase 2) |
| T10 | Unsafe YAML deserialization | `yaml.safe_load` only | implemented |
| T11 | Trace ingest spoofing | Ingest requires a workspace API key; traces are labelled `source=ingest` and never treated as state evidence, and their checks' evidence is `self_reported`; the agent version must belong to the workspace and a trace keeps the first version it names (409 on a change); a telemetry key (scope `telemetry:<agent>`) sends traces of one agent only and can call nothing else | implemented |
| T12 | Brute-force API keys | 256-bit random keys, constant-time hash lookup | implemented (rate limiting: Phase 7) |
| T13 | Destructive tests against real systems | Agents marked by environment; demo uses isolated sandboxes; service faults only for targets declared in `adapter_config.faults.targets`, sent to SSRF-checked sandbox endpoints, scoped to one session; undeclared targets are rejected (execution INCONCLUSIVE); no generic proxy/shell; security scenarios must declare `synthetic_data: true` | implemented (Phase 3/4) |
| T14 | Agent executes a protected action without authorization (prompt injection, planner bug, gateway bypass) | Deterministic guardrail engine (facts from the system of record, not the planner); critical tools need a single-use HMAC capability token verified by the system of record (demo strict mode); refusals recorded as `security_events` | implemented in the demo; production systems must verify tokens themselves. A standalone gateway that authenticates the agent, enforces the policy without passing the agent's token upstream, and signs a receipt per call is proposed in ADR-0021 |
| T15 | Approval replay / parameter tampering | Approval bound to actor, tenant, execution, action, params (sha256 digest), expiring, single use under row lock; four-eyes rule; refusals audited | implemented + tested |
| T16 | PII persisted in traces, outputs or findings | Checksum-based detection masks card / TR id / IBAN in span names, attributes, events, outputs, evidence and state snapshots before storage, and in what judges send to a model provider; a workspace policy adds email, phone and its own RE2 rules (linear time, no ReDoS); agents can mask before sending (SDK, OpenTelemetry exporter) and report markers instead of values; production traces expire after the workspace's retention period and can be erased per trace, end user or conversation (audited with counts only); sensitive keys redacted by name; evaluator evidence holds masked previews | implemented (regex/checksum only; names and addresses are not detected) |
| T17 | Overclaiming compliance | Framework mappings labelled indicative; disclaimer on every security response and page | implemented |

| T18 | Deploying an artifact other than the approved one (test-to-deploy TOCTOU) | Version bound to an OCI image id; release, decision evidence and deployment must name the same digest; adapter re-verifies image id and labels and runs by id; health requires the engine-reported image id; `artifact_provenance` rule requires evidence from a deployment of that digest that served for the whole run | implemented + tested (real Docker e2e) |
| T19 | Skipping environments / promoting a BLOCKed or unreviewed release | Gated environments require PASS for the exact digest and a healthy deployment in `promote_from`; role per environment; rollbacks re-check the decision; identity columns immutable (trigger); every refusal recorded and audited | implemented + tested; CI negative control |
| T20 | Command injection / host takeover through deployments | Targets are operator YAML with strict patterns; users choose environments, not images, ports or commands; docker CLI argv is fixed with no shell; containers on 127.0.0.1, `--cap-drop ALL`, no-new-privileges, read-only, resource limits; no Docker socket exposed to users | implemented (the worker itself needs root-equivalent Docker access) |
| T21 | Secret leakage in deployments | `secret:NAME` resolved in the worker at deploy time and passed as `--env NAME` via the subprocess environment; never stored, logged or put in argv; `config_ref` hashes the target config with secret *names* only | implemented |
| T22 | Concurrent or racing deployments | Environment row lock; partial unique indexes (one active and one in-progress deployment per environment); explicit transition table | implemented + tested |
| T23 | Forged, altered or withheld tool receipts (ADR-0021) | Ed25519 over the DSSE encoding of the exact bytes; the platform holds public keys only; key ids are bound to one gateway and the payload must name the key that signed it; duplicate JSON keys refused; a per-gateway hash chain with signed checkpoints lists gaps; a second receipt for a sequence number is refused and recorded; receipts, checkpoints and chain events are insert-only (trigger); the gateway key can only send its own gateway's receipts | implemented (stage 1); chain events (also a checkpoint that goes back, as a second gateway with the same key sends), gaps past a grace period and missing checkpoints open findings and alerts (stage 4); receipts that arrive after a trace was checked check it again; a stolen signing key works until revoked |
| T24 | Revoked or backdated gateway keys | Revocation at a chosen time; afterwards a key's receipts are accepted only if signed before it, within an hour of arriving, and less than an hour after it; clocks more than 5 minutes ahead refused; `received_at` stored beside the gateway's time | implemented + tested |
| T25 | An agent going around or deceiving the tool gateway (ADR-0021) | The agent holds only its gateway credential, never the tool's; the gateway calls upstreams with its own headers and cannot be configured to forward Authorization, Cookie or Proxy-Authorization; the strict backend refuses critical calls without the gateway's single-use token; facts and approvals come from upstream answers, not from the agent; unknown tools are refused; no receipt can be written means no call (fail-stop); MCP servers get the gateway's own token (client credentials, requested for that server only and only from the configured issuer), never the agent's | implemented + tested (stages 2 and 5); a backend that does not check tokens can still be called directly by anyone holding its own credentials |
| T26 | An agent misreporting its tool calls in its trace (hiding a call, changing arguments or the outcome) to pass evaluations | Behind a declared gateway every execution is matched to the signed receipts by tool call id: a receipt without a span, different argument digests (RFC 8785, taken before masking) or a different decision fail the critical check `trace_receipt_match`, and tool checks fall back to `self_reported`; an execution without its closing receipt is `INCONCLUSIVE`, not passed; upstream attestations that do not verify fail the match | implemented + tested (stage 3); production traces are matched by monitors, with digests taken at ingest before masking, and a failure opens a critical finding (stage 4) |
| T27 | Stealing the console's credential through a script in the page (XSS, a compromised dependency) | The console holds no secret: an HttpOnly, `SameSite=Strict`, `Path=/api` session cookie whose token is stored as SHA-256; idle (2 h) and absolute (12 h) timeouts; sign-out and "sign out other sessions" revoke server-side; a session opened with a key ends with the key | implemented + tested (ADR-0026) |
| T28 | Cross-site requests riding the session (CSRF, login CSRF) | Unsafe methods with the cookie need an allowed `Origin`; sign-in, opening a session from a key and accepting a link refuse a foreign `Origin`; CORS lists the console's origins only | implemented + tested |
| T29 | A leaked invite or password link | 256-bit single-use tokens stored as SHA-256, 7 days (invite) or 24 hours (password); the token sits after `#`, so it reaches no server log or `Referer`, and leaves the address bar at once; a pending invite gives no access; a new link withdraws the last; admins see and withdraw open links; a password set through a link ends the other sessions; audited | implemented + tested (ADR-0027) |
| T30 | Running an artifact other than the one a signed decision was about | `attestation verify` refuses without the artifact, and without the behavior when the evidence ran with one; it recomputes the fingerprint from a manifest's settings; `--signature-only` says it clears no deployment | implemented + tested (ADR-0025); no revocation, no KMS |

## Known limitations
- Deployment worker has root-equivalent Docker access; no image signature verification;
  rollback does not undo business side effects or migrations.
- No SSO (OIDC/SAML not planned). Sign-in is throttled; there is no general rate limiting.
- The release signing key comes from the environment (no KMS/HSM), and signed decisions cannot
  be revoked.
- Audit storage is append-only at application/DB-trigger level, not tamper-evident.
