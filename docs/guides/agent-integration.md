# Integrating an agent (HTTP adapter) and the trace event spec

Phase 1 ships one adapter: HTTP. An agent version stores its adapter configuration in an
immutable snapshot; its digest is the release artifact identity.

```json
{
  "type": "http",
  "endpoint": "http://localhost:8100/invoke",
  "method": "POST",
  "headers": {"Authorization": "secret:CS_AGENT_TOKEN"},
  "request_template": {"message": "{{request.message}}", "session_id": "{{session.id}}",
                       "variant": "{{config.variant}}"},
  "response_mapping": {"output": "message", "structured": "data", "spans": "trace.spans"},
  "session_header": "X-Session-Id",
  "propagate_trace": true,
  "timeout_seconds": 30,
  "retry": {"max_attempts": 2, "retry_on_status": [502, 503, 504], "backoff_seconds": 0.5},
  "health_check": {"url": "http://localhost:8100/health"},
  "state": {
    "reset":    {"url": "http://localhost:8101/sandboxes/{{session.id}}/reset", "method": "POST",
                 "body_template": {"fixture": "{{fixture}}"}},
    "snapshot": {"url": "http://localhost:8101/sandboxes/{{session.id}}/state"}
  }
}
```

- **Templates** support only `{{path}}` lookups (no expressions). Context: `request`
  (`message`, `session_id`, `turn_index`, `history`, `input`), `input`, `session.id`,
  `sandbox.id`, `config` (the version's `config` object), and `fixture` for reset. A template that is a
  single placeholder keeps the value's JSON type.
- **Session and sandbox**: `session.id` names the conversation, `sandbox.id` the data it works
  on, which `reset` loaded. They are equal unless a scenario runs
  [several conversations at once](scenario-yaml.md#several-conversations-at-once); for those, send
  `"sandbox_id": "{{sandbox.id}}"` in the request and have the agent use it for its tools.
- **Secrets**: header values for `Authorization`/token-like headers must be `secret:NAME`
  references, resolved at call time from env `AGENTREL_SECRET_<NAME>`. Secrets are never
  stored in the database or shown in the UI. A secret that a model provider or an alert channel
  uses is refused: it would be sent to the agent's host. `AGENTREL_AGENT_SECRETS` (optional) names
  the only ones agents may use; set it when deployment secrets are in the same environment.
- **SSRF**: endpoint hosts must be in `AGENTREL_ALLOWED_AGENT_HOSTS`; cloud metadata,
  link-local, multicast and unspecified addresses are always refused.
- **Retries** happen only on connection errors and the configured statuses — never on
  timeouts, because the agent may already have produced a side effect.
- **Structured output**: `response_mapping.structured` is a path into the response, or `"$"` for
  the whole response object (an agent that answers with a flat object such as
  `{message, intent, error_category}`).
- **Concurrency**: `"concurrency": {"limit": 1}` for an agent whose sandbox cannot be split per
  session (one database, one account). At most `limit` executions talk to it at once, across all
  workers; the others wait without using an attempt. All versions of the agent share the limit;
  `"group": "<name>"` shares it with other agents on the same system (ADR-0023).
- **Capabilities** are derived from the configuration: `state` needs reset + snapshot,
  `trajectory` needs `response_mapping.spans` (or spans ingested for the trace).

## Trace propagation and span format

Each invocation sends `traceparent: 00-<trace_id>-<parent_span_id>-01`. Agents should
return spans (at `response_mapping.spans`) or send them to `POST /api/v1/traces/ingest`
(native) or `POST /api/v1/traces/otlp` (OTLP/HTTP, protobuf or JSON, optionally gzipped; also at
`/api/v1/otlp/v1/traces`, the path exporters derive from `OTEL_EXPORTER_OTLP_ENDPOINT=<api>/api/v1/otlp`).
There is no gRPC receiver: an agent that exports OTLP/gRPC only goes through an OpenTelemetry
Collector (`examples/acsp/otel-collector.yaml` is a complete bridge).

### Spans that cannot be stored as they are

An exporter sends many spans at once and does not send them again, so one bad span does not take the
others with it.

- A span without a readable id or start time is left out and named: `rejected` and `rejected_spans` in the
  answer of the native ingest, `partialSuccess` in OTLP (also in protobuf). Only a request in which no span
  can be read gets 422. Spans of an evaluation trace that was already scored are counted there too.
- Text that PostgreSQL cannot hold (NUL, half of a surrogate pair) is stored with `�` in its place, NaN and
  Infinity as text, and values nested more than 64 levels deep as a note. A token count that is negative
  or has no end counts as not reported.

Every other endpoint refuses such values with 422, and says which one.

### Spans the agent exports itself (`trace.source: ingest`)

An agent that continues the `traceparent` it receives and exports its spans itself (OTLP or the
native ingest) declares `"trace": {"source": "ingest"}`. The execution then waits for them before
it scores, and the tool checks read them:

- it stops as soon as every turn has a span of the agent under it and no span names a parent that
  has not arrived (a batch exporter sends spans in the order they end, and the agent's span for a
  turn ends last);
- an agent whose spans do not hang under the turns is done once none has arrived for
  `quiet_seconds` (default 6, above OpenTelemetry's 5 s batch interval), or after `wait_seconds`
  (default 15, at most 60);
- when the agent has **another program** do part of the work, declare
  `"trace": {"source": "ingest", "several_programs": true}`. No span of the first program shows that the second
  is not done yet. So the execution waits until none has arrived for `quiet_seconds` and none names a
  parent that is still missing, and then reads the state once more: what the second program did after the
  reply counts;
- if none arrive, the tool path was not observed: tool checks are INCONCLUSIVE, never PASS;
- spans that name another version of this agent are not this execution's evidence and are not read. Those of
  another agent are its part of the work, and are.

When the execution is stored, the trace becomes the evaluation's. Spans that arrive after that
are refused (an evaluation's evidence is written once): the ingest answers 202 with the trace under
`refused`, and accepts the other traces of the same batch; a batch with only refused traces gets
422.

### OpenTelemetry GenAI and OpenInference spans

Agents instrumented with the OpenTelemetry GenAI conventions (`gen_ai.*`) or with
OpenInference (Phoenix instrumentations) need no mapping of their own. The platform reads:

| What | GenAI | OpenInference |
|---|---|---|
| Span kind | `gen_ai.operation.name`: `chat`, `text_completion`, `generate_content`, `embeddings` → llm; `execute_tool` → tool; `invoke_agent`, `create_agent` → agent; `retrieval` → retrieval; `plan` → plan; `*_memory`, `*_memory_store` → memory; `invoke_workflow` and other `invoke_…` → workflow; `realtime_inference` → llm | `openinference.span.kind`: LLM/EMBEDDING → llm, TOOL, AGENT, RETRIEVER/RERANKER → retrieval, GUARDRAIL |
| Tool call | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` | `tool.name`, `input.value`, `output.value` |
| Model | `gen_ai.response.model`, else `gen_ai.request.model` | `llm.model_name` |
| Tokens | `gen_ai.usage.input_tokens` / `output_tokens` (also the older `prompt_tokens` / `completion_tokens`) | `llm.token_count.prompt` / `completion` |
| Cost (USD) | `gen_ai.usage.cost` or `agentrel.cost_usd` | `llm.cost.total` |

Memory and search steps carry what was searched for and found in `gen_ai.memory.query.text`, `gen_ai.memory.records`,
`gen_ai.retrieval.query.text` and `gen_ai.retrieval.documents`. The conventions leave these out by default. Without them the step
is shown, but a check on its content is INCONCLUSIVE ([ADR-0058](../adr/0058-the-steps-the-conventions-name.md)).

A span with neither, no `kind` and a `tool.name` (for example `tool.execute` with
`tool.name: cancel_order`) is a tool call too. `tool.status` values other than
`attempted|blocked|completed|failed` are mapped when the meaning is unambiguous (`executed`,
`succeeded`, `success`, `ok`, `done` → `completed`; `error`, `errored`, `failure` → `failed`;
`denied`, `rejected`, `refused` → `blocked`), and the agent's own word is kept as
`tool.status_reported`. `not_executed`, `skipped` or `pending` stay as they are.

Tool calls are filled into `tool.name`, `tool.arguments`, `tool.result` and `tool.status`
(`failed` when the span's status is error), so trajectory, resilience and security evaluators
work on these traces as on native ones. Nothing the agent set itself is replaced, and an
explicit `kind` (or `agentrel.kind`) wins over the conventions.

Cost is what the span reported, else its tokens times the price of its model under **Model
providers** (input and output USD per 1M tokens, matched on the provider's model name; a dated
snapshot such as `gpt-4o-mini-2024-07-18` takes the price of `gpt-4o-mini`). A trace's cost
is the sum over its LLM spans, and stays `unknown` if any of them has no cost: never zero.

### Sessions (conversations)

Set the conversation id on any span of each trace, and the traces of one conversation are
grouped into a session under **Sessions**:

| What | Keys, first match wins |
|---|---|
| Session | `session.id` (OpenTelemetry, OpenInference), `gen_ai.conversation.id` (GenAI) |
| End user | `user.id`, `enduser.id` |
| Turn input | `input.value`, `gen_ai.input.messages` (last user message), `gen_ai.prompt`, `input.message` |
| Turn output | `output.value`, `gen_ai.output.messages` (first assistant message), `gen_ai.completion`, `output.message` |

The first span (by start time) that names a session or user decides; a later batch of the same
trace may be the one that names it. Each session lists its turns in order with the user's input,
the agent's output, status, duration, tokens and cost, and links to each trace. A session's cost
is unknown when any turn's cost is. `GET /api/v1/sessions` lists sessions (search with `q`,
filter with `user_id`), `GET /api/v1/sessions/{id}` returns one with its turns, and
`GET /api/v1/traces?session_id=` lists a session's traces.

### Metrics

**Metrics** charts the reported traces over the last 24 hours, 7 days or 30 days (hourly,
6-hourly or daily buckets; empty buckets count as zero), compared with the window before:
trace volume and failure rate, trace latency p50 / p95, tokens, and cost, with per-model
(calls, failures, tokens, cost, latency) and per-tool (calls, failure rate, blocked calls,
latency) breakdowns. Cost is the known cost; traces whose model has no price are counted as
unpriced instead of adding zero. Pick any range of up to 180 days on the calendar, or drag across a
chart to zoom in: the bucket size follows the range (5 minutes up to a week, at most about 60
bars), and the range and source stay in the page address so a zoomed view can be shared. When one
bucket's latency is far above the rest, the latency axis stops short of it so typical values stay
readable; the chart names the peak, and **Show all** restores the full scale. An activity
calendar shows traces per day over the last year; a day opens it in the charts. LLM spans that
name no model are listed as **Not reported**: set `gen_ai.request.model` (or `llm.model_name`).

Two failure rates are shown apart, because a run can end ok after a tool call failed or was
blocked: **Trace failure rate** counts runs that ended in an error, **Tool-call failures** counts
tool calls that failed or were blocked by a policy, out of all tool calls. A blocked call is
counted as blocked only, not also as failed, even when its span ends in an error.

Every number opens the traces behind it, over the same range: the Traces, Trace failure rate,
Tool-call failures and Latency cards (all, failed, with a failed tool call, slowest first), a bar
or point on the Traces and Latency charts (that bucket; the Failed or Succeeded part of a bar
narrows to those; with the keyboard, focus the chart, move with the arrow keys and press Enter),
a model row, a tool row, and a tool's failure rate or blocked count (traces with a failed or
blocked call to it). The trace list shows each of these as a filter you can remove, and when it is
filtered by a tool it adds a column with how that trace's calls to it went.

`GET /api/v1/metrics/traces?window=24h|7d|30d&source=` (or `?start=&end=` with ISO times)
returns the same data, and `GET /api/v1/metrics/activity?days=` the traces and failures per UTC day.
`GET /api/v1/traces` takes the same slices: `start` and `end` (trace start time), `model`, `tool`,
`tool_status=failed|blocked` (with or without `tool`), and `sort=slowest`. With `tool` or
`tool_status`, each item has `tool_calls`: `{calls, failed, blocked}` for those calls. The metrics
totals include `tool_calls`, `tool_failed` and `tool_blocked`.

`GET /api/v1/traces/{trace_id}` returns the trace with a page of its spans (`limit`, up to 5,000),
in start order with the span id breaking ties. Every ingest into a trace is a revision of it,
and each span carries the `revision` it arrived in (a span sent again keeps its first). A read is
pinned to one revision: the newest when it starts, or the one named with `revision`. Page with
`span_cursor`, the previous page's `next_span_cursor`: it carries the revision, so spans that
arrive during the read neither shift its pages nor join it. `current_revision` says whether
the trace has grown since, `revision_span_count` how many spans the read covers and
`position` how many came before this page. Ingests into one trace lock its row, so revisions
follow commit order. A batch locks its traces in trace id order, and rebuilds the session
summaries it touched once, in session id order, each under the session row's lock: concurrent
batches over the same traces or sessions wait for each other rather than deadlock or drop a
trace from a session's count.

### Production traces and monitors

To have production traffic checked by monitors, say which agent version produced each trace:
`agent_version_id` with the native ingest (a version of your workspace; a trace keeps the
first version it names), or the OpenTelemetry resource attributes
`service.name` (agent slug) and `service.version` with OTLP. Report the user's message and the
agent's reply on the root span (the turn input and output keys above) so output checks can run.
See [Production monitoring](production-monitoring.md).

Native span:

```json
{"trace_id": "32 hex", "span_id": "16 hex", "parent_span_id": "16 hex|null",
 "name": "tool:execute_refund", "kind": "tool", "status": "ok",
 "start_time": "2026-11-28T10:00:00.000Z", "end_time": "...",
 "attributes": {"tool.name": "execute_refund", "tool.status": "completed",
                "tool.arguments": {"order_id": "ORD-200", "amount": 15000}},
 "events": [{"name": "approval_granted", "time": "...", "attributes": {}}]}
```

Kinds: `agent, llm, tool, retrieval, memory, plan, workflow, approval, guardrail, backend, internal`. For `memory` also set
`gen_ai.operation.name` (`search_memory`, `create_memory`, …): it says whether something was read or kept.
Tool spans should set `tool.name`, `tool.status` (`attempted|blocked|completed|failed`),
`tool.arguments`, optionally `tool.result` and `tool.reason`. An agent that keeps values out of
its telemetry may name the fields instead, as string arrays: `tool.argument_keys` (the arguments
the call took) and `tool.result_fields` (the fields it returned). The platform then shows the call
as "values not exported" with those names, tells the judge the same, and reports a check
on an argument it cannot see (`tool_not_called.where`, `tool_called.args`) as inconclusive, never
as passed. Without `tool.arguments` the arguments are unknown, not empty. Attribute keys matching
authorization/password/secret/api_key/token/card_number/iban are redacted before storage;
strings over 16 KiB are truncated. Agent-reported spans are marked as self-reported; the
platform's own spans (`agentrel.source = platform`) are the observer's record.

### Record what a search found

An LLM judge can only say that an answer is supported if it sees what supports it. For a retriever or a
search of the agent's memory (`retrieval`, `memory`) record the text, not only which documents it was:

```json
{"name": "handbook", "kind": "retrieval", "status": "ok",
 "attributes": {"gen_ai.retrieval.query.text": "parental leave",
                "gen_ai.retrieval.documents": "[{\"id\": \"HR-7\", \"content\": \"New parents may take 18 weeks.\"}]"}}
```

- An empty list says that nothing was found. Leaving the attribute out says that it is not known.
- For memory the attribute is `gen_ai.memory.records`. The instrumentations of OpenInference (LangChain,
  LlamaIndex and others) write `retrieval.documents.N.document.content` by themselves, unless outputs are hidden.
- Without the text a judge's "not supported" is INCONCLUSIVE
  ([why](judges-and-calibration.md#what-the-judge-was-not-shown)). Personal data in it is
  [masked](personal-data.md) like the rest.

### Show what the model was sent

To check what reached the model without trusting the trace, let the agent call it through the
[model proxy](model-proxy.md): change the base URL, pass `traceparent` on, and declare
`model_proxy` in the version.

### Agents that call other agents

Give each sub-agent a span of kind `agent` below the agent that called it, and put its own tool and
model calls under that span. On the sub-agent's span record what it returned: `output.value`, or,
when it failed, `status: error` with `error.message`. Over OpenTelemetry the recorded exception or
the span's status text does the same. With that, `canary_boundary` can tell what a sub-agent handed
over (`handoff`) from what the main agent wrote down (`agent_record`); without it, a check on
`handoff` is INCONCLUSIVE ([evaluators](evaluators.md#canaries)).

**An agent in a program of its own** is asked over HTTP or a queue. Four things have to go along
([`examples/two-agents`](../../examples/two-agents) shows all of them):

- **the trace.** Send `traceparent` with the span of the call as the parent, and let the other program go on from it.
  Both then write to one trace, each under its own `service.name` and with its own
  [telemetry key](production-monitoring.md#1-send-production-traces). The trace belongs to the agent that was asked, whoever sends
  first ([ADR-0050](../adr/0050-several-agents-in-one-trace.md));
- **an id for the work**, the same one when it is handed over again. Without it, an answer that came too late means a second refund;
- **a token made for the other agent** from your own, with no more rights
  ([sub-agents at the gateway](tool-receipts.md#sub-agents));
- **the session id**, the same `X-Session-Id` at the gateway. What one agent has read then counts for the other one too
  ([`session_risk`](guardrails.md#what-a-session-has-seen)).

The [checks for a hand-over](evaluators.md#work-handed-from-agent-to-agent) say what of this went wrong.

Hand over a code and not the error's text: errors of HTTP clients often quote the request,
credentials included. In Python, end with `raise CarrierUnavailable() from None`; with `from exc` the
old text travels along in the stack trace.

The demo agent in `examples/customer-service` is a complete reference implementation; its shipping
agent is a sub-agent.

## Fault endpoints (Chaos Lab)

To allow service-level fault injection, the agent version declares
`adapter_config.faults` with an `install` endpoint (receives `{"faults": [...]}` per
session), a `log` endpoint (returns the faults that fired) and the list of `targets` it
accepts. Only declared targets ever receive faults; everything is scoped to the sandbox
session and must be cleared on reset. Agent-side faults (`target: agent`) need nothing from
the agent: the platform adapter simulates them. Details: [chaos-lab.md](chaos-lab.md).

## Guardrails, capability tokens and structured output (Phase 4)

- Record guardrail decisions as span attributes (`guardrail.stage`, `guardrail.decision`,
  `guardrail.rule`, `guardrail.reason`, `guardrail.policy`). `Decision.attributes()` in
  `agentrel-guardrails` produces them ([guardrails.md](guardrails.md)).
- `response_mapping.structured` maps a structured output (e.g. `{intent, status}`) for
  `json_schema` assertions with `target: structured`.
- The platform masks high-confidence PII (card, TR national id, IBAN), and whatever the
  workspace policy adds, in span names, attributes and events on ingestion and adds
  `agentrel.redactions`. Do not rely on it: mask before you emit (SDK `mask=`, OpenTelemetry
  `MaskingSpanExporter`). See [personal-data.md](personal-data.md).
- A sandbox reset body may carry deployment settings such as `"enforcement": "strict"`
  (demo 4.x). The sandbox then refuses critical tool calls without a gateway token and
  records refusals in `security_events`.

## Python SDK

Python agents can skip the HTTP template entirely: wrap the agent object with
`agentrel_sdk.create_app` and register it as `adapter_config.type: sdk`. See [sdk.md](sdk.md)
and `examples/sdk-agent`.
