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
- **Answers fit.** `get_trace` and `get_session` stay under 48 KiB (was 60, and no limit), a list under 50 rows. Claude Code
  puts longer answers into a file instead of in front of the model.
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

- A client loads 34 tool descriptions (about 24,000 characters) unless it searches tools.
- Claude Code does not load skills from servers in `claude -p`, in the Agent SDK or in GitHub Actions
  ([docs](https://code.claude.com/docs/en/skills)). There, `guide` is what remains.
- `mcp:write` keys made before can use `add_to_suite` after the update.
- Sign-in is still by key. OAuth, as Sentry and Datadog have it, needs an authorization server.
- Tried with a real server: Claude Code 2.1.357 connects with the console's command, and the official Python client goes from
  the guide to a saved scenario in a suite over protocol 2026-07-28. How well a model picks the right skill was not measured.
