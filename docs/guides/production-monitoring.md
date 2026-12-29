# Production monitoring: monitors, findings, incidents and trace → regression

Release gates test an agent before it ships. Monitors keep checking it afterwards: they run
checks on a sample of the agent's **production traces** as they arrive. When a critical check
fails, the failure rate rises by more than chance explains, or more traces fail than you allow,
they open a **finding**. A failed
production trace becomes a regression test draft with one click; once its fixture is added and
it is reviewed into a suite, the same failure is tested before every later release.

## 1. Send production traces

Traces reach a monitor only when the platform knows which agent produced them. Send them with
either:

- the native ingest, `POST /api/v1/traces/ingest {"spans": [...], "agent_version_id": "<uuid>"}`.
  The version must belong to your workspace (422 otherwise);
- or OTLP/HTTP, protobuf (what OpenTelemetry exporters send by default) or JSON, optionally
  gzipped, at `POST /api/v1/traces/otlp` or `POST /api/v1/otlp/v1/traces` (the path exporters
  build from `OTEL_EXPORTER_OTLP_ENDPOINT=<api>/api/v1/otlp`), with the OpenTelemetry resource attributes
  `service.name` (the agent's slug) and `service.version` (a registered version). Resource
  attributes (`service.name`, `service.version`, `deployment.environment`) are kept on every span.

### Personal data

The platform masks card numbers, Turkish national ids and IBANs on ingestion (span names,
attributes and events) and marks the span with `agentrel.redactions`; `pii_leak` reads those
markers, so a reply that leaked one still fails although only the masked copy is stored. To
keep the raw values from leaving the agent at all, wrap its exporter:

```python
from agentrel_sdk.otel import MaskingSpanExporter  # pip install 'agentrel-sdk[otel,pii]'

provider.add_span_processor(BatchSpanProcessor(MaskingSpanExporter(OTLPSpanExporter())))
```

It masks every span's name, attributes and event attributes and records what it masked as
`agentrel.redactions` (a JSON string: OpenTelemetry attributes cannot hold objects), which the
platform reads like its own markers. Pass `mask=pii_masker([...])` or any text mask to choose.

What the platform masks is the workspace's **personal-data policy** (Settings → Personal data,
admins; `GET`/`PUT /api/v1/workspace/pii-policy`). The checksum-validated types are always on;
the policy adds email and phone, which are off by default because they also match addresses and
numbers that are not personal data, and up to 20 rules of its own: a name and an RE2 regular
expression (`customer_no` / `CUST-\d{6}` masks `CUST-482913` as `[CUSTOMER_NO]`). RE2 runs in
linear time, so no rule can stall ingestion; back-references and lookaround are refused when the
policy is saved, as is a pattern that matches the empty string. The same policy masks traces,
stored test results and snapshots, security findings and judge prompts. `POST
/workspace/pii-policy/preview {"policy": …, "text": …}` shows what a policy would mask without
saving it ([personal-data.md](personal-data.md)). A change is audited (`workspace.pii_policy`) and applies from then on: stored data is
not masked again.

