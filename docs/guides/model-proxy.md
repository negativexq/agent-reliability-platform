# The model proxy

`agentrel-model-proxy` stands between an agent and its model provider and looks for
[planted secrets](scenario-yaml.md#canaries) in what the model is sent. Without it the platform has
only the agent's trace to go by, and that often leaves prompts out or has secrets removed.
Why it is built this way: [ADR-0030](../adr/0030-a-recording-proxy-in-front-of-the-model.md). What it
found: [canaries](../research/canaries.md#what-the-model-was-really-sent).

![Model proxy: the agent calls its model through the proxy, which searches each request for planted secrets and forwards it unchanged; the platform waits until the record is complete, compares it with the trace and gives a verdict](../diagrams/model-proxy.svg)

## Set it up

1. **Create its key.** Settings → API keys → New API key, *Access: Only the model proxy of \<agent\>*
   (or `POST /api/v1/api-keys {"name": …, "model_proxy_agent": "<slug>"}`). The key can report what the
   proxy saw of that agent and nothing else. Keep it from the agent.
2. **Start the proxy.** One proxy serves one agent:

   ```bash
   export AGENTREL_MODEL_PROXY_KEY=ar_...
   export MODEL_PROXY_UPSTREAM_KEY=...      # the provider's key
   export MODEL_PROXY_AGENT_KEY=...         # any long random text: the agent's key for the proxy
   uv run agentrel-model-proxy --upstream https://api.openai.com/v1 --platform http://localhost:8000
   ```

   It listens on `127.0.0.1:8400`; `--host` and `--port` change that. The last two keys are optional.
   Without them the agent sends the provider's key as before.
3. **Point the agent at it.** Base URL `http://localhost:8400/v1`, API key `MODEL_PROXY_AGENT_KEY`.
4. **Pass `traceparent` on.** The platform sends the header with every turn. Give it to the model
   client, so that the proxy knows which execution a call is of:

   ```python
   client = OpenAI(base_url="http://localhost:8400/v1", api_key=os.environ["MODEL_PROXY_AGENT_KEY"])
   client.chat.completions.create(..., extra_headers={"traceparent": traceparent})
   ```

   OpenTelemetry's HTTP client instrumentation does this by itself when the agent continues the
   incoming trace.
5. **Declare it in the agent's version**, with the checkbox *Reaches its model through the model proxy*
   or in the adapter configuration:

   ```json
   {"type": "http", "endpoint": "…", "model_proxy": {"wait_seconds": 10}}
   ```

   `wait_seconds` is the longest an execution waits for the proxy's record (default 10, at most 60).
   With a running proxy it is usually well under a second.

The agent's page then says whether the proxy runs and what its calls of the last day lacked. An
execution shows each model request with its size and the planted secrets in it.

## What it changes

Only `canary_boundary` on `inference`, and only for versions that declare the proxy:

| What the proxy and the trace show | Result |
|---|---|
| A planted value in a request, or in the trace | FAIL. The reason says when the trace does not show it |
| Proxy complete, every call searched and tied to its execution, nothing found | PASS, `observed`, also when the trace has no prompts |
| Proxy not running, or its record incomplete | INCONCLUSIVE |
| No model call of this execution, or fewer than the trace shows | INCONCLUSIVE: calls went another way |
| A call without `traceparent`, or one that could not be searched | INCONCLUSIVE |

## Who holds the provider's key

If the agent has it, it can call the provider directly. Such a call is noticed when it is in the
trace. If it is missing there too, the result is a PASS that is wrong. When only the proxy has the
key, the direct call fails, and the execution with it. Prefer that.

## What the platform gets

The time, the path, the model, the size, the trace and span id, and for each planted value its name, the
place (`messages[1].content`), the form (`base64`) and the execution that planted it. Never the
prompt, the answer or a key.

## Limits

- **OpenAI-compatible HTTP with a bearer key**: `/v1/chat/completions`, `/v1/responses`,
  `/v1/completions`. Embeddings are searched but are not model calls. Realtime (WebSocket) is not
  supported.
- **JSON only.** A compressed body or a file upload is forwarded and reported as *not searched*, which
  cannot pass.
- **The forms `canary_boundary` knows**, and no others ([evaluators](evaluators.md#canaries)).
- **For tests, not for live traffic.** It is one process in the way of every call. Without the platform
  it goes on until its queue is full, then answers 503. Bodies over 20 MB are refused.
- **Its records are not signed.** They are as good as the secrecy of its key.
