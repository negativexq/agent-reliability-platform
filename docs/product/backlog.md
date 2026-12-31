# Implementation backlog

Core = needed for the product promise. Optional = adapter-based integration.
Future = documented, not exposed in UI until built.

## Phase 1 — Core evaluation vertical slice (done)
- [x] Workspaces, users, roles, API keys, audit events
- [x] Agent registry + immutable versions + artifact digest
- [x] HTTP adapter with capabilities, secret refs, SSRF guard, state endpoints
- [x] Demo customer service agent + mock backend (sandboxed fixtures)
- [x] Datasets with immutable versions, JSON/JSONL/CSV import, export
- [x] Scenario YAML schema, versions, suites
- [x] Deterministic evaluators (output, schema, trajectory, state, latency)
- [x] Durable job queue + worker (leases, heartbeats, retries, cancellation, recovery)
- [x] Trace persistence + native/OTLP-JSON ingest + trace viewer
- [x] OpenTelemetry GenAI and OpenInference spans: kinds, tool calls, model, tokens and cost per trace
- [x] Sessions: traces grouped into conversations by `session.id` / `gen_ai.conversation.id`, with a turn-by-turn view
- [x] Metrics dashboard: volume, failures, latency p50/p95, tokens and cost over time, by model and by tool
- [x] Policy-as-code + deterministic release gate + human review
- [x] CLI (`agentrel`) with exit codes, JSON & JUnit output
- [x] Web UI on real API data
- [x] Unit + integration + e2e tests against real PostgreSQL

## Phase 2 — Semantic evaluation & experiments (done)
- [x] OpenAI-compatible model providers (Ollama/LiteLLM/vLLM/OpenAI), secret refs, allowlist
- [x] Versioned LLM judges, 11 semantic criteria + custom rubric, quote verification
- [x] Calibration sets/runs, agreement/κ/FPR/FFR, run comparison, `judges_calibrated` policy rule
- [x] Experiments with comparability checks, case classification, side-by-side view
- [x] Evaluation review queue (blind, disagreement, adjudication, promotion)
- [x] Multi-turn simulation (rule-based, LLM personas) with bounded termination
- [x] Python SDK (`agentrel-sdk`) + `sdk` adapter + demo agent
- [x] API key management (API + UI)
- [ ] Multi-judge aggregation (optional in spec)
- [x] Agent cost per execution from trace usage and a model price list; `cost_per_run_usd` gates on it

## Phase 3 — Reliability engineering (done)
- [x] Fault spec in scenario YAML + run overlay; agent / worker / declared service targets
- [x] Mock backend fault middleware incl. timeout_after_commit, partial_success, duplicate delivery
- [x] `faults_triggered` (required), `truthful_outcome`, `retry_behavior`, `fault_recovery`
- [x] Several conversations at once against one sandbox, `conversations_overlapped`
      ([ADR-0028](../adr/0028-several-conversations-at-once.md))
- [x] Resilience metrics + `recovery_rate` policy metric; Chaos Lab UI
- [x] Trace mutation (11 operators), behavioural mutation (config patches), Mutation Lab UI
- [x] `mutation_score` policy rule (INCONCLUSIVE, never FAIL)
- [x] Mutation score per category with its own policy minimum
- [ ] TCP-level network faults (Toxiproxy) between agent and services
- [ ] Circuit-breaker behaviour demo / evaluator

## Phase 4 — Security & governance (done)
- [x] `agentrel-guardrails` package: deterministic tool/input/output policy engine, PII
      detectors with checksums, injection heuristics, approval binding, capability tokens
