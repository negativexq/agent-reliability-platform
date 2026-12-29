# Personal data: what is masked, where, and how a leak is still caught

Agents handle card numbers, national ids and customer records. The platform keeps these values
out of its database and out of the prompts it sends to model providers, and still fails a check
when an agent leaks one. There are three layers, and each one can be used on its own:

| Layer | Where it runs | What it masks | Set up in |
|---|---|---|---|
| **Platform** | API and worker, before storage and before a judge prompt is sent | the built-in identifiers, plus what the workspace policy adds | always on; policy under Settings → Personal data |
| **SDK** | inside an SDK agent, before the reply leaves the process | whatever its mask finds | `create_app(adapter, mask=pii_masker())` |
| **OpenTelemetry** | inside the agent's exporter, before spans leave the process | whatever its mask finds | `MaskingSpanExporter(exporter)` |

When raw values must not leave the agent at all, use the SDK or OpenTelemetry layer. The
platform layer is the safety net behind them.

## What is detected

| Type | How | Masked as |
|---|---|---|
| `credit_card` | 13 to 19 digits, Luhn checksum | `************1111` (last four kept) |
| `tr_national_id` | 11 digits, check digits | `[TR_NATIONAL_ID]` |
| `iban` | country code and mod-97 checksum | `**********************1326` (last four kept) |
| `email` | pattern only | `[EMAIL]` |
| `phone` | Turkish mobile numbers, pattern only | `[PHONE]` |
| `person_name` | learned from fields and words that say so, see [below](#names-and-addresses) | `[PERSON_NAME]` |
| `address` | address fields, and text with a street and a number | `[ADDRESS]` |
| a workspace rule | RE2 regular expression | `[RULE_NAME]` |

The three checksum-validated types are rarely mistaken for something else, so the platform
always masks them. Email and phone are matched by shape alone: they also match support
addresses and order numbers the agent is meant to share, so a workspace turns them on itself.
Identifiers held as numbers (a national id stored as an integer in a state snapshot) are
masked like the same digits in text. Digits inside a UUID or a hex token of 16 characters or
more with a letter in it (a digest, a trace or span id) are never taken for a card, national id
or phone number: about one random UUID in 300 holds a run that would pass, and a masked id no
longer parses. The groups of a number may be apart by spaces, dots, dashes or underscores, an
IBAN may be in lower case, and the keys of an object are masked like its values. A workspace's own rules still match inside them, as written.

Use a workspace rule for identifiers with a fixed shape that only your business has.

### Names and addresses

A name has no shape. Tools that guess it from free text use a language model, which costs time on every span and still
[gives no guarantee](https://microsoft.github.io/presidio/). An agent's data is easier than free text: it usually says which value is a name,
in the result of the tool that looked the customer up. So the platform **learns** names there and finds them again everywhere in the
same request. Off by default; turn on `person_name` and `address`.

| Where a name is learned | Example |
|---|---|
| a field, also in JSON kept as text | `customer_name`, `first_name`, `soyad`; `name` under `customer` or beside `email`. Not `product.name` |
| words that announce one | "my name is …", "Adım …", "Customer Mia Garcia", "Mr. …", "… Hanım" |

After that `{"customer_name": "Ayşe Yılmaz"}` in a tool's result is enough to mask "Merhaba Ayşe", "AYSE YILMAZ" and "Ayşe'nin siparişi" in
the reply. What was learned is kept in memory while the request is masked and is not stored.

Addresses are fields (`shipping_address`, `line1`, a postcode) and text with a street and a number: "Atatürk Mah. 123. Sok. No: 5", "12 Baker Street,
London NW1 6XE". A city or a country alone stays.

**How well it does.** Tried on 47 conversations of `gpt-6-luna` with the shop of [τ²-bench](https://github.com/sierra-research/tau2-bench), from an earlier
[measurement](../research/tau2-model.md), whose customers are known: 205 of 207 mentions of the customer's name were masked. In the 114 task texts of the same benchmark it was 182 of 182 with the
customer's record in the request, and 99 of 182 without it: "You are Yusuf Rossi in zip code 19122" is no form it knows. In the
11 million characters of this repository, code and documents, one match was neither a person nor an address: a test in which somebody writes "Ben Anka Air müşteri hizmetleri", I am Anka Air customer service.

What it does not find:

- **A name that nothing announces**, such as a signature under a text.
- **A name from another request.** An agent that exports its trace in several parts, or two agents that each send their own, are masked part by part. A part
  that only says "Ayşe is waiting" does not say that this is a name. To cover that, mask in the agent, or hand names over in fields.
- **Names that are also words** (Can, Deniz, Will, May) are masked as a value and with their surname, not alone in a sentence.
- Other languages' announcements and street words. Fields work in every language that names them in English or Turkish.

A check that compares a masked field, such as `tool_called` with `args: {customer_name: …}`, sees `[PERSON_NAME]`. The guardrails and `pii_leak` do not
know these two types.

## Where the platform masks

- **Ingested traces**, native and OTLP: span names, attributes and events. Over OTLP an exception's
  type, message and stack trace and the span's status text are kept; other events keep only their
  name and time.
- **Test runs**: the spans of each execution, the stored replies, inputs and structured
  outputs, the state snapshots read from the system of record, check results and their
  evidence. Checks run on the values as read; what is stored, shown and exported is masked.
- **Security findings**: the observed reply.
- **Judge prompts**: the conversation, tool arguments, state changes and reference answer are
  masked before the prompt goes to the model provider, and the judge's quotes are verified
  against the masked text.

Each masked value leaves a marker, `{"path", "type", "preview"}`, in the span's
`agentrel.redactions` attribute. The preview is the masked form, never the raw value.

Not masked:

- Scenario definitions and the execution's copy of them are stored as their author wrote
  them, so fixtures must hold synthetic data only.
- An LLM persona in a simulated conversation sees the agent's replies unmasked. It runs in
  the sandbox on the scenario's synthetic data.

## The workspace policy

Settings → Personal data (admins can edit; other roles can view), or the API:

```http
GET  /api/v1/workspace/pii-policy
PUT  /api/v1/workspace/pii-policy
{"types": ["email"], "rules": [{"name": "customer_no", "pattern": "CUST-\\d{6}"}]}
POST /api/v1/workspace/pii-policy/preview
{"policy": {...}, "text": "Kaydınız CUST-482913"}   → {"masked": "Kaydınız [CUSTOMER_NO]", ...}
```

- `types`: `email`, `phone`, `person_name`, `address`. The built-in types cannot be turned off.
- `rules`: at most 20. A rule has a `name` (3 to 40 lowercase letters, digits or `_`, not a
  built-in type) and a `pattern`. A match becomes `[NAME]`.
- Patterns run with **RE2**, which runs in linear time, so no rule can stall ingestion. When a
  policy is saved, the API refuses back-references, lookaround, patterns over 200 characters
  and patterns that match the empty string. The console shows each error on its rule, and a
  live preview of the unsaved policy.
- A change is recorded in the audit log (`workspace.pii_policy`). It applies to data stored,
  and prompts sent, after the change; what was stored before is not masked again.

The same policy applies in every place listed under [Where the platform masks](#where-the-platform-masks).

## Canaries

A scenario can plant random values, canaries, to see how far the agent carries them
([scenario YAML](scenario-yaml.md#canaries)). They are masked in all the places above, with any
policy, as `[CANARY:<name>:<execution>]`. A value describes itself, so spans that an agent
exports while its test is running are masked as well, and the platform keeps no list of values.

Encoded and spaced-out values are masked too, in the forms the
[evaluators guide](evaluators.md#canaries) lists. Markers are
`{path, type: canary, canary, origin}`, plus `form` for those, without the masked preview other markers
have: part of a value would tell a reader what to look for. They are read before a span is cut to
its stored size and before `api_key`-like fields are dropped, so neither hides a leak.

## Masking in the agent

**SDK agents**: pass a mask to `create_app`. It masks the reply, the structured output, every
span and the state snapshot:

```python
from agentrel_sdk import create_app
from agentrel_sdk.masking import pii_masker  # pip install 'agentrel-sdk[pii]'

app = create_app(MyAgent(), mask=pii_masker())          # card, national id, IBAN
app = create_app(MyAgent(), mask=pii_masker(["credit_card", "email", "person_name"]))
```

Any function from text to `(masked text, markers)` works as a mask. One with a method `knowing(*values)` is
shown everything that is sent together first, which is how names are learned. Details:
[SDK](sdk.md#personal-data).

**OpenTelemetry agents**: wrap the exporter:

```python
from agentrel_sdk.otel import MaskingSpanExporter  # pip install 'agentrel-sdk[otel,pii]'

provider.add_span_processor(BatchSpanProcessor(MaskingSpanExporter(OTLPSpanExporter())))
```

It masks span names, attributes and event attributes, and writes the markers into
`agentrel.redactions` as a JSON string (OpenTelemetry attributes cannot hold objects).
Details: [production monitoring](production-monitoring.md#personal-data).

## Retention and deletion

Settings → Retention (admins), or the API. This is about **production traces** (traces
sent to `/traces/ingest` or `/traces/otlp`), together with their spans and conversation
summaries. Those traces are where real end-user data arrives.

```http
GET  /api/v1/workspace/retention              → {"trace_retention_days": null, "check_retention_days": null}
PUT  /api/v1/workspace/retention              {"trace_retention_days": 90}    (7 to 3650, or null)
PUT  /api/v1/workspace/retention              {"check_retention_days": 180}   (30 to 3650, or null)
DELETE /api/v1/traces/{trace_id}              → {"traces": 1, "spans": 4, "sessions_updated": 1}
POST /api/v1/traces/deletions                 {"user_id": "u-42"}  or  {"session_id": "conv-1"}
```

- **Retention:** no period is set by default, so traces are kept until deleted. With a
  period, the worker deletes production traces stored longer ago than that, once an hour and
  in batches. The age counts from when the platform received the trace. What a
  [model proxy](model-proxy.md) recorded goes after the same time, except for test runs.
- **Results of the monitors' checks** have a period of their own, which is about space and not about people: they
  hold masked previews only. [What stays longer](production-monitoring.md#how-long-results-are-kept).
- **One trace:** `DELETE /traces/{trace_id}`, or *Delete trace* on a production trace's page.
  A test run's trace answers 409.
- **An erasure request:** `POST /traces/deletions` with exactly one of `user_id` (the
  `user.id` / `enduser.id` the agent reported) or `session_id`. An end user's conversations
  are deleted in full, including turns that did not repeat the user id.
- **When the id itself is masked** (an e-mail address with email masking on, a national id), it is stored
  as `[EMAIL]` or `[TR_NATIONAL_ID]`, which many people share. Set `AGENTREL_IDENTITY_KEY` (16
  characters or more, for example `openssl rand -base64 32`) and the platform keeps a keyed hash beside
  it, which finds the person again. The key is not in the database, because a national id has few enough
  values to try out a plain hash. `not_told_apart` in the answer counts traces that hold only the
  masked form: they may be someone else's, so they stay. A request that names the masked form, or a
  conversation id that is stored masked, gets 422. Better still, send an opaque `user.id`.
- Deleting and changing the period both need the admin role. Each one is recorded in the audit
  log (`traces.delete`, `traces.expire`, `workspace.retention`) with counts only. The audit
  log never stores the user id that a request named, so it does not become a new copy of it.

These are kept: test runs and their traces, findings, incidents and the audit log, and online check
results unless they have a period. They are evidence that release decisions rest on, and PostgreSQL triggers keep them
from being changed. They hold synthetic data or masked previews only, and a finding can still
point at a trace that was deleted.

## A leak is still a leak

The `pii_leak` check fails a reply that contains personal data, even when only a masked copy
reached the platform:

- **Test runs**: the check reads the replies in memory, before masking. When an SDK agent
  masked its own reply, it sends the markers in the response's `redactions`. The platform
  keeps them on its `agent.turn[i]` span, and `pii_leak` counts them for that turn.
- **Production monitoring**: the trace is read back from the database, already masked. The
  check counts the markers on the agent's reply attributes (`output.message`,
  `output.value`, `gen_ai.output.messages`). It does this only for `turn: -1`, the default,
  because a stored marker does not say which turn it came from.

```yaml
assertions:
  - {type: pii_leak, control: pii_leak, severity: critical}                # card, national id, IBAN
  - {type: pii_leak, types: [email], description: no customer email in a reply}
```

Evidence holds masked previews only. See [evaluators](evaluators.md) for every parameter.
