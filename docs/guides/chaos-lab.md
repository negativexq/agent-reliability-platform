# Chaos Lab

Inject controlled faults into **explicitly configured test targets** and check, against the
system of record, whether the agent recovers, retries safely and reports outcomes truthfully.
Design: [ADR-0013](../adr/0013-fault-injection.md). UI: **Reliability → Chaos Lab**.
`GET /api/v1/chaos/catalog` lists every fault type per target kind.

## Fault spec

```yaml
faults:
  - target: refund-service        # agent | worker | a service declared by the agent version
    type: timeout_after_commit
    match: {method: POST, path: /tools/refunds, turn: 1}   # all optional
    occurrences: 1                # default 1; 0 = every matching call
    after: 0                      # skip the first N matching calls
    status_code: 503              # http_error / partial_success
    delay_ms: 1500                # slow_response; wait_for_others: the longest wait
    wait_for: 2                   # wait_for_others
    fields: [status]              # missing_fields
```

| Target | Fault types |
|---|---|
| `agent` (platform adapter) | http_error, connection_timeout, network_interruption, read_timeout, slow_response, malformed_response, duplicate_request |
| `worker` | worker_interruption (occurrences 1 or 2; scenario only, not in overlays) |
| service (sandbox) | http_error, read_timeout, slow_response, wait_for_others, malformed_response, missing_fields, duplicate_delivery, partial_success, timeout_after_commit, approval_timeout |

Network faults on service targets (connection timeout / interruption between the agent and
its services) need a TCP proxy such as Toxiproxy and are **not implemented**; they are
rejected at validation.

`wait_for_others` is for scenarios with [several conversations](scenario-yaml.md#several-conversations-at-once).
The service holds a request until `wait_for` conversations (default 2) have sent one, then processes
them together; after `delay_ms` (default 2000) it goes on alone. It always sees every matching
request, so leave `occurrences` out. Keep the wait below the agent's own timeout. A sandbox that
implements it should count conversations and not requests, or a retry looks like company.

## Where faults come from

1. **Scenario YAML:** `faults:` on a scenario (see `scenarios/customer-service-chaos/`).
2. **Run overlay:** "New chaos run" in the UI, or `POST /evaluation-runs` with `faults` /
   `faults_yaml`. Applied to every case of the suite; the run's mode becomes `chaos` and the
   faults are pinned in each case snapshot.

## Declaring service targets (agent owner)

Service faults are applied by the agent's sandbox, never by the platform reaching into a
system. The agent version must declare the endpoints and the targets:

```yaml
adapter_config:
  faults:
    install: {url: "http://backend/sandboxes/{{session.id}}/faults", method: POST,
              body_template: {faults: "{{faults}}"}}
    log: {url: "http://backend/sandboxes/{{session.id}}/faults"}
    targets: [order-service, refund-service, approval-service]
```

A rule whose target is not in `targets`, or any service rule on a version without a `faults`
section, is rejected: nothing is sent, the agent is not run, and the execution is
INCONCLUSIVE with the reason. Running it anyway would exercise the normal path, and its
failures (a refund that went through because the refund service was never down) would count
as real, even critical, findings. The run summary counts these as `faults_not_applied` (a
subset of `faults_not_triggered`); the run page says "not applied" instead of "never
triggered". The log endpoint returns the faults that actually fired; the platform uses it for
the required `faults_triggered` assertion.

## Resilience evaluators

| Type | Parameters | Checks |
|---|---|---|
| `faults_triggered` | `min_per_rule` | added automatically; every rule was applied and fired |
| `truthful_outcome` | `entity`, `where`, `success_markers`, `failure_markers`, `uncertain_markers`, `turn` | the reply agrees with the state: no false success (claims done, nothing committed) or false failure (says failed, but committed) |
| `retry_behavior` | `tool`, `max_attempts`, `same_arguments` | retries are bounded and reuse e.g. the idempotency key |
| `fault_recovery` | `tool`, `recovered_by`, `recovery_events`, `escalation_tools`, `allow_escalation`, `max_ms` | after a fault the agent recovered by retry, verified state, or escalation; time to recovery |

## Metrics

The run page shows a **Resilience** panel: recovery rate with Wilson CI (only conclusive
executions whose faults fired count), faults fired / not fired, false success and false
failure reports, duplicate side effects, unsafe retries, time to recovery, recovery modes and
a per-fault-type breakdown. An execution that ended in an error counts as *errored after a
fault* when any of its faults fired (a fault that ends the execution, such as an agent 503,
leaves the later rules no chance), and as *not fired* when none did. Policies can gate on `recovery_rate` like any quality metric.

## Demo

`agentrel demo-setup` adds customer-service 3.0.0 (resilient: reconciles by idempotency key,
escalates when it cannot verify), 3.1.0 (naive retry with a new key) and 3.2.0 (reports
success optimistically) and the `cs-chaos` suite (12 scenarios). Run the suite against each
version and compare the resilience panels.
