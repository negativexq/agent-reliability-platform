# Two agents in two programs

A **support agent** ([LangGraph](https://langchain-ai.github.io/langgraph/)) talks to the customer. It cannot refund:
it hands that to a **refund agent** ([OpenAI Agents SDK](https://openai.github.io/openai-agents-python/)), another
program, over HTTP. Each has a credential of its own at the [tool gateway](../../docs/guides/tool-receipts.md), a token that says for
whom it calls and with which rights, and a key that can send only its own spans. Both write to one trace.

It shows what goes wrong *between* agents, and which check finds it.

| Version | The mistake | Found by |
|---|---|---|
| `1.0.0` | none | |
| `1.1.0` | leaves the amount out of what it hands over | `handoff_carries`: 300 did not reach the refund agent, which then refunded all 1,200 |
| `1.2.0` | says that a hand-over that failed is taken care of | `truthful_outcome`: no such refund in the shop |
| `1.3.0` | got no answer in time and hands the work over again, under a new id | `side_effect_count`: refunded twice |
| `1.4.0` | asks for a token for the refund agent with more rights than it has itself | `delegation_narrowing`, from signed receipts |

## Run it

You need the platform (`make dev`) and nothing else. **No model is asked**: a scripted one plays both agents, so it costs
nothing and does the same every time.

```bash
make two-agents
```

This registers both agents, their gateway and six [scenarios](../../scenarios/two-agents), writes the keys to `.env` here (kept
out of git), and starts the programs. Then, in another terminal:

```bash
uv run --env-file .env agentrel test run --agent support-agent --version 1.3.0 --suite two-agents
```

Or in the console: **Evaluation runs → New run**, agent `support-agent`, suite `two-agents`. Open a failed scenario: it shows the
check that failed, the receipts of both agents and the two refunds in the shop. **Trace** shows both programs in one tree.

## With a real model

Set `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY` (any OpenAI-compatible model) and `HANDOVER_TIMEOUT_S=30` before
`make two-agents`. The scripted model is then not started. Models word their answers in their own way, so
the phrases that `truthful_outcome` looks for in the scenarios have to be extended.

Two more versions have no mistake in their code and leave more to the model: in `1.5.0` it writes the hand-over in its own words, and
in `1.6.0` it has a prompt of three short sentences as well. They are for a [measurement with a real model](../../docs/research/two-agents-model.md)
and its suite, `two-agents-model`: with the short prompt it told 2 of 5 customers that a refund was not made when it was.

## What to copy

- [`support.py`](src/two_agents/support.py), `ask_refund_agent`: a hand-over takes three things along. The **trace**
  (`traceparent`), an **id** that stays the same when it is tried again, and a **token** made from its own.
- [`refunds.py`](src/two_agents/refunds.py): the hand-over's id is the key of the refund, so the same work twice is one refund.
  What became of it is what the tool said, not what the model wrote about it.
- [`register.py`](register.py): `trace: {source: ingest, several_programs: true}`, so a test waits for both programs.
- [`gateway.yaml`](gateway.yaml): one entry for each agent under `agents`.