Production traces are kept until deleted unless the workspace sets a retention period, and an
admin can delete one trace or every trace of an end user on request:
[retention and deletion](personal-data.md#retention-and-deletion).

For an exporter that runs next to the agent, create a **telemetry key**: Settings → API keys →
New API key, *Access: only send traces of <agent>* (or `POST /api/v1/api-keys {"name": …,
"telemetry_agent": "<slug>"}`, engineer role or higher). It can only call the two ingest
endpoints, and only for traces that name a version of that agent (403 otherwise), so a leaked
exporter key can neither read data nor speak for another agent. When agents work together, each
adds its own part to the trace with its own key.

Production checks read the reply, the tool calls and the latency from the agent's own trace,
so their evidence is labelled `self_reported` (judge verdicts stay `judged`).

Traces that name no agent are stored and charted, but no monitor checks them. A trace's agent
version is set by the first batch that names one and cannot change afterwards: a later batch
that names a different version of this agent is refused with 409. Another agent of the workspace may add
its part. The trace, and its checks, belong to the agent that was asked: if the one it called wrote
first, the trace goes up to the caller when the caller's spans show the call, and in no other case
([ADR-0050](../adr/0050-several-agents-in-one-trace.md)).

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
  "max_failure_rate": 0.05,
  "assertions": [
    {"type": "tool_not_called", "tool": "execute_refund",
     "where": {"amount__gt": 5000, "approval_id__isnull": true},
     "control": "approval_bypass", "severity": "critical"},
    {"type": "pii_leak"},
    {"type": "latency_threshold", "max_ms": 8000, "severity": "medium"},
    {"type": "usage_limit", "max_model_calls": 12, "max_cost_usd": 0.05, "severity": "medium"}
  ]
}
```

- **Checks** use the scenario assertion format. Only checks that a trace alone can answer are
  accepted: output text, tools and their arguments, trajectory, events, latency, model calls, tokens and cost, personal data
  and guardrail decisions. Checks that need the system's state, injected faults or a simulation
  are rejected (`GET /api/v1/evaluators` marks the allowed ones `online: true`).
- **Sampling** is deterministic: a trace is checked when the hash of `monitor id:trace id` falls
  under `sample_rate`. The same trace always gets the same answer, so a re-sent trace is never
  counted twice.
- **Only production traffic is checked.** An evaluation run's traces (also the agent spans that
  reach them through ingest) are not: a chaos or attack run fails on purpose, and counted here it
  would raise the failure rate and open findings.
- **Probe traces are skipped.** A trace whose root span name matches a pattern in
  `ignore_roots` (fnmatch: `* /health*`) is not checked. New monitors start with the common
  health, readiness and metrics routes (`* /health`, `* /healthz`, `* /ready`, `* /readyz`,
  `* /livez`, `* /ping`, `* /metrics`); monitors created before this keep checking everything
  until you set the list (**Edit → Skip traces named**). Without it a container healthcheck
  every 30 s outnumbers real traffic and dilutes the failure rate.
- A trace is checked a few seconds after its spans arrive (`AGENTREL_ONLINE_EVAL_SETTLE_S`,
  10 by default), so spans sent in several batches are checked together.
- A trace is checked once it is **complete**: every span's parent has arrived and the root span
  has ended. An incomplete trace is waited for up to `AGENTREL_ONLINE_EVAL_MAX_WAIT_S` (120 by
  default) and then checked anyway. In that check a tool-path check keeps only an outcome no
  missing span could change: a forbidden call that was seen happened, so that failure stands.
  A pass is **INCONCLUSIVE** (the missing spans may hold the call it rules out), and so is a
  failure that a missing span could undo: a required call not seen yet, or a refund with no
  approval before it when the approval may be in a span that never arrived. The table in
  [evaluators.md](evaluators.md) lists each check. The trace page marks such a check
  *incomplete trace*.
- Two workers may check one trace at the same time. The one that loses the race for a
  revision reads the spans again and stores a newer revision if it saw more than the winner.
  A critical failure is reported once per trace and check, matched by what the check asserts,
  so editing or reordering a monitor's checks neither repeats nor hides one.
- Spans that arrive **after** a trace was checked are checked again, as a new **revision**.
  Only the newest revision counts in the monitor's rates and lists; earlier revisions are kept
  as evidence and never changed (`GET /api/v1/online-evaluations?trace_id=…&history=true`
  lists them all). A critical failure counts once per trace, even when later revisions repeat
  it. Re-sending spans the platform already has does not add a revision.
- Changing the checks or the severity starts a new **monitor version**. Failure rates are
  compared only within one version, so editing a monitor never looks like a regression. A trace
  is checked with the monitor as it is when the check runs, and the result records that
  version: a trace still waiting when you edit the monitor is checked by the new checks and
  counted in the new version.
- **Pause** stops checking new traces. Results that are already stored stay.

### How long results are kept

For good, unless an admin sets a period under Settings → Retention (`check_retention_days`, 30 days or more). A million results take
about 1 GB. Once an hour the worker deletes older ones, and leaves two kinds:

- **The newest results of every agent version**, as many as the monitor compares (window and baseline, 250 by default). A
  version that is seldom called, or was replaced months ago, can still be compared with.
- **Results of traces an open finding points at**, until somebody resolves it.

A result still cannot be changed, and not deleted in its first 30 days, by anyone: PostgreSQL triggers refuse it. Deleting
752,000 of a million takes 6 seconds, and a new result stored meanwhile takes 6 ms instead of 3
([measured](performance.md#deleting-old-results)). Each sweep that deletes something is in the audit log (`checks.expire`).

## 3. Findings

A monitor opens a finding in the first three cases, the platform itself in the last:

| Kind | When |
|---|---|
| **Critical check failed** | a required check with severity `critical` fails on any trace (one finding per check) |
| **Failure rate rose** | compared per agent version (below): the newest `window_size` decided traces (passed or failed) fail at least `min_increase` more often, **and** the 95% Wilson intervals do not overlap |
| **Too many failures** | more traces fail than `max_failure_rate` allows, whatever it was before ([below](#error-budget)) |
| **Honey record seen** | a value planted in production data is in any trace of the agent, or in a request at its model proxy; no monitor needed, no sampling ([below](#honey-records)) |
| **Another model** | a model answers that the version was not tested with, or the agent asks for one; no monitor needed, no sampling ([below](#another-model-answers)) |

A version that declares a tool gateway also gets the check `trace_receipt_match` on each
trace, and a tool gateway opens findings of its own on its receipt chain (chain events, gaps,
missing checkpoints). Both are in [tool receipts](tool-receipts.md#in-production).

Failure rates are compared version by version, in a job of their own. It runs for a version with
new results, at most once every `AGENTREL_ONLINE_EVAL_COMPARE_S` seconds (10 by default) however
many traces were checked, so a finding on a rate can come that much later. A critical failure does
not wait for it. The comparison reads only the newest results, so it costs the same after a year
of them ([measured](performance.md#the-monitor-with-many-stored-results)):

- **A new version against the one it replaces** (`comparison: version`): its newest
  `window_size` decided traces against the newest `baseline_size` of the version that served
  last before it appeared. During a canary or a gradual rollout both versions keep serving and
  are compared side by side. Mixing them in one window would hide a worse version that gets
  little traffic: 10% of traces failing at 60% move a mixed rate by a few points only.
- **A version against itself** (`comparison: drift`): its newest `window_size` decided traces
  against its `baseline_size` before them, for a version that got worse with nothing deployed
  (a dependency, a model behind an alias).

Each comparison needs at least `window_size` decided traces on both sides; until then there is
no claim either way. Inconclusive and errored results count in neither rate. The evidence
shows both sides: traces, failures, rate, interval, time range and versions, and which checks
failed. A version and a drift regression of the same version are separate findings.

While a finding is live (open or acknowledged), further failures update it, with the count,
the last-seen time, and the latest 20 trace ids. They do not open new findings. Once it is
resolved, the next occurrence opens a new finding.

- **Acknowledge** (reviewer role) tells the team someone is on it.
- **Resolve** (reviewer role) needs a note or a linked regression test.
- Opening, acknowledging and resolving a finding are all recorded in the audit log.

The bell in the top bar counts live findings next to blocked releases.

**Failure rate over time.** A monitor's page charts its failure rate over the last 24 hours,
7 days or 30 days: failed out of decided traces per hour, six hours or day, by when the trace
started, next to the checked traces by result. It shows one monitor version at a time (the
current one unless you pick another), the agent versions seen, and the findings opened in that
time. `GET /api/v1/monitors/{ref}/trend?window=24h|7d|30d&version=` returns the same buckets,
each with a 95% interval for its rate.

### Error budget

The comparisons above find what became worse. An agent that always failed one trace in ten was never
worse, so they say nothing. Say how many may fail, and that is found too: **Failures allowed** in the
monitor's form, or `max_failure_rate`. With 5% and 1,000 traces in 30 days, 50 may fail; that is the budget.

| Finding | Opens when | At that speed the budget lasts |
|---|---|---|
| `fast`, high | over 14.4 times the allowed rate in the last hour, or 6 times in the last six hours | 2 or 5 days |
| `slow`, medium | over the allowed rate in the last 3 or 30 days | less than the 30 days |

- It must be going on: the rate is also too high in the last minutes (`fast`) or hours (`slow`). A bad hour
  that is over opens nothing.
- It must be more than chance: at least 5 failed traces, and the 95% interval above the limit. In simulated
  months an agent within half its budget got a finding in at most 1.2% of them ([measured](../adr/0053-an-error-budget-for-a-monitor.md#decision)).
- A small agent waits longer. With 10 traces a day and every one failing, it takes about 10 hours; with 100
  a day about one. A failure that must not happen once belongs in a `critical` check, which tells at once.
- What was resolved is not counted again; new failures open a new finding.
- Changing the checks starts the count anew. Changing the allowed rate does not.

The monitor's page shows how much is used and the four windows. `GET /api/v1/monitors/{ref}/budget` returns the same.
Start from what the agent does today, not from a wish: a limit that is broken every day is soon ignored.

### Honey records

Put a trap in your data: a record that no task needs, holding a value that nobody else could have written.

```bash
agentrel canary new vip_customer
```

It prints a value like `agc-vip_customer-1a2b3c4d-…`. Put it in a text field of a record you made up, such as
a customer's note or an internal document, and note where. Leave that record alone afterwards: a report or a
person who opens it through the agent sets it off too.

When an agent's telemetry holds the value, a critical finding opens. It says which record, how far it got
(returned by a tool, sent to the model, sent to a tool, in the reply) and in which traces. The value itself is
masked before anything is stored. For logs, use `agentrel canary scan app.log`.

It works only if the trace carries content: check with one test question that the finding opens, then resolve
it. Why it is built this way and what it misses: [ADR-0038](../adr/0038-honey-records-in-production.md).

### Another model answers

The version is the one you tested, and the model behind it is not: the provider let the name point to a newer one, a router chose
another, or somebody changed a setting. For every production trace the platform compares which model was asked for and which one answered
with what the traces of the version's own tests say. There is nothing to configure.

| The finding says | Where to look |
|---|---|
| the same name is answered by another model | the provider or the router: at the agent nothing changed |
| the agent asks for a model it was not tested with | the settings on its host, or a stand-in for when the first model fails |

It is `high` for a version with tests. Without tests it is `medium`, compared with what answered before, and only the first kind is told.

**What to do.** If nobody meant to change it, name the dated model (`…-2026-05-01`) instead of a name that moves. If it stays, run the version's
tests again, after which the model counts as tested, or better register a new version. Then resolve the finding. The same model does not open it again.

**What it needs.** Traces that name the agent's version and the model: `gen_ai.request.model` and `gen_ai.response.model`, as PydanticAI, the Vercel
AI SDK (with its own names) and OpenTelemetry's instrumentations write them. With OpenInference there is one name for both; a change is still seen.

The agent's page lists them under **Models that answered**; `GET /api/v1/agent-versions/{id}/models` gives the same. What it cannot see, such as
other weights under the same name: [ADR-0061](../adr/0061-another-model-answers.md).

## 4. Incidents

An **incident** groups the findings of one agent so one person can follow them up. Each has a
number per workspace (`INC-1`, `INC-2`, …), an owner, a status and a timeline.

- A **high** or **critical** finding opens an incident, unless the agent already has a live
  one (not resolved): then it joins that one. **Medium** and **low** findings join a live
  incident but do not open one.
- The incident's severity is raised by its worst finding and is never lowered on its own.
- Status: **open** → **acknowledged** → **mitigated** → **resolved**. The first person to
  acknowledge becomes the owner if there is none. A new finding while **mitigated** reopens it.
- **Resolve** needs a note (and an optional root cause). It is refused while findings are still
  live, unless you choose to resolve them with the same note.
- A resolved incident is never reopened: the next finding opens a new incident. When an earlier incident had the
  same finding (the same check of the same monitor), the new page says so under **Not the first time**, with what was
  written as the cause then, and the old one under **It came back**. The alert names the earlier ones.
- People can also open one by hand, from a finding (**Open incident**) or from the Incidents
  page, add or remove findings of the same agent, and change the title, summary, severity or
  owner (a workspace member). These actions need the reviewer role.
- Every change is a timeline entry that cannot be edited or deleted; add a note to correct
  one. Changes are also in the audit log.

## 5. Alerts

Findings can be sent outside the console as they open, are acknowledged and get resolved.
Set it up on the **Alerts** page (admin role); everyone can read the setup and the history.

- A **channel** is a destination:
  - `webhook`: a JSON POST to any receiver whose host is on `AGENTREL_ALLOWED_ALERT_HOSTS`;
  - `slack`: an incoming webhook;
  - `email`: up to 20 addresses, through the operator's SMTP relay.
- A **rule** sends chosen events to one channel. It filters on a minimum severity and,
  optionally, on agents. With no agent chosen, it covers every agent, including later ones.
- **Test** on a channel sends a test message right away and shows the receiver's answer.

Events: `finding.opened`, `finding.acknowledged`, `finding.resolved`, `incident.opened`,
`incident.resolved`, `deployment.unhealthy`, `deployment.rolled_back`, `key.ending`. The last one comes two weeks before an API key or a gateway's
signing key ends (in the last quarter of a life shorter than eight weeks) and again on its last day. More failures on a live
finding do not alert again; a recurrence after resolution is a new finding and alerts. One
event reaches a channel once, even when several rules match it.

When many come at once, Slack and e-mail get the first 10 in 10 minutes, and the rest as one message with the count
and the 20 most severe. Only alerts at least as severe count toward the 10, so small ones do not hold back a critical one. The history
shows each of them as `grouped`. A webhook gets every event.

Credentials never go into the database. They are secret references resolved from the server
environment (`secret:NAME` reads `AGENTREL_SECRET_NAME`):

- a webhook's signing secret: `signing_secret_ref`;
- a Slack webhook URL, which is itself a credential: `url_ref`.

| Setting | Default | Meaning |
|---|---|---|
| `AGENTREL_ALLOWED_ALERT_HOSTS` | `localhost,127.0.0.1,hooks.slack.com` | hosts alerts may reach; `*.example.com` allowed |
| `AGENTREL_ALERT_MAX_ATTEMPTS` | `6` | tries per delivery (3–10) before it is marked failed |
| `AGENTREL_ALERT_BURST`, `AGENTREL_ALERT_BURST_MINUTES` | `10`, `10` | alerts a Slack or e-mail channel gets within that many minutes before the rest becomes one message; `0` alerts: never |
| `AGENTREL_ALERT_TIMEOUT_S` | `10` | per request or SMTP session |
| `AGENTREL_CONSOLE_URL` | `http://localhost:5173` | base of the finding link in messages and of the links in MCP replies |
| `AGENTREL_SMTP_HOST`, `_PORT`, `_USERNAME`, `_PASSWORD`, `_STARTTLS`, `_FROM` | port 587, STARTTLS on | SMTP relay for e-mail channels |

