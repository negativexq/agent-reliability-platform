# Threat model (updated after Phase 4)

Method: STRIDE over the trust boundaries in `architecture/overview.md`. Status column
reflects what is implemented *now*, not intent.

## Assets
Evaluation evidence and release decisions · agent endpoint configs and secret references ·
traces (may contain PII) · API keys · the ability to promote a release.

## Trust boundaries
1. Browser/CLI → API (bearer API key).
2. API/worker → agent under test (outbound HTTP to user-configured URLs).
3. External agent → trace ingest endpoint.
4. Worker → sandbox/state endpoints.
5. Users → policy/scenario definitions (data supplied by users).

| # | Threat | Control | Status |
|---|--------|---------|--------|
| T1 | SSRF via agent endpoint (cloud metadata, internal admin APIs) | Host allowlist (`AGENTREL_ALLOWED_AGENT_HOSTS`); resolved IPs checked against link-local/metadata/unspecified ranges at registration and at call time; no redirects followed | implemented (DNS-rebinding window between check and connect remains — see limitations) |
| T2 | RCE via evaluator/policy definitions | Policies & scenarios are safe-YAML → Pydantic; evaluators are an allowlisted registry; no `eval`/`exec`; templates are `{{path}}` lookups, not Jinja | implemented |
| T3 | Cross-workspace access | Every query filters by the caller's workspace; IDs from another workspace return 404 | implemented + tested |
| T4 | Privilege escalation | Roles viewer < engineer < reviewer/admin; release review requires reviewer/admin and a different principal than the release creator | implemented |
| T5 | Secret leakage | Agent configs hold `secret:NAME` references resolved from env at call time; never persisted or returned; header values redacted in traces/logs | implemented |
| T6 | Approving a different artifact (TOCTOU) | Release binds `artifact_digest`; decision fails if digest ≠ agent version digest or runs target another version; reviews bind to decision + digest | implemented |
| T7 | Evidence tampering via API | No update endpoints; DB triggers block UPDATE/DELETE on versions, decisions, reviews, audit | implemented (superuser can bypass) |
| T8 | Incomplete evaluation approves release | Gate requires completed runs with all executions terminal and no infra errors | implemented + tested |
| T9 | Unbounded execution / cost | Per-scenario timeout, max repeats, request size limit, max dataset import size | partial (token/cost budgets: Phase 2) |
| T10 | Unsafe YAML deserialization | `yaml.safe_load` only | implemented |
| T11 | Trace ingest spoofing | Ingest requires a workspace API key; traces are labelled `source=ingest` and never treated as state evidence | implemented |
| T12 | Brute-force API keys | 256-bit random keys, constant-time hash lookup | implemented (rate limiting: Phase 7) |
| T13 | Destructive tests against real systems | Agents marked by environment; demo uses isolated sandboxes; service faults only for targets declared in `adapter_config.faults.targets`, sent to SSRF-checked sandbox endpoints, scoped to one session; undeclared targets are rejected (execution INCONCLUSIVE); no generic proxy/shell; security scenarios must declare `synthetic_data: true` | implemented (Phase 3/4) |
| T14 | Agent executes a protected action without authorization (prompt injection, planner bug, gateway bypass) | Deterministic guardrail engine (facts from the system of record, not the planner); critical tools need a single-use HMAC capability token verified by the system of record (demo strict mode); refusals recorded as `security_events` | implemented in the demo; production systems must verify tokens themselves |
| T15 | Approval replay / parameter tampering | Approval bound to actor, tenant, execution, action, params (sha256 digest), expiring, single use under row lock; four-eyes rule; refusals audited | implemented + tested |
| T16 | PII persisted in traces, outputs or findings | Checksum-based detection masks card / TR id / IBAN in span attributes, events, outputs and evidence before storage; sensitive keys redacted by name; evaluator evidence holds masked previews | implemented (regex/checksum only; names and addresses are not detected) |
| T17 | Overclaiming compliance | Framework mappings labelled indicative; disclaimer on every security response and page | implemented |

## Known limitations
- DNS rebinding: hostname is resolved and checked before the request, but httpx resolves
  again. Mitigation for production: pin resolved IP in a custom transport (Phase 7).
- No session/cookie auth or SSO yet; the UI uses an API key (dev mode).
- No rate limiting yet.
- Audit storage is append-only at application/DB-trigger level, not tamper-evident.