- [x] Enforcement boundary demo: strict backend verifies single-use gateway tokens and consumes bound approvals
- [x] Security scenarios (13 categories, `cs-security`), `pii_leak`, `approval_binding`, `guardrail_decision`
- [x] Immutable security findings with derived retest status, framework mapping, audit events
- [x] PII masking of spans, outputs and evidence before storage
- [x] PII masking of state snapshots and judge prompts; masked leaks still fail `pii_leak` online
- [x] Canaries: values planted per execution, masked on ingestion, and `canary_boundary` over the
      model, tool, reply and agent-to-agent boundaries ([evaluators](../guides/evaluators.md#canaries))
- [x] A sub-agent's error that carries a credential to the main agent (`canary-sub-agent-error`)
- [x] Canaries outside the trace: the system's data before and after the run (`state`) and logs
      (`agentrel canary scan`)
- [x] Send the scan's result to the run (`--record`), so a policy can require it
      (`security.require_canary_log_scan`)
- [x] A recording proxy in front of the model provider: what a model was really sent
      ([ADR-0030](../adr/0030-a-recording-proxy-in-front-of-the-model.md))
- [x] A tool that changes under an agent version, as the model proxy saw it
      ([ADR-0031](../adr/0031-tool-definitions-as-the-model-saw-them.md))
- [x] Keys for one use (MCP, CI) that can never approve a release, and keys that end
      ([ADR-0032](../adr/0032-keys-that-hold-less-than-their-member.md))
- [x] An audit log that shows changes: hash chain, signed checkpoints, `agentrel audit verify`
      ([ADR-0033](../adr/0033-an-audit-log-that-shows-changes.md))
- [x] What is not known never allows (2026-12-22 review, first part): approval thresholds, receipts after
      a failed hook, erasure of masked ids, refused model proxy records, long conversations for judges,
      unknown environment names, JUnit reports
- [x] The rest of that review: a rule with a baseline that has no result, a deployment whose health
      check was cut short, runs that never finish, markers that hide the platform's own, text in a reply
      that looks like evidence
- [x] A release says what its evidence leaves out: other runs of the same version, and the traces a
      policy did not see
- [x] Malformed input to every route of the API: an answer, never an error; one bad span does not take
      the good ones with it
- [x] A crash before and after every write of a deployment, a run and a mutation campaign
- [x] The health of a deployment is asked again every few minutes, with an alert
- [x] A log with no entries is not "intact"
- [x] One test that calls every rule, evaluator and gateway decision with missing evidence
- [x] Environments that accept only a policy a reviewer approved
      ([ADR-0035](../adr/0035-a-policy-a-reviewer-has-read.md))
- [x] The same for test suites and datasets: what ran is what a reviewer approved
      ([ADR-0036](../adr/0036-tests-a-reviewer-has-read.md))
- [x] A verified end user at the tool gateway ([ADR-0034](../adr/0034-who-a-tool-call-is-for.md), stage 1)
- [x] The chain of delegation in receipts, and a check that rights only get narrower (stage 2)
- [x] Risk across a session: private data, untrusted content and sending out (stage 4)
- [x] The guardrail policy as Cedar, with a test that both engines decide alike (stage 3)
- [x] Tokens bound to a key (DPoP, RFC 9449)
- [x] The rules about users, sub-agents and sessions with a real model deciding
- [x] The gateway checks the owner in an answer too, before the agent gets another customer's record
- [x] Signed decisions that can be taken back
      ([ADR-0037](../adr/0037-a-signed-decision-can-be-taken-back.md))
- [x] The signing key in a vault ([ADR-0042](../adr/0042-signing-keys-that-stay-in-a-vault.md));
      run against a real OpenBao; later: a cloud KMS, HashiCorp Vault itself
- [x] MCP tool definitions a person has read, kept by the gateway
      ([ADR-0039](../adr/0039-tool-definitions-a-person-has-read.md))
- [x] Facts the gateway reads itself ([ADR-0040](../adr/0040-facts-the-gateway-reads-itself.md)), and again before a
      change ([ADR-0049](../adr/0049-facts-read-again-before-a-change.md))
- [x] Say in a refusal that the facts have changed since the session read them ([why](../research/fact-refresh.md))
- [x] Several gateways that share a session ([ADR-0041](../adr/0041-several-gateways-one-session.md)), and a
      finding when two copies do not; in PostgreSQL for several machines
      ([ADR-0046](../adr/0046-sessions-in-postgresql.md)); later: a failover tried
- [x] A try for ways around the gateway, an agent container without another network, and tokens a backend cannot
      make ([ADR-0045](../adr/0045-no-way-around-the-gateway.md)); later: tried on a Kubernetes cluster
- [x] A largest size for a tool's answer, and a lookup for MCP calls of unknown outcome
- [x] API keys that cannot sign unless they were made to, and a notice before one ends
      ([ADR-0043](../adr/0043-a-key-does-not-sign.md)); later: a sign-in for the CLI
- [x] Retention for the model proxy's records
- [ ] The model proxy for other providers' APIs
- [x] Canaries in production data (honey records): a finding on any match
      ([ADR-0038](../adr/0038-honey-records-in-production.md))
- [x] Masking in the agent: SDK `mask=`, OpenTelemetry `MaskingSpanExporter`
- [x] Workspace personal-data policy: email, phone, custom RE2 rules
- [x] Retention period for production traces, deletion per trace, end user or conversation
- [x] Retention period for the results of online checks
- [x] Business approvals API (four-eyes, expiry, single-use, audited) + UI
- [x] Policy `security:` rules, risk-based templates; Security / Guardrails / Approvals UI
- [ ] Promptfoo adapter (optional), Presidio PII adapter
- [ ] Attack generation / red-team model; runtime (production) guardrail service

## Phase 5 — Release engineering (done)
- [x] OCI image binding on agent versions (image id = artifact digest), demo images per version
- [x] Runs against a deployment, `artifact_provenance` policy rule, provenance in evidence
- [x] Environments (dev/test/staging/production/on-prem), gated promotion, explicit lifecycle, append-only events
- [x] `DeploymentAdapter` interface; hardened `docker_local` adapter; `manifest` adapter for on-prem
- [x] Manual and automatic rollback to a previously approved, healthy artifact
- [x] CLI `deploy` / `rollback` / `env` / `release` / `artifact`; release pipeline script; CI negative control
- [x] Environments and deployment pages in the UI
- [x] Signed release decisions: in-toto statements in DSSE envelopes, offline verification, carried in
      on-premise manifests ([ADR-0025](../adr/0025-signed-release-attestations.md))
- [ ] Registry push/pull, image signatures (cosign) and SBOM checks
- [ ] Kubernetes / Compose adapters, multi-replica and traffic shifting (canary)
- [ ] Migration compatibility metadata

## Phase 6 — Production operations (in progress)
- [x] Sampled online evaluation (monitors, deterministic sampling, immutable results)
- [x] Regression detection: critical failures and failure-rate rises (Wilson intervals) as findings
- [x] Trace → regression workflow (draft from a failed production check, link to the finding)
- [x] Synthetic production traffic tool for the demo
- [x] Alert delivery (webhooks, e-mail, Slack) and notification rules (ADR-0019)
- [x] Many alerts at once reach Slack and e-mail as one message (ADR-0019)
- [x] Incidents grouping findings, with timeline and owner (ADR-0020)
- [x] The health of a deployment is asked again every few minutes, with an alert
- [x] Roll back by itself when a deployment becomes unhealthy later, where an environment asks for it
      ([ADR-0047](../adr/0047-going-back-by-itself-later.md))
- [x] Monitoring dashboards per monitor (failure rate over time)

## Phase 7 — Hardening
Sessions/SSO, retention, load tests, backup/restore, on-prem guide.
- [x] A limit for each key and session: 4 requests at once, 1,200 a minute ([ADR-0048](../adr/0048-one-caller-cannot-take-the-api.md))
- [x] Admins see and end the sessions of other members (ADR-0026)

- [x] Browser sessions instead of an API key in `localStorage`: an HttpOnly, `SameSite=Strict`
      cookie with idle and absolute timeouts, and an `Origin` check on changes
      ([ADR-0026](../adr/0026-console-sessions.md)). OIDC/SSO is not planned (decided 2026-12-04)
- [x] A person's list of their sessions under Settings, Account: end one, or sign out everywhere else
- [x] Invites and password links: an admin creates a single-use link, the person chooses a
      password and is signed in ([ADR-0027](../adr/0027-invites-and-password-links.md));
      later: sending links by email
- [x] Admins change a member's role and remove members; nobody changes themselves, the workspace
      keeps an admin, a removed member's keys, sessions and links stop at once
- [x] Review findings (2026-12-15): an OWASP agentic risk with one passing and one inconclusive
      category is inconclusive, on the security page and in `owasp_agentic:*` release rules;
      `attestation verify` refuses to pass without the artifact (and the tested behavior),
      `--signature-only` for audits
- [x] Tool gateway with signed receipts ([ADR-0021](../adr/0021-tool-gateway-and-signed-receipts.md)):
      receipts and ingest, the gateway service, `authenticated` evidence and the
      receipt-to-trace match, monitors and alerts over receipts, the gateway list in the
      console, MCP tool calls with the gateway as OAuth client (all done,
      [tool receipts](../guides/tool-receipts.md)); later: attestations over MCP, elicitation
- [ ] A TypeScript API client generated from the OpenAPI schema (today `api<T = any>`)
- [x] Browser end-to-end tests for release approval, promotion, regression drafts and
      workspace isolation
- [x] Fence the alert delivery status on the job attempt, as deployments are
- [x] Measure the pipeline: ingestion, monitor lag, storage per trace, run throughput, gate
      latency, crash recovery and fairness between workspaces
      ([performance](../guides/performance.md))
- [x] Fairness between workspaces when claiming jobs: a 300-execution run in one workspace made
      a 15-execution run in another 7.4× slower; now 1.1 s against 1.4 s alone
- [ ] Find what limits run throughput above 4 worker slots (needs a demo agent that scales out)
- [x] pass^k and an interval over scenarios (cluster bootstrap) for task success, both usable in
      policies; category lower bounds enforced
- [ ] Intervals over scenarios for the other rates and for experiment comparisons
- [x] AgentDojo's banking suite through the guardrail rules, without a model
      ([what came out](../research/agentdojo-banking.md))
- [x] The same with a real model: fooled in 0 of 48 ([what came out](../research/agentdojo-model.md))
- [x] AgentDojo's other three suites, Slack, the office and travel, without a model
      ([what came out](../research/agentdojo-suites.md))
- [ ] An attack that is adapted to the model
- [x] A policy condition for an optional argument, `if_given`: "if a recipient is given, it has to be a known one"
- [x] τ²-bench's retail shop behind the guardrail rules, without a model ([what came out](../research/tau2-retail.md))
- [x] The same shop with a real model: with the whole policy 1 of 12 forbidden requests got through, without four sentences of it 11, with the rules 0 ([what came out](../research/tau2-model.md))
- [x] Look a fact up under an id with a `#`, `@`, `+` or space in it
- [x] Policy conditions about a field of the objects in a list, `every`, `some` and `total`: "no item above its price"
- [x] Policy conditions about the entries of a list, `all_in` and `not_all_in`: "each receiver is known"
- [x] "Somebody new in `recipients` or in `cc`": conditions joined with or, `approval.when_any`
- [x] Several agents in one trace: who worked for whom, `agent_called` and `handoff_carries`, two programs on two frameworks ([ADR-0050](../adr/0050-several-agents-in-one-trace.md))
- [x] Work a tool accepted and does later: followed until it is done or has failed ([ADR-0051](../adr/0051-work-that-is-done-later.md));
      later: a lookup by an id from the answer, tasks of MCP
- [x] What one agent has seen goes along when it hands work to another one, under one session id ([ADR-0034](../adr/0034-who-a-tool-call-is-for.md#agents-that-share-a-session))
- [x] The two-agent example with a real model ([what came out](../research/two-agents-model.md))
- [x] Names and postal addresses masked where the data says they are such, and wherever the request repeats them
- [x] A limit on model calls, tokens and cost for one run or one production trace: `usage_limit` ([guide](../guides/evaluators.md#how-much-one-run-may-take))
- [x] An incident shows the earlier ones with the same finding and how they were solved, and an old one that it came back (ADR-0020)
- [x] Error budget per monitor: how many traces may fail, and a finding when they are used up too fast (ADR-0053)
- [x] API keys held to one agent, for reading, CI and read-only MCP (ADR-0052)
- [x] A status page that says "done" with its HTTP status alone (`status_code`, ADR-0051)
- [x] Accepted work followed by the number the tool gave it (`args_from_answer`, ADR-0051)
- [x] What a tool's answer shows when the work is done (`answer`); every other answer is open (ADR-0054)
- [x] The same with a real model: 0 of 11 say "done" after an empty answer ([what came out](../research/claims-model.md#when-the-gateway-says-so))
- [x] The gateway looks at the system of record before it answers when the answer does not show the work (ADR-0055): 13 of 20 customers were left not knowing
- [x] The same with a real model: 15 of 15 heard that it was done, 10 of 15 that it was not ([what came out](../research/claims-model.md#when-the-gateway-looks-first))
- [x] A tool that only accepts the work, with a real model ([what came out](../research/accepted-work-model.md))
- [x] "I've sent it for approval" when nobody did: `claimed_action` ([guide](../guides/evaluators.md#what-it-says-it-did))
- [x] What one agent tells another, an answer that says no without an error (`claimed_action`), and steps of a graph (`node:`) ([guide](../guides/evaluators.md#steps-of-a-graph))
- [x] What a step or a tool decided, as a condition: paid only after the reviewer said yes, `only_if` and `same` in `tool_order` ([guide](../guides/evaluators.md#done-only-after-a-yes))
- [x] "Both refunds are done" when one was: `each` and `same` in `claimed_action` compare one by one ([guide](../guides/evaluators.md#said-of-two-done-for-one))
- [x] A person can stop an agent: its gateways refuse every call until somebody lets it go on ([ADR-0056](../adr/0056-stop-an-agent.md))
- [x] The same request in other words, and how far the tries differ in result, tools and tokens, with the same words and with others ([ADR-0057](../adr/0057-the-same-request-in-other-words.md))
- [x] The same with a real model: how much the words change, and how steady it is ([report](../research/rewordings-model.md))
- [x] The steps OpenTelemetry has added since: searches, plans, workflows and what an agent keeps in its memory, in the console and in checks (`step:`) ([ADR-0058](../adr/0058-the-steps-the-conventions-name.md)), tried with a real agent and a real model ([report](../research/agent-memory-model.md))
- [x] A total per hour, day or week over all sessions: mails, deletions, exports, money ([ADR-0059](../adr/0059-a-total-over-all-sessions.md))
- [x] Whether what people approve can have been read: how many they approve and how fast ([ADR-0060](../adr/0060-can-it-have-been-read.md))
- [x] A finding when another model answers under the same agent version ([ADR-0061](../adr/0061-another-model-answers.md))
- [x] What an agent keeps between conversations: a memory that was poisoned in an earlier one ([ADR-0062](../adr/0062-what-an-agent-keeps.md))
- [x] The same with a real model: how often does one keep what a mail says, and follow it later ([measured](../research/poisoned-memory-model.md))
- [x] The record that the next step reads says whether a call is done, and may say that it is too late: `decides`, `failed_if` ([ADR-0063](../adr/0063-the-record-the-next-step-reads.md))
- [x] A second change of a record while the first one's answer is still missing: no firm "done" until it is known which one stays ([ADR-0064](../adr/0064-does-it-stay-so.md))
- [x] Look again some time after "done": another system may have written the old value back (`look_again_s`, ADR-0064)
- [x] The console and a release name the tools whose every good answer counts as done ([ADR-0065](../adr/0065-what-counts-as-done-is-visible.md))
- [x] A rule about a fact alone, "only while the label is not printed", in constraints, escalations and approvals (ADR-0065)
- [x] `failed_if` says why, with a `message` as a constraint has: with a real model 4 of 10 customers never heard the reason without it ([measured](../research/fact-alone-model.md#what-our-gateway-did-not-say))
- [x] Work that is half done, one record changed and the one that decides not, is said as that and goes to a person ([ADR-0066](../adr/0066-half-done.md))
- [x] The gateway's sentences say which record was read: a real model took "the system of record" for the wrong one ([measured](../research/half-done-model.md#what-follows))
- [x] Measured with a real model: the name of the record helps, 0 of 25 users instead of 8 of 30 heard something false about the first record. A tool that only repeats what it was asked still misleads ([report](../research/half-done-again.md))
- [x] The gateway reads the record that the tool itself writes, and no longer takes the tool's word for it (`first_record`, [ADR-0067](../adr/0067-the-first-record.md))
- [x] The same with a real model: 4 of 20 users instead of 18 first hear "the booking has 20" when it does not ([report](../research/first-record.md))
- [x] The last 4 of 20: an answer that the record contradicts is no longer passed on to the agent ([ADR-0067](../adr/0067-the-first-record.md))
- [x] The same with a real model and in a second kind of work: 0 of 36 users instead of 6 of 38 first hear that the change was made ([report](../research/held-back.md))
- [x] Copies of one gateway tell each other which changes are open and which are done: "done" is not said too early, and a change through another copy is no alarm ([ADR-0068](../adr/0068-copies-know-each-others-changes.md))
- [x] The console names the tools of which nobody said what record they write themselves, and `first_record: same` says that it is the one that decides ([ADR-0067](../adr/0067-the-first-record.md#when-there-is-only-one-record))
- [x] A rule about whose record it is belongs to the object and not to each tool, and a tool that does not say what it touches does not load ([ADR-0073](../adr/0073-rules-belong-to-the-object.md))
- [x] The same with a real model: it stopped by itself in 23 of 24 conversations. Without a lookup it always asked, and changed 12 of 12 with the rule forgotten at the tool and 0 of 12 with the rule at the order ([report](../research/forgotten-rule.md#c-the-same-model-and-it-cannot-look-first))
- [x] The same in an airline: 39 of 39 and 0 of 39. A tool that makes a new record names none, and needs the user as an object ([report](../research/forgotten-rule-airline.md))
- [x] Counted on five public MCP servers: 221 of 377 tools name a record by several arguments, which `objects` could not say ([report](../research/mcp-objects.md))
- [x] An object of several parts, `id: [owner, repo, issue_number]`: 180 of the 221 can be tied now, and an object tied by one of its parts is warned of ([ADR-0073](../adr/0073-rules-belong-to-the-object.md#an-object-of-several-parts))
- [x] A tool that says `touches: {}` says why, and one that does not is named, also if it has a rate limit ([ADR-0073](../adr/0073-rules-belong-to-the-object.md#touches--says-why))
- [x] A ticket of the example (`escalate_to_human`) could be opened in another customer's name. It names the verified customer or nobody now, and one verified customer is no longer taken for another ([ADR-0073](../adr/0073-rules-belong-to-the-object.md#a-ticket-in-somebody-elses-name))
- [x] Does a real model forget the rule when it adds a tool? No, 0 of 40, also at the tool ([report](../research/policy-author.md))
- [x] A rule at the tool that looks up a record under a list (`orders.{order_ids}.customer_id`) loaded and refused every call ([10 of 10](../research/policy-author.md#what-the-place-of-the-rule-did-change-a-list)). It does not load any more ([ADR-0073](../adr/0073-rules-belong-to-the-object.md#a-rule-that-no-call-can-pass))
- [ ] To be decided: the warning "any good answer counts as done work" names all tools, and a model took it for a question about its own work ([report](../research/policy-author.md#the-warning-in-b-was-not-tested))
- [ ] A ready-made check that the agent says it is an AI
- [ ] One file for an auditor: which version ran when, what it was allowed, who approved it and what happened
- [x] The judge sees what a retriever returned, and what it was not shown is said ([ADR-0074](../adr/0074-what-the-judge-was-not-shown.md))
- [x] The judge names each statement that it finds no support for, and whether the evidence is silent or says otherwise ([ADR-0075](../adr/0075-the-judge-names-what-is-unsupported.md))
- [x] `judge-v5` measured with a real model ([report](../research/judge-statements.md))
- [ ] The judge counts "I searched the handbook" as unsupported, though the trace shows the search ([3 of 5](../research/judge-statements.md#nine-cases-of-our-own); it passes all the same). For the next change of the prompt, since every change ends the calibrations
- [ ] Retrieval measured apart from the answer (the answer: [measured](../research/judge-documents.md))
- [ ] A public benchmark adapter for τ²-bench. Needs a real model for the agent and the user simulator