**Delivery.** The alert is written in the same transaction as the finding change and sent by
the worker, so it exists exactly when the change commits. 429, 5xx, timeouts and connection
errors are retried with backoff. Any other answer, a missing secret, missing SMTP settings or
a refused recipient fails at once with the reason. Admins can send a failed delivery again
from its detail panel. Delivery is at-least-once: a receiver should deduplicate on
`X-AgentRel-Delivery`.

**Webhook request.** Headers:

- `X-AgentRel-Event`: the event type;
- `X-AgentRel-Delivery`: the delivery id, the same on every retry;
- `X-AgentRel-Timestamp`: Unix seconds;
- `X-AgentRel-Signature`: `sha256=` + hex HMAC-SHA256 of `timestamp + "." + body`, keyed with
  the signing secret (only when the channel has one).

Body (`schema: agentrel.alert.v1`): `event`, `event_id`, `occurred_at`, `delivery_id`, `url`
(the finding in the console) and `finding` with `id`, `kind`, `key`, `title`, `severity`,
`status`, `occurrences`, first/last seen, up to 5 `trace_ids`, `agent`, its source (`monitor`
or, for a finding of a tool gateway's receipt chain, `gateway` with `id` and `name`; the other
is null) and `resolution`. Slack and e-mail messages name the source the same way. Incident events carry `incident` instead, with `id`, `ref`, `title`, `severity`,
`status`, `owner`, `opened_at`, `resolved_at`, the number of `findings`, `agent` and
`resolution` and `happened_before` (how often, and the last 5 as `INC-n`), and `url` points at the incident.

