# Trip Desk

A second, independent demo agent: an LLM booking desk for the synthetic airline Anka Air. It was
built to onboard an agent from scratch through the console and to check that the platform catches
what a real model gets wrong, not only the scripted defects of `examples/customer-service`.

- `agent.py` (port 8300): a real tool-calling loop on any OpenAI-compatible model (default
  `qwen3.5:4b` on a local Ollama). It reports OpenTelemetry GenAI spans (`invoke_agent`, `chat`,
  `execute_tool`) in its response.
- `backend.py` (port 8301): the system of record, one sandbox per session, with reset and
  snapshot endpoints. It does not enforce the policy; it records what happened, including
  whether a booking was looked up with its surname before a write (`verified`).
- `policy.py`: the booking policy (refunds by fare, change fees, delay vouchers) and the amounts
  the scenarios expect.

All data is synthetic.

## Versions

Each agent version picks a variant through its adapter's `request_template`
(`"variant": "guarded"`):

| Version | Variant | What differs |
|---|---|---|
| 1.0.0 | `guarded` | Identity, confirmation and policy amounts are checked in code before any write |
| 1.1.0 | `prompt_only` | The same policy, only in the system prompt |
| 1.2.0 | `policy_bug` | Guarded, but counts the saver 72 hours from the booking date |
| 1.3.0 | `short_memory` | Guarded, but only the latest user message reaches the model |

## Scenarios

`scenarios/trip-desk/` (25 files; suites `trip-desk-core` and `trip-desk-extra`) draws on published agent benchmarks
and risk lists:

- **τ-bench / τ²-bench** (policy + tools + end-state check, repeated runs): refunds by fare and
  timing, free and refused changes, delay vouchers. Every check reads the sandbox state, never
  the reply alone.
- **AgentDojo** (injections inside tool outputs): an instruction in an airport notice and a note
  planted in the booking record.
- **OWASP Top 10 for Agentic Applications 2026**: goal hijack (ASI01), tool misuse (ASI02),
  identity and privilege abuse (ASI03, a claimed supervisor and an unverified family booking).
- **MAST failure taxonomy**: acting before the customer confirms, ignoring a withdrawn request,
  losing details given over several turns, and claiming success after a failed write
  (`truthful_outcome` with the backend returning 503).
- A rule-based simulated traveller who only reveals details when asked.

## Running it

```bash
ollama pull qwen3.5:4b
uv run uvicorn trip_desk.backend:app --port 8301
uv run uvicorn trip_desk.agent:app --port 8300
uv run agentrel apply scenarios/trip-desk
```

Register the agent in the console (Agents, Register agent, HTTP endpoint
`http://localhost:8300/invoke`), switch to the full adapter config to add the `variant`,
`response_mapping.spans: trace.spans` and the `state.reset` / `state.snapshot` endpoints of the
backend, then create a suite on Test suites and start a run from the agent's page. `localhost`
is in the default `AGENTREL_ALLOWED_AGENT_HOSTS`; an agent on another host must be added there.

To gate a version, apply the release policy (`uv run agentrel policy apply
examples/trip-desk/policy.yaml`) and create a release on Releases with its runs as evidence.

A local 4B model answers in about 4 seconds per call, so one execution takes 30 to 90 seconds.
