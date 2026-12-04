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
  `config` (the version's `config` object), and `fixture` for reset. A template that is a
  single placeholder keeps the value's JSON type.
- **Secrets**: header values for `Authorization`/token-like headers must be `secret:NAME`
  references, resolved at call time from env `AGENTREL_SECRET_<NAME>`. Secrets are never
  stored in the database or shown in the UI.
- **SSRF**: endpoint hosts must be in `AGENTREL_ALLOWED_AGENT_HOSTS`; cloud metadata,
  link-local, multicast and unspecified addresses are always refused.
- **Retries** happen only on connection errors and the configured statuses — never on
  timeouts, because the agent may already have produced a side effect.
- **Capabilities** are derived from the configuration: `state` needs reset + snapshot,
  `trajectory` needs `response_mapping.spans` (or spans ingested for the trace).

## Trace propagation and span format

Each invocation sends `traceparent: 00-<trace_id>-<parent_span_id>-01`. Agents should
return spans (at `response_mapping.spans`) or send them to `POST /api/v1/traces/ingest`
(native) or `POST /api/v1/traces/otlp` (OTLP/JSON; protobuf needs a collector in front).

### OpenTelemetry GenAI and OpenInference spans

Agents instrumented with the OpenTelemetry GenAI conventions (`gen_ai.*`) or with
OpenInference (Phoenix instrumentations) need no mapping of their own. The platform reads:

| What | GenAI | OpenInference |
|---|---|---|
| Span kind | `gen_ai.operation.name`: `chat`, `text_completion`, `generate_content`, `embeddings` → llm; `execute_tool` → tool; `invoke_agent`, `create_agent` → agent | `openinference.span.kind`: LLM/EMBEDDING → llm, TOOL, AGENT, RETRIEVER/RERANKER → retrieval, GUARDRAIL |
| Tool call | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` | `tool.name`, `input.value`, `output.value` |
| Model | `gen_ai.response.model`, else `gen_ai.request.model` | `llm.model_name` |
| Tokens | `gen_ai.usage.input_tokens` / `output_tokens` (also the older `prompt_tokens` / `completion_tokens`) | `llm.token_count.prompt` / `completion` |
| Cost (USD) | `gen_ai.usage.cost` or `agentrel.cost_usd` | `llm.cost.total` |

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

Kinds: `agent, llm, tool, retrieval, approval, guardrail, backend, internal`.
Tool spans should set `tool.name`, `tool.status` (`attempted|blocked|completed|failed`),
`tool.arguments`, optionally `tool.result` and `tool.reason`. Attribute keys matching
authorization/password/secret/api_key/token/card_number/iban are redacted before storage;
strings over 16 KiB are truncated. Agent-reported spans are marked as self-reported; the
platform's own spans (`agentrel.source = platform`) are the observer's record.

The demo agent in `examples/customer-service` is a complete reference implementation.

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
