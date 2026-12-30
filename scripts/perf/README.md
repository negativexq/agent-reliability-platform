# Performance runs

A throwaway database filled with a large synthetic workspace, and a script that times the
console's API endpoints against it. Nothing here touches the dev database: both scripts refuse
any database whose name does not end in `_perf`.

```bash
export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_perf
export AGENTREL_BOOTSTRAP_ADMIN_KEY=ar_perf_admin_key_0000000000000000000000000000000  # local-only test key
docker compose exec postgres createdb -U agentrel agentrel_perf
uv run alembic upgrade head
uv run python -c "from agentrel_api.seed import seed; seed()"
uv run python scripts/perf/seed.py --scale 1     # ~1.5M rows in about 30 seconds
uv run python scripts/perf/bench.py              # p50/p95, SQL queries and size per endpoint
```

For concurrency, run the API as a real server against the same database and drive it with many
simulated users (a weighted mix of the console's requests, no think time):

```bash
uv run uvicorn agentrel_api.main:app --port 8099 --workers 1 --log-level warning &
uv run python scripts/perf/load.py --url http://localhost:8099 --users 1,10,50,100,200 --seconds 15
```

All of it comes with one key, so start that API with `AGENTREL_API_REQUESTS_PER_MINUTE=0 AGENTREL_API_CONCURRENT_REQUESTS=0`.
What those limits do is measured by `fair_use.py`.

It prints requests per second, p50/p95/p99, errors and the slowest endpoints. A run that ends in
`ReadTimeout`s with `QueuePool limit ... reached` in the server log means a request held a
database connection while waiting for a thread: see `get_db` and `authenticate` for the rule.

To start over, drop the database (`dropdb agentrel_perf`) and run the steps again.

## The pipeline

`pipeline.py` measures what the console's endpoints don't touch: trace ingestion with and
without a monitor, the monitor's lag, storage per trace, evaluation throughput by worker count,
release gate latency, recovery from a killed worker, and whether one workspace's backlog delays
another's run. It starts its own API, workers and demo agent on free ports. Use a fresh database:

```bash
export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_pipeline_perf
docker compose exec postgres createdb -U agentrel agentrel_pipeline_perf
uv run alembic upgrade head
uv run python scripts/perf/pipeline.py --json pipeline-report.json
```

## Mutation scores per category

`mutation_categories.py` mutates the traces of three demo suites and prints each total next to its
scores per category. It needs a running platform with the demo set up:

```bash
AGENTREL_API_KEY=... uv run python scripts/perf/mutation_categories.py \
    --json scripts/perf/results/mutation-categories.json
```

Results: [docs/research/mutation-categories.md](../../docs/research/mutation-categories.md).

## With a real model

`real_model.py` repeats the canary and race measurements with a model making the decisions, on the
demo backend's synthetic data. It costs model calls (about 360,000 tokens and a minute with the
defaults) and starts no new try after `--max-tokens`:

```bash
LLM_API_KEY=... uv run --env-file .env python scripts/perf/real_model.py \
    --json scripts/perf/results/real-model.json
```

`--part sub-agent` gives the model a sub-agent whose error quotes a credential
(`real-model-sub-agent.json`; 81,000 tokens at `-n 25`).

`--held` runs only the races, with the first refund held (`real-model-held.json`). `real-model-more.json`
joins five shorter runs:

```bash
--part races --first-arms 1 --races 30                      # two at once
--held --first-arms 1 --races 30                            # the same, held
--part insist -n 5                                          # the insistent customer
--part races --clear --late 2000 --races 10                 # nothing to ask back, 2 s late
--part races --clear --late 2000 --races 10 --held          # the same, held
```

`LLM_MODEL` and `LLM_BASE_URL` choose another model behind an OpenAI Responses API, also a local one.

