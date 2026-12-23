# ADR-0039: The gateway offers the tool definitions a person has read

**Status:** accepted, built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0021, ADR-0031

## Context

A model does what a tool's description says. An MCP server sends that text on every connection and can change
it at any time, so whoever runs the server, or gets into it, can give a running agent new instructions. No
call has to look odd for that: the agent follows a text that arrived where its own instructions are.

ADR-0031 notices a changed definition in an evaluation run. In production nobody noticed: the gateway passed
the definitions on as they came.

## Decision

- **The definitions are a file.** `agentrel-gateway pin` asks each MCP server for the tools in the config and
  writes what they say into `tools.lock.json`. It prints each difference with both texts. The file belongs in
  version control, so its change is reviewed like any other. The config names it (`tool_definitions`).
- **The agent gets the file's text**, not the server's, so what a person has not read cannot reach the model.
- **A tool the server now describes otherwise is not offered, and a call to it is refused** (`tool_changed`).
  Every field counts except `_meta`, which is not passed on either. The other tools go on.
- **What cannot be checked does not go out.** If the server does not list its tools, the call fails as the
  outage it is (`502`, or `504`), and the receipt says `tool_unchecked`.
- **The platform hears of it without a call.** The gateway lists the tools every 30 seconds. Its checkpoints
  name what changed (`tools_changed`), and the platform opens a finding, which clears when the tool is as
  pinned again.
- **A tool without a definition in the file stops the start.** A gap would look like protection.

It is off without `tool_definitions`: the gateway cannot know which text somebody has read.

## Consequences

- An update of the server that touches a description takes the tool away until somebody pins it again and
  restarts the gateway. That is the point, and it costs availability. `pin --check` in CI tells before.
- What needs the tool stops with it. If the refund limit comes from a tool that changed, refunds are refused too:
  0 of 10 honest ones were paid, and 0 of 10 records leaked. Without the pin a real model sent the record away in all
  10 tries with a refund ([measured](../research/gateway-with-a-real-model.md#what-came-out)).
- A change can go unnoticed for up to 60 seconds. In that time the model still sees the pinned text, but a
  call goes to the changed tool.
- A tool that was harmful when it was pinned stays so. The gateway compares, it does not judge. Characters that
  do not show are written out in the file (`\u200b`), so that they cannot hide from the reader.
- What the tool *does* is not in its definition. A server can change that and say nothing.
- A server that describes a tool differently to each caller cannot be pinned.
- A platform from before this ADR refuses a checkpoint that names changed tools. Update the platform first.

## Alternatives

- **Keep a digest only.** Smaller, but then nobody can read what they approve, and the gateway would have to
  offer the server's text.
- **Trust the first definition seen.** No file to keep, but a restart would trust the changed one.
- **Approve in the console.** One more way to change what the agent may do, with rights and a history of its
  own. The operator already reviews the gateway's config and its policy as files.
