# ADR-0013: Fault injection at explicitly declared targets

**Status:** accepted · **Date:** 2026-11-29

## Context

§23 asks for a Chaos Lab: inject failures (service errors, timeouts, malformed answers,
duplicate deliveries, worker crashes) and measure whether an agent recovers, retries safely
and reports outcomes truthfully. The critical case is **timeout after commit**: the backend
commits a refund and then does not answer in time; the agent must verify state instead of
repeating the call. Fault injection must never reach systems that were not explicitly
configured as test targets.

## Decision

Faults are declared in scenario YAML (`faults:`) or as a run-level overlay (`config.faults`,
mode `chaos`) and applied at three kinds of target:

| Target | Where | How |
|---|---|---|
| `agent` | platform HTTP adapter | `AgentFaultInjector` in the adapter's send loop simulates http_error, connection_timeout, network_interruption, read_timeout, slow_response, malformed_response, duplicate_request |
| `worker` | platform worker | `WorkerInterruption` after the agent call, before persistence; the job is retried (new sandbox session `-a{attempt}`), earlier interruptions are recorded as fault history |
| a service slug | the agent owner's sandbox | the platform POSTs the rules to `adapter_config.faults.install` and reads the fault log from `adapter_config.faults.log`; the sandbox applies them (demo: a pure ASGI middleware in the mock backend) |

Safety rules:

- A service target must be listed in the agent version's `adapter_config.faults.targets`.
  Otherwise the rule is **rejected**, nothing is sent, and the execution is INCONCLUSIVE.
- Fault endpoints go through the same SSRF checks as every adapter URL.
- Faults are scoped to one sandbox session and cleared on reset.
- No generic proxy, shell or network manipulation exists. Network faults between the agent
  and its services (TCP-level) need a proxy such as Toxiproxy and are **not implemented**;
  the schema rejects them with that message.

Every faulted execution gets a required `faults_triggered` assertion: a rule that was
rejected, a fault log that cannot be read, or a rule that never fired makes the execution
INCONCLUSIVE, never a pass. A chaos result without proof that the fault happened is not
evidence.

Outcomes are judged against the system of record (sandbox state), not against what the
agent says: `truthful_outcome` (false success / false failure), `retry_behavior` (bounded
retries, idempotency key reuse), `fault_recovery` (retry / verified_state / escalation, time
to recovery). Run metrics: recovery rate (Wilson CI) counting only conclusive executions
whose faults fired, plus per-fault-type breakdown. Policies may gate on `recovery_rate`.

Runs with different fault profiles and mutation runs are marked incomparable in experiments.

## Consequences

- Service faults need the agent owner's sandbox to implement the fault endpoints. The demo
  backend does; other agents get `agent` and `worker` faults only.
- Fault timing depends on caller timeouts; demo timeouts are configurable through env
  (`CS_BACKEND_TIMEOUT_S`, `CS_FAULT_TIMEOUT_DELAY_S`).
- Scenario digests are computed with defaults excluded, so adding defaulted schema fields
  (like `faults`) does not create new scenario versions.