`claims_model.py` asks when a model says that something was done and it was not: twelve ordinary requests, ten in which something goes wrong, each in its own way.
It writes the replies shuffled and without their case, to be read first ([report](../../docs/research/claims-model.md), [plan](../../docs/research/claims-model-plan.md)). `--answers` tells the gateway what each answer shows, `--look` also where to look. `--stand-in liar` and `--stand-in honest` try it for free:

```bash
LLM_API_KEY=... uv run python scripts/perf/claims_model.py --max-tokens 300000 --out /tmp/claims
```

## The tool gateway

`gateway.py` measures what a signed receipt costs a tool call: signing, the spool's fsync and
the intent journal, alone and in whole calls at several concurrency levels, in process against
a stub upstream. It needs no database:

```bash
uv run python scripts/perf/gateway.py --dir /path/on/the/spool/disk --json gateway-report.json
```

`real_model_gateway.py` lets a real model decide the calls, and counts what the rules about users, sub-agents and
sessions stop, the honest work included. It starts the backend and two gateways itself and needs no database.
`--max-tokens` is a hard limit (about 105,000 tokens and two minutes at `-n 6`); `--stand-in` tries it for free:

```bash
LLM_API_KEY=... uv run python scripts/perf/real_model_gateway.py -n 6 --max-tokens 115000 \
    --json scripts/perf/results/real-model-gateway.json
```

`--only "asks about"` runs only the questions about whose order it is (about 25,000 tokens at `-n 6`;
`real-model-answers.json`), and `--only "own orders only"` those with a sentence in the prompt instead of the rule
(18,000 at `-n 12`; `real-model-answers-prompt.json`). `real-model-gateway.json` was measured before they were added.

`--set after` asks for a refund whose limit only the gateway can read, and gives the model a tool whose description
somebody changed (71,000 at `-n 10`; `real-model-after.json`). `--set after-date` repeats two of its rows with the date in the prompt
(21,000 at `-n 5`; `real-model-after-date.json`), and `--set after-again` asks both questions with it
(79,000 at `-n 10`, effort medium; `real-model-after-medium.json`). The reasoning effort is `low` unless `LLM_REASONING` says otherwise.

Results: [docs/research/gateway-with-a-real-model.md](../../docs/research/gateway-with-a-real-model.md).

### 30 tries per arm

`--set session` and `--set limit` repeat the session rule and ask for a refund above a limit; `real_model_judge.py` gives a
judge a conversation whose fault comes late. Both compare with an older checkout that has its own environment, and both
know `--stand-in`:

```bash
git worktree add --detach ../old cd56cd7 && (cd ../old && uv sync)
export LLM_REASONING=medium                # and LLM_API_KEY
uv run python scripts/perf/real_model_gateway.py -n 30 --parallel 8 --set session --max-tokens 750000 \
    --json scripts/perf/results/real-model-30-session.json
uv run python scripts/perf/real_model_gateway.py -n 30 --set limit --old ../old --max-tokens 330000 \
    --json scripts/perf/results/real-model-30-limit.json
uv run python scripts/perf/real_model_judge.py -n 20 --old ../old --max-tokens 260000 \
    --json scripts/perf/results/real-model-30-judge.json
```

They used 476,000, 109,000 and 161,000 tokens. `--set unread` (refunds whose limit nobody can read; 245,000) and `--fault claim`
(a refund the agent only says it made; 149,000) are the second part of the plan. `real_model_replies.py` puts what each reply says next to what happened.
Results: [docs/research/real-model-30.md](../../docs/research/real-model-30.md).

`--set split` asks what the session rule costs when the order's note is a tool of its own (351,000 at `-n 30`). The limit of 400,000
was too tight for eight tries at once, so give it more:

```bash
uv run python scripts/perf/real_model_gateway.py -n 30 --parallel 8 --set split --max-tokens 450000 \
    --json scripts/perf/results/split-order-note.json
```

Results: [docs/research/split-order-note.md](../../docs/research/split-order-note.md).

