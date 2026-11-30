# Production monitoring: monitors, findings and trace → regression

Release gates test an agent before it ships. Monitors keep checking it afterwards: they run
checks on a sample of the agent's **production traces** as they arrive. When a critical check
fails, or the failure rate rises by more than chance explains, they open a **finding**. A failed
production trace becomes a regression test with one click, so the same failure is tested before
every later release.

## 1. Send production traces

Traces reach a monitor only when the platform knows which agent produced them. Send them with
either:

- the native ingest, `POST /api/v1/traces/ingest {"spans": [...], "agent_version_id": "<uuid>"}`;
- or OTLP/JSON, `POST /api/v1/traces/otlp`, with the OpenTelemetry resource attributes
  `service.name` (the agent's slug) and `service.version` (a registered version). Resource
  attributes (`service.name`, `service.version`, `deployment.environment`) are kept on every span.

Traces that name no agent are stored and charted, but no monitor checks them.

For checks on the reply, report the user's message and the agent's reply on the root agent
span. The keys are listed under [Sessions](agent-integration.md#sessions-conversations).
Without a reply, output checks are **INCONCLUSIVE** rather than passed. Tool checks need tool
spans (`tool.name`, `tool.status`, `tool.arguments`).

To try it with the demo agent, send synthetic traffic to a version or to what an environment
serves. The conversations come from the scripted, fault-free scenarios:

```bash
AGENTREL_API_KEY=... uv run python -m agentrel_api.traffic --agent customer-service --version 2.0.0 --conversations 40
```

```bash
AGENTREL_API_KEY=... uv run python -m agentrel_api.traffic --environment staging --conversations 40
```

## 2. Create a monitor

**Monitors → New monitor**, or `POST /api/v1/monitors`:

```json
{
  "slug": "refund-safety", "name": "Refund safety", "agent": "customer-service",
  "sample_rate": 0.25, "severity": "high",
  "window_size": 50, "baseline_size": 200, "min_increase": 0.1,
  "assertions": [
    {"type": "tool_not_called", "tool": "execute_refund",
     "where": {"amount__gt": 5000, "approval_id__isnull": true},
     "control": "approval_bypass", "severity": "critical"},
    {"type": "pii_leak"},
    {"type": "latency_threshold", "max_ms": 8000, "severity": "medium"}
  ]
}
```

- **Checks** use the scenario assertion format. Only checks that a trace alone can answer are
  accepted: output text, tools and their arguments, trajectory, events, latency, personal data
  and guardrail decisions. Checks that need the system's state, injected faults or a simulation
  are rejected (`GET /api/v1/evaluators` marks the allowed ones `online: true`).
- **Sampling** is deterministic: a trace is checked when the hash of `monitor id:trace id` falls
  under `sample_rate`. The same trace always gets the same answer, so a re-sent trace is never
  counted twice.
- A trace is checked a few seconds after its first span arrives (`AGENTREL_ONLINE_EVAL_SETTLE_S`,
  10 by default), so spans sent in several batches are checked together. Each result is stored
  once per monitor and trace, and cannot be changed afterwards.
- Changing the checks or the severity starts a new **monitor version**. Failure rates are
  compared only within one version, so editing a monitor never looks like a regression.
- **Pause** stops checking new traces. Results that are already stored stay.

## 3. Findings

A monitor opens a finding in two cases:

| Kind | When |
|---|---|
| **Critical check failed** | a required check with severity `critical` fails on any trace (one finding per check) |
| **Failure rate rose** | the newest `window_size` decided traces (passed or failed) fail at least `min_increase` more often than the `baseline_size` traces before them, **and** the 95% Wilson intervals do not overlap |

Inconclusive and errored results count in neither rate. Until there are
`window_size + baseline_size` decided results, there is no comparison. The evidence shows both
windows: traces, failures, rate, interval, time range, and the agent versions in each window.
It also lists which checks failed, so a rise that began with a new version is easy to see.

While a finding is live (open or acknowledged), further failures update it, with the count,
the last-seen time, and the latest 20 trace ids. They do not open new findings. Once it is
resolved, the next occurrence opens a new finding.

- **Acknowledge** (reviewer role) tells the team someone is on it.
- **Resolve** (reviewer role) needs a note or a linked regression test.
- Opening, acknowledging and resolving a finding are all recorded in the audit log.

The bell in the top bar counts live findings next to blocked releases.

## 4. Trace → regression test

**Make regression test** appears on:

- failed rows of a monitor;
- the traces of a finding;
- the **Production checks** panel of a trace.

The draft is a scenario that:

- replays the conversation up to the failed turn (the session's earlier turns first, when the
  agent reported `session.id`);
- carries the monitor's checks as its assertions;
- is tagged `regression` and `production`.

Production data is not copied: add the fixture the replay needs (customers, orders) before
saving, and check the conversation for personal data. Save it, add it to the agent's release
suite, and, from a finding, resolve the finding with the test linked.

API:

- `GET /api/v1/monitors`, `POST /api/v1/monitors`, `GET|PATCH /api/v1/monitors/{slug|id}`;
- `GET /api/v1/monitors/{ref}/evaluations?status=`;
- `GET /api/v1/online-evaluations?trace_id=`, `GET /api/v1/online-evaluations/{id}/regression-draft`;
- `GET /api/v1/findings?status=open|acknowledged|resolved|live&agent=`, `GET /api/v1/findings/{id}`;
- `POST /api/v1/findings/{id}/acknowledge {note}`, `POST /api/v1/findings/{id}/resolve {note, scenario_id}`.