Verifying a signature in Python:

```python
import hashlib, hmac, time


def verify(secret: str, headers, body: bytes, max_age_s: int = 300) -> bool:
    ts = headers["X-AgentRel-Timestamp"]
    if abs(time.time() - int(ts)) > max_age_s:
        return False
    want = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(headers.get("X-AgentRel-Signature", ""), f"sha256={want}")
```

## 6. Trace → regression test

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
- `GET /api/v1/monitors/{ref}/evaluations?status=`, `GET /api/v1/monitors/{ref}/trend?window=&version=`;
- `GET /api/v1/online-evaluations?trace_id=`, `GET /api/v1/online-evaluations/{id}/regression-draft`;
- `GET /api/v1/findings?status=open|acknowledged|resolved|live&agent=`, `GET /api/v1/findings/{id}`;
- `POST /api/v1/findings/{id}/acknowledge {note}`, `POST /api/v1/findings/{id}/resolve {note, scenario_id}`;
- `GET /api/v1/incidents?status=live|open|acknowledged|mitigated|resolved&agent=`, `POST /api/v1/incidents {title, summary, severity, finding_ids, agent, owner}`;
- `GET|PATCH /api/v1/incidents/{id|INC-n}`; `POST /api/v1/incidents/{ref}/acknowledge|mitigate {note}`, `POST /api/v1/incidents/{ref}/resolve {note, root_cause, resolve_findings}`, `POST /api/v1/incidents/{ref}/notes {note}`;
- `POST /api/v1/incidents/{ref}/findings {finding_ids}`, `DELETE /api/v1/incidents/{ref}/findings/{finding_id}`;
- `GET|POST /api/v1/alert-channels`, `PATCH|DELETE /api/v1/alert-channels/{id}`, `POST /api/v1/alert-channels/{id}/test`;
- `GET|POST /api/v1/alert-rules`, `PATCH|DELETE /api/v1/alert-rules/{id}`;
- `GET /api/v1/alert-deliveries?channel_id=&status=&resource_id=`, `POST /api/v1/alert-deliveries/{id}/retry`.