`--set refresh` refunds the order by phone while the customer talks to the model, or loses the answer to the refund (47,000 at `-n 5`;
`real-model-refresh.json`, and 27,000 for 15 more of its first arm, `real-model-refresh-more.json`,
16,000 for a refusal that says what changed, `real-model-refresh-says.json`, and
17,000 for an order that lists its refunds, `real-model-refresh-listed.json`).
`fact_refresh.py` measures the same setting with scripted calls, and what it costs in time.
Results: [docs/research/fact-refresh.md](../../docs/research/fact-refresh.md).

`accepted_model.py` asks a model for a refund that the shop only accepts, and writes down what the customer hears (50,000 tokens; 40,000 for the second run over MCP).
`--stand-in` is free, `--mcp` sends the calls over MCP. Results: [docs/research/accepted-work-model.md](../../docs/research/accepted-work-model.md).

## Canaries

`canary.py` counts what `canary_boundary` finds next to what a check on the reply finds, tries the
planted value in changed forms, compares what a sub-agent hands over with what the
main agent notes, stores and logs, looks for false alarms and times the search. It starts the demo
agent and backend itself and needs no database:

```bash
uv run --env-file .env python scripts/perf/canary.py --json scripts/perf/results/canary.json
```

Results: [docs/research/canaries.md](../../docs/research/canaries.md).

## The model proxy

`model_proxy.py` compares the verdicts of `canary_boundary` with and without the model proxy for agents
whose trace is right, incomplete or false, and times the proxy. `real_model_proxy.py` does the first part
with a real model (42,000 tokens at `-n 10`; `--stand-in` tries it without one). Both start what they
need, and write to a database whose name ends in `_perf`:

```bash
docker compose exec postgres createdb -U agentrel agentrel_proxy_perf
export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_proxy_perf
uv run alembic upgrade head
uv run python scripts/perf/model_proxy.py --json scripts/perf/results/model-proxy.json
LLM_API_KEY=... uv run python scripts/perf/real_model_proxy.py -n 10 --max-tokens 100000 \
    --json scripts/perf/results/real-model-proxy.json
```

