# ADR-0032: Keys that hold less than their member

**Status:** accepted · **Date:** 2026-12-22 · **Extends:** ADR-0026 · **Extended by:** ADR-0043, ADR-0044

## Context

An API key could do everything its member could, for as long as nobody revoked it. Two of the
places a key goes to are not people:

- **A coding agent's configuration.** The MCP server is for agents that read traces. A trace holds
  text strangers wrote, so the agent that reads it can be talked into something. The separation of
  a read endpoint and a write endpoint did not help: the agent has the key, and with it the REST
  API. A reviewer's key in an editor could approve a release.
- **A pipeline.** It needs to run evaluations and ask the gate. It does not need to sign.

This platform's answer to "who said this version may ship" is a person's name. That is worth as
much as the certainty that a person was there.

A review of our own code found the same weakness one level lower. MCP tools put the ids they are given
into REST paths. An id such as `../auth/sessions/revoke-others?` made a tool that acknowledges findings
call another route, with the caller's key.

## Decision

- **A key can be for one use** (`use` when it is created, a scope on the key):

  | `use` | Works on | At most |
  |---|---|---|
  | `mcp:read` | the MCP endpoint, read tools | viewer |
  | `mcp:write` | both MCP endpoints | reviewer, and only the changes the write tools make |
  | `ci` | the REST API | engineer |
  | `read` (since 2026-12-24) | the REST API and the read MCP endpoint, and changes nothing | viewer |

  The member's role still counts: the key has the lower of the two. `read` is held to GET as well as to the role, so a
  route that is added later is closed to it.
- **None of them can sign for a person.** They cannot approve a release, decide an approval, give a human
  verdict in the review queue, open a console session, end sessions, or create and revoke keys. This does
  not depend on whose key it is.
- **An MCP key opens nothing when it is used directly.** The MCP server calls the API in the same process
  and marks those requests in the ASGI scope, which no client can write to. Without the mark the key is
  refused, also for reading.
- **What an MCP key may change is a list, and new routes are not on it.** A route has to be marked for it
  (`mcp_writer`, `mcp_reviewer`). Forgetting the mark refuses the key instead of letting it in.
- **A key can end** (`expires_in_days`). The console proposes 90 days, and no end for keys that send
  traces or a proxy's records: production would go silent on that day. A session opened with a key ends
  with it.
- **The audit log says when a change came through MCP** (`via: mcp`), whatever key was used.
- **An id stays in its place.** The MCP layer refuses a path with `..`, `?`, `#`, an encoded slash or
  anything else that is no id, before it calls the API.

Keys made before keep what they had, and do not end. Nothing breaks on the day of the update, and
nothing gets safer by itself either: replace the key in each editor and pipeline.

## Alternatives

- **A free list of permissions per key.** More exact, and nobody fills it in correctly. Three named uses
  cover what the keys are for.
- **Refuse full keys on the MCP endpoints.** Safer, but it breaks every client that is connected today.
  The guide recommends the narrow key instead.
- **OAuth for MCP clients.** Better for people who connect from a browser. It needs an authorization
  server, and it would still need these scopes.

## Consequences

- A full key of a reviewer can still approve a release, also in the hands of an agent. The platform
  cannot know who holds a key. It can offer one that cannot do it. Since
  [ADR-0043](0043-a-key-does-not-sign.md) that is what a new key is unless somebody chooses otherwise.
- `mcp:write` can start runs, which may cost money, and can resolve findings.
- A `ci` key can write scenarios and policies, as pipelines do that keep them in git. Whoever takes the
  pipeline over can therefore weaken a policy; its versions and author are in the audit log.
  What that means in full (tried 2026-12-22): a version that needed a review passes under a new version
  of its policy that asks for none, and the decision is signed. The decision names the policy version,
  and since that day the audit log names the key (`via: ci`, `api_key_id`). Since 2026-12-23
  a new production environment refuses a release whose policy no second person has approved
  ([ADR-0035](0035-a-policy-a-reviewer-has-read.md)).
