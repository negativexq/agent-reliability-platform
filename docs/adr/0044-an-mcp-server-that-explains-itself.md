# ADR-0044: An MCP server that explains itself

**Status:** accepted, built 2026-12-24 · **Date:** 2026-12-24 · **Extends:** ADR-0032

## Context

Most people will use this platform from a coding agent and not from the console. The MCP server had 25 tools, each good
at one thing, and three weaknesses that only show when somebody else uses it:

- **No parameter had a description.** All 67 were explained in the tool's text, if at all. Clients and models look for
  it in the schema.
- **Nothing said how a job is done.** To turn a finding into a test takes six tools in the right order, and a few things
  no tool can say: that a fixture must not hold a real customer, that a run costs money, that a person closes a finding.
- **The way ended before the goal.** A scenario could be saved and not be put into a suite, so nothing ever ran it. Runs
  and releases could be read by id, and nothing listed them. Gateways were not there at all.

What others do, looked at on 2026-12-24:

| | Tools | Skills | Limits what a client gets |
|---|---|---|---|
| [Langfuse](https://langfuse.com/docs/api-and-data-platform/features/mcp-server) | read and write | two, through the server | toolsets in the URL; rights by the key |
| [Datadog](https://docs.datadoghq.com/mcp_server/setup/) | by product | in a plugin | toolsets in the URL |
| [Arize AX](https://arize.com/docs/api-clients/mcp/tool-catalog) | 45, read only | not stated | nothing to limit |
| [Sentry](https://mcp.sentry.dev/) | not listed there | not stated | the URL names the project; OAuth |

[Anthropic's advice on tools](https://www.anthropic.com/engineering/writing-tools-for-agents) is a few tools for the work
that matters, parameters explained as to a new colleague, answers that fit into the context, and errors that say what to do.
The [MCP skills extension](https://modelcontextprotocol.io/extensions/skills/overview) became final in 2026: a server can
serve `SKILL.md` files, and Claude Code loads them from version 2.1.331 on.

## Decision

- **One skill per job, not per tool.** What a tool does belongs into its description, where every client shows it. A skill
  says which tools, in which order, what to ask a person, and what not to do. There are four: `investigate-finding`,
  `fix-blocked-release`, `write-scenario`, `connect-agent`.
- **The server serves them** (`skills/list`, `skills/get`, files at `skill://agentreliability/…`). Nobody copies a file, and
  the skills always fit the tools of the same version. The tool `guide` gives the same texts to clients that do not know the
  extension.
- **Skills are part of the program.** They come without the agent-data markers, because a model is meant to follow them. So
  nothing that a user, an agent or a workspace member wrote may get into them. A workspace cannot add its own.
- **The loop closes.** `add_to_suite`, `list_runs`, `list_releases`, `get_suite`, `get_scenario`, `get_gateway` and
  `list_receipts` are new.
- **A gate is previewed and not asked.** `preview_gate` says what the gate would decide for some runs. It stores and signs
  nothing. A release is still made in the pipeline or by a person: its decision is signed, and an agent that chose the
  policy and the runs itself would get a signature for its own choice.
- **An agent can add tests, not take them out.** Adding has a route of its own that an MCP key may use. The one that
  replaces a suite's scenarios refuses it, whatever tool is in front.
- **Answers fit.** They stay under 32 KiB, about 10,000 tokens, where Claude Code
  [starts to warn](https://code.claude.com/docs/en/mcp). Long traces and conversations come in parts. Any other answer that
  would be longer loses rows at its end and says how many, in `cut_short`. A single long text stays whole. See [What an answer costs](#what-an-answer-costs).
- **The console hands out the command** when an MCP key is made, with the address and the key in it.

## Alternatives

- **A skill for each tool.** 34 texts that repeat the descriptions, of which a model reads the wrong one.
- **Skills as files to copy, or a plugin.** Works for one client, and the copy is old after the next update.
- **MCP prompts.** A person has to choose them. A skill is found by what the person asks for.
- **Toolsets in the URL.** Useful with a hundred tools. Clients with tool search load only what they need, and ours is split
  where it matters: reading and writing.
- **Structured answers.** Then a client may show the model the data without the markers that say it is not to be obeyed.
- **Creating releases, approving, deploying, registering agents and gateways, making keys.** Left out. An agent that reads
  what strangers wrote should not decide these.

## Consequences

- A client loads 34 tool definitions (about 25,000 characters) unless it searches tools.
- Claude Code does not load skills from servers in `claude -p`, in the Agent SDK or in GitHub Actions
  ([docs](https://code.claude.com/docs/en/skills)). There, `guide` is what remains.
- `mcp:write` keys made before can use `add_to_suite` after the update.
- Sign-in is still by key. OAuth, as Sentry and Datadog have it, needs an authorization server.
- Tried with a real server: Claude Code 2.1.357 connects with the console's command, and the official Python client goes from
  the guide to a saved scenario in a suite over protocol 2026-07-28.

## Does a model pick the right skill?

Asked in Claude Code 2.1.357 with Claude Sonnet 5.6, a fresh session for each question, on 2026-12-24. No question names a
skill, and two are in Turkish.

| Question about | Asked for |
|---|---|
| what went wrong in INC-1 | `investigate-finding` |
| a critical finding in production (Turkish) | `investigate-finding` |
| why 2.0.0 was blocked (Turkish) | `fix-blocked-release` |
| a test that no refund goes out without an approval | `write-scenario` |
| getting a Python support bot onto the platform | `connect-agent` |
| which agents are registered | no skill, `list_agents` |
| the last evaluation runs | no skill, `list_runs` |

Seven of seven, each asked once, so this shows that it works and not how often. Every session was stopped where Claude Code
asks whether the skill may be used. So how well a model follows the text of a skill was not tried.

In `claude -p`, without skills, the model explained the blocked release correctly from the tools alone. It did not call
`guide`. It also noticed that `explain_gate` accounted for 11 of 12 critical failures: the tool showed five failure groups
and did not say that there were more. Now it counts what it leaves out.

## What an answer costs

An answer stays in the context and is read again with every later call. Measured on the same data before and after, in
characters:

| | Before | After |
|---|---|---|
| Definitions of the 34 tools | 29,811 | 24,722 (-17%) |
| `search_traces`, 20 rows | 11,157 | 6,654 (-40%) |
| `list_evaluators` | 12,637 | 8,941 (-29%) |
| `get_trace`, 6 steps | 3,933 | 2,925 (-26%) |
| `explain_gate` | 6,361 | 5,457 (-14%, with the groups it used to hide) |
| 22 calls together | 73,902 | 56,651 (-23%) |

- **Fewer calls, before shorter answers.** The model that explained the blocked release above needed 7 turns and 179,423
  tokens, most of them its own context read again in every turn. It called `explain_gate`, `compare_versions` and `get_trace`.
  `explain_gate` now brings what it took from the other two: one critical failure as an example (the tools the agent called
  in order, the checks that failed, the step they point at) and the configuration that changed since the baseline. That is one
  answer of 6,696 characters where three had 11,694, in 65 ms. If the trace is gone or the runs cannot be compared, the
  answer comes without it.

  The same question, asked again with the same model and settings after all the changes in this section:

  | | Before | After |
  |---|---|---|
  | Turns | 7 | 4 |
  | Tokens, all turns, cached ones included | 179,423 | 111,372 (-38%) |
  | Calls to this server | 3 | 2 |

  Both answers were right. The model still opened the example's trace, with the messages, to look for the prompt. Asked once
  each, and the first run also spent a turn on looking for source code, so the size of the difference is not exact.
- **A line for each row, and no indent.** Indenting every level was up to a third of an answer.
- **No empty fields of our own.** Empty values in recorded data stay. A refund whose `approval_id` is null is the finding.
- **What repeats is said once.** The address of a list's rows, the notice, the scenarios of a suite after adding one to it.
- **Nothing grows with the data without an end.** A failure group names 10 scenarios and an incident shows its last 50
  events, each with the number left out.
- **Still JSON.** TOON takes up to 18% fewer tokens, but an [independent study](https://arxiv.org/html/2605.29676) saw it cost about
  nine points of accuracy with agents that call tools. Leaving out fields saves more than a new format does.
- **No `response_format` parameter.** [Anthropic suggests](https://www.anthropic.com/engineering/writing-tools-for-agents) a
  short and a long form of an answer. Here the lists are the short form and the `get_` tools the long one.