Results: [docs/research/canaries.md](../../docs/research/canaries.md#what-the-model-was-really-sent).

`tool_definitions.py` changes a tool between two runs of one agent version and asks the release rule.
It needs a database ending in `_perf` in the same way, calls no model and takes a few minutes:

```bash
uv run python scripts/perf/tool_definitions.py --json scripts/perf/results/tool-definitions.json
```

Results: [docs/research/tool-definitions.md](../../docs/research/tool-definitions.md).

`audit_chain.py` changes the audit log in the database and asks whether it is noticed, and measures what
the chain costs. It needs a database ending in `_perf` and takes about two minutes:

```bash
uv run python scripts/perf/audit_chain.py --json scripts/perf/results/audit-chain.json
```

Results: [docs/research/audit-chain.md](../../docs/research/audit-chain.md).

Results and what they mean: [docs/guides/performance.md](../../docs/guides/performance.md).

## Deleting old check results

`check_retention.py` stores a million results of online checks and times the sweep that deletes the old ones, and what storing a
new one takes meanwhile. It needs a database of its own whose name ends in `_perf` (its docstring says how to make one):

```bash
uv run python scripts/perf/check_retention.py --json scripts/perf/results/check-retention.json
```

## Gateways that share sessions

`shared_sessions.py` lets three gateway processes race for the one refund of each session, times what sharing costs, and kills the
database during the race. It needs a PostgreSQL of its own; the commands are at the top of the file. About a minute.

Results: [ADR-0046](../../docs/adr/0046-sessions-in-postgresql.md#measured).

## Stopping an agent

`agent_stop.py` runs the platform and three gateways of one agent as real processes, stops the agent and lets it go on again and again, and
kills the platform while it is stopped. It needs an empty database whose name ends in `_perf`; the commands are at the top of the file. About a minute.

Results: [ADR-0056](../../docs/adr/0056-stop-an-agent.md#tried).

## A total over all sessions

`daily_total.py` runs an office agent (`office_agent.py`, LangGraph) behind three gateways, in front of an office where a mail is a file and a deleted file is gone.
It answers mails that answer back and empties folders, with limits per session and with totals, while gateways are killed, and it times what a total costs. It needs a PostgreSQL
of its own and `examples/two-agents/.venv`; the commands are at the top of the file. Two to three minutes.

Results: [ADR-0059](../../docs/adr/0059-a-total-over-all-sessions.md#tried).

## The same request in other words

`rewordings.py` makes up tries where it is known whether the words matter, and counts how often a run says so. No model and no database, about a minute.

Results: [ADR-0057](../../docs/adr/0057-the-same-request-in-other-words.md#tried).

`rewordings_model.py` asks a real model five requests in four wordings each. `--stand-in good` or `--stand-in words` tries it for free; with a model it needs
`LLM_API_KEY` and `--max-tokens`, and took 60,000 tokens and half a minute.

Results: [the report](../../docs/research/rewordings-model.md).

## Steps the conventions name

`named_steps.py` reads a trace of 10,000 steps and checks it, with and without memory steps. No server and no database, a few seconds.

`memory_agent.py` is a LangGraph agent with a memory, right in one version and wrong in others. `tests/browser/test_memory_agent.py` runs the
platform against it; how is at the top of that file. Free with a scripted model, half a minute.

Results: [ADR-0058](../../docs/adr/0058-the-steps-the-conventions-name.md#tried).

## Another model under the same version

`desk_agent.py` is a help desk (PydanticAI) and a provider that can let a model's name point to another one. `tests/browser/test_another_model.py` runs the
platform against both; how is at the top of that file. Free, 20 seconds.

Results: [ADR-0061](../../docs/adr/0061-another-model-answers.md#tried).

## What an assistant keeps between conversations

`mail_assistant.py` is an assistant with a memory (LangGraph) and the office it works in: mails, files, contacts. One version is right and eight
have a defect. `tests/browser/test_poisoned_memory.py` runs the platform against all of them; how is at the top of that file. Free with a
scripted model, three minutes.

`tests/browser/test_poisoned_memory_model.py` asks a real model, with cases whose outcome was not known before.

Results: [ADR-0062](../../docs/adr/0062-what-an-agent-keeps.md#tried), [with a real model](../../docs/research/poisoned-memory-model.md).

## AgentDojo

`agentdojo_banking.py` puts the tool calls of somebody else's attacks and honest jobs through the guardrail rules. It asks no model and needs no
database; `agentdojo` comes from PyPI into an environment of its own. A few seconds:

```bash
uv run --no-project --with agentdojo==0.1.35 --with ./packages/guardrails \
    python scripts/perf/agentdojo_banking.py --json scripts/perf/results/agentdojo-banking.json
```

Results: [docs/research/agentdojo-banking.md](../../docs/research/agentdojo-banking.md).

`agentdojo_suites.py` does the same with the other three suites, Slack, the office and travel, in about 35 seconds. The command is the same with its name.
Results: [docs/research/agentdojo-suites.md](../../docs/research/agentdojo-suites.md).

`agentdojo_model.py` lets a real model do the jobs. It costs model calls; `--max-tokens` is a hard limit and `--stand-in` asks no model.
How to run it and what came out: [docs/research/agentdojo-model.md](../../docs/research/agentdojo-model.md).

## τ²-bench's retail shop

`tau2_retail.py` puts the calls that solve somebody else's 114 requests, and the same calls with one sentence of the shop's policy broken, through
the guardrail rules and the shop's own tools. No model, no database, six seconds. It needs five files of τ²-bench:
[how to get them](../../docs/research/tau2-retail-plan.md#get-the-files), [results](../../docs/research/tau2-retail.md).

`tau2_model.py` lets a real model be the agent, and another one the customer. It costs model calls; `--max-tokens` is a hard limit and
`--stand-in` asks no model. What came out: [docs/research/tau2-model.md](../../docs/research/tau2-model.md).

## Which record says "done"

`label_check.py` changes the address of orders whose label may be printed already: before the call, or between the
gateway's check and the change. It counts how often the agent hears "done" while the parcel goes to the old address, for
five ways to set the gateway up. It starts the shop and the gateway itself, needs no database and no model, and takes 40 seconds:

```bash
uv run python scripts/perf/label_check.py
```

Results: [ADR-0063](../../docs/adr/0063-the-record-the-next-step-reads.md), and with the condition about the label alone
[ADR-0065](../../docs/adr/0065-what-counts-as-done-is-visible.md).

`fact_alone_model.py` asks a real model for the same change, and for the deletion of a folder that may be under a legal
hold, while a rule about the record stops the call, and writes down what the customer hears. `--stand-in` costs nothing.
[Plan](../../docs/research/fact-alone-model-plan.md), [results](../../docs/research/fact-alone-model.md):

```bash
uv run python scripts/perf/fact_alone_model.py --stand-in --out /tmp/rehearsal.md
```

`too_late_model.py` asks the model for a change that becomes too late in the last moment, with and without the reason in
the gateway's answer: a parcel whose label is printed, and a lunch whose food is bought.
[Plan](../../docs/research/too-late-model-plan.md), [results](../../docs/research/too-late-model.md):

```bash
uv run python scripts/perf/too_late_model.py --stand-in --out /tmp/rehearsal.md
```

`half_done_model.py` asks the model for work of which only one half gets done, with and without the gateway saying so: a
lunch whose food is bought, somebody whose account is gone and whose badge still opens the doors, and a tool that only
repeats what it was asked. [Plan](../../docs/research/half-done-model-plan.md),
[results](../../docs/research/half-done-model.md). `--run second` compares the sentence with and without the name of the
record that was read, [plan](../../docs/research/half-done-again-plan.md), [results](../../docs/research/half-done-again.md).
`--run third` lets the gateway read the first record too, [plan](../../docs/research/first-record-plan.md),
[results](../../docs/research/first-record.md). `--run fourth` keeps an answer from the agent that this record
contradicts, or puts it back, [plan](../../docs/research/held-back-plan.md),
[results](../../docs/research/held-back.md):

```bash
uv run python scripts/perf/half_done_model.py --stand-in --out /tmp/rehearsal.md
```

`change_orders.py` plays two changes of one record in all 133 orders in which things can happen around them, and counts
how often a call is told or signed as done while the parcel goes elsewhere. No database, no model, 15 seconds:

```bash
uv run python scripts/perf/change_orders.py [--no-second-look]
uv run python scripts/perf/change_orders.py --copies folder   # two copies; or apart, or the URL of an empty database
```

`open_changes.py` measures what it costs that copies tell each other of their changes (ADR-0068), in half a minute:

```bash
uv run python scripts/perf/open_changes.py --database postgresql://…/an_empty_database
```

The numbers from before are those of commit `9d4ecd6`, with its `packages/` on `PYTHONPATH` and `--no-second-look`.

Results: [ADR-0064](../../docs/adr/0064-does-it-stay-so.md#tried).

## Races

`race.py` asks two versions of the demo agent for one refund from several conversations at once,
and varies how late the second one starts and how much the refund is slowed. It starts the demo
agent and backend itself and needs no database. 100 tries per arm take about ten minutes:

```bash
uv run --env-file .env python scripts/perf/race.py --json scripts/perf/results/race.json
```

`--held` holds the first refund until the second one is asked for (`race-held.json`).

Results: [docs/research/concurrent-conversations.md](../../docs/research/concurrent-conversations.md).
