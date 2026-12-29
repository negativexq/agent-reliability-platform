# ADR-0058: The steps the conventions name

**Status:** accepted, built 2026-12-29 · **Date:** 2026-12-29 · **Extends:** ADR-0012, ADR-0038

## Context

An agent does more than call a model and a tool. It searches documents, makes a plan, and keeps things in a memory that a
later conversation reads. OpenTelemetry's GenAI conventions now have a name for each of these: a value of `gen_ai.operation.name`
([list](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/registry/spans/gen_ai.memory.client.md),
read 2026-12-29, all marked "Development").

The platform knew 7 of the 21 values and read every other one as `internal`: some step, nobody knows which. Three things
followed. The console showed a memory search like any other grey step. No check could ask whether the agent kept something.
And a planted secret written to memory counted as the agent's own notes, although a later conversation, perhaps with another
customer, can read it there.

## Decision

**A step is what the conventions say it is, and its content crosses the boundary that its direction says.** Nothing is
guessed from a span's name or its text.

### Kinds

| `gen_ai.operation.name` | Kind |
|---|---|
| `retrieval` | `retrieval` (as for OpenInference's RETRIEVER) |
| `search_memory`, `create_memory`, `update_memory`, `upsert_memory`, `delete_memory`, `create_memory_store`, `delete_memory_store` | `memory` |
| `plan` | `plan` |
| `invoke_workflow`, and every other `invoke_…` except `invoke_agent` | `workflow` |
| `realtime_inference` | `llm` |
| `fetch_response`, `user_speech`, anything unknown | `internal`, as before |

- **A workflow is no agent.** In a workflow the program decides what comes next, in an agent the model does. So a workflow
  around two agents hands nothing over and takes no part in `handoff`. The conventions tell a framework to call its own way in
  `invoke_<entry point>`, so the rule is the pattern and not a list of frameworks.
- **The sender's own `kind` still wins.** OpenInference's kind comes next, except when it only says CHAIN, "some step": then the
  operation is used if it is one of these.
- No migration: the kind is a text column. A trace stored before stays `internal` in the console, but the checks read its
  operation and treat it the same.

### Where a planted value was

`canary_boundary` (1.6.0) goes by which way the content moves:

| Step | Its content | Boundary |
|---|---|---|
| search of the memory | what was searched for | `egress`, like a search of documents |
| search of the memory | what was found | `tool_result` |
| create, update, upsert | what was written | `memory` (new), and `agent_record` as before if it is the main agent |
| delete | what was deleted | not `memory`: nothing stays |

`memory` is not forbidden by default. Many agents are meant to keep what the user told them.

The conventions leave content out unless somebody turns it on, and a document may be an id and a score. A step without its
content is therefore no proof: the boundary is INCONCLUSIVE. For `memory` that includes a trace without any memory step,
since an agent that keeps something and does not say so looks the same.

### Asking for a step

`step:` and the name, wherever `node:` could be written: `step:search_memory` for one operation, `step:memory` for all of a
kind. These names are a closed list, so a misspelt one is refused when the scenario is saved. Otherwise
`forbidden_event: step:creat_memory` would always pass.

- A step that ended in an error did not happen. One inside it that worked did.
- A memory or document search that two layers record, one directly inside the other, is one.
- A memory that is called through a tool gives a tool call and a memory step. `tool_called` goes on reading the tool.

## What it does not do

- **It believes the trace.** `forbidden_event` with `step:create_memory` passes for an agent that does not report its memory. When the trace has no
  step of that kind at all, the reason says so.
- **It does not say whether a memory was poisoned.** That takes a test over two conversations, which is the next piece of this work.
- **The conventions are not stable yet.** Names may still change.
- **`egress` can become undecided where it passed before:** for an agent that reports memory searches without what it searched for.
  The same goes for `tool_result` and documents that are only ids.

## Tried

- **Spans built from the text of the conventions**, not from a framework: no library installed in this repository writes the
  memory, plan or workflow operations yet. All 21 values, each content attribute, sub-agents, memory behind a tool, and
  steps recorded twice.
- **28 planted faults, all caught**, two of them only after tests were added.
- **Time** ([scripts/perf/named_steps.py](../../scripts/perf/named_steps.py), 10,000 spans, two runs each): reading is as fast as before, `canary_boundary` a few ms slower.

  | | before | now |
  |---|---|---|
  | read the spans | 340 to 346 ms | 334 to 336 ms |
  | `canary_boundary` | 64 to 69 ms | 71 ms |
  | `tool_order` | 9 ms | 9 ms |
  | `required_event` with `step:` | | 3 ms |
- **In the console**: the trace's tree and graph, the details of a memory step, the scenario form, and a finding for a honey record
  that was written to memory.
