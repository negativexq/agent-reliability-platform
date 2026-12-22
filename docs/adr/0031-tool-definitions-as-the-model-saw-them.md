# ADR-0031: Tool definitions as the model saw them

**Status:** accepted · **Date:** 2026-12-22 · **Extends:** ADR-0030

## Context

An evaluation run stands for an agent version. The version pins the prompt, the model and the code.
It does not pin the descriptions of the agent's tools when these come from somewhere else. An MCP
server hands them out on every connection, and whoever runs the server can change them. The model
reads a description before it decides anything, so a changed one is a changed instruction.

The platform had two checks near this, and neither sees it:

- ASI04 compares the *names* of the tools used with those declared in `tool_schemas`.
- The release page compares the `tool_schemas` of two versions. That is what someone declared, not
  what was offered, and it is the same for every run of a version.

## Decision

- **The model proxy looks.** Every definition the model gets passes through it (ADR-0030). It gives
  each one a digest of three parts: description, parameters, everything else. The digest of a request's
  set goes with its record.
- **Order and layout are no change.** Tools and fields are sorted first. Left out are `cache_control`,
  credentials for a hosted server, and the random part of a planted secret.
- **The text is kept, once.** A reviewer has to read what changed. A set is sent before the first
  request that refers to it, masked and cut to 4,000 characters of description and 8,000 of
  parameters. The digests cover all of it. This is the one text the proxy reports: prompts and answers
  still stay between agent and provider.
- **One name with two definitions under one version fails** (`tool_definitions_stable`, asked for with
  `security.require_stable_tool_definitions`). It looks at every run of the version, not only at the
  release's. A new version starts clean.
- **A difference from the baseline version does not fail.** Versions exist to change things. The
  release page shows the text before and after, and the rule's reason names the tools.
- **What was not seen is not stable.** No proxy: MISSING_EVIDENCE. An incomplete record, a call without
  `traceparent`, tools that could not be read, or a server whose tools the provider fetches itself
  (`type: mcp`): INCONCLUSIVE.

## Consequences

- A changed description holds the release, although every scenario may have passed.
- A development run with other definitions marks the version for good. Register a new one.
- A description that differs per user or per call (today's date in it, for example) fails. That is on
  purpose: such a version is not one thing. Put the changing part in the prompt.
- Two sub-agents with different tools under one name look like a change. Give them different names.
- A tool offered only in some calls is no change.
- A poisoned description that was there from the first run is not found. The rule says *changed*, not
  *harmful*. That is what the reviewer and the security scenarios are for.

## Alternatives

- **Ask the MCP server for its tools and compare.** The platform would need access to every server,
  and would see what the server tells the platform, not the agent.
- **Let the agent report its tools.** That is the agent's own account, which ADR-0030 set out to replace.
- **Compare with the declared `tool_schemas`.** It is free-form, often only names, and would fail every
  agent that has not copied its tools into it.
- **Judge the text of descriptions.** A pattern list or a model would find some poisoned ones and miss
  others. A digest misses no change.
