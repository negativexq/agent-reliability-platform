# Plan: how real MCP servers name the thing a call is about

Written on 2026-12-31 and committed before any argument was sorted or counted. If the way of counting changes after it, the change is reported.

## Why

`objects` ([ADR-0073](../adr/0073-rules-belong-to-the-object.md)) lets a policy say once whose an object is. Each tool then says which argument names one, and that has to be **one argument with one id**: `orders.{id}.user_id`. We built this on our own demo and on a benchmark's shop. In both, an order has one id and nearly every tool calls it `order_id`.

Real servers may not be like that. GitHub's issue 12 is only an issue together with its owner and its repository. The question: **how much of what people really connect can `objects` say today?**

## Which servers

Tool schemas only, read from the source at a fixed commit. No server is installed or started.

| Server | Commit | What is read |
|---|---|---|
| [GitHub](https://github.com/github/github-mcp-server), official | `abadc77` (2026-12-23) | `pkg/github/__toolsnaps__`, one JSON file for each tool, 166 files |
| [Sentry](https://github.com/getsentry/sentry-mcp), official | `1932f23` (2026-12-30) | `packages/mcp-core/src/toolDefinitions.json`, 89 tools |
| [Notion](https://github.com/makenotion/notion-mcp-server), official | `9508ae7` (2026-12-18) | `scripts/notion-openapi.json`; the server makes one tool of each operation, 24 |
| [Jira and Confluence](https://github.com/sooperset/mcp-atlassian), by a community | `d9335e9` (2026-12-29) | `src/mcp_atlassian/servers/{jira,confluence}.py`, the signatures of the functions marked as tools, read as text |
| [Slack](https://github.com/modelcontextprotocol/servers-archived), the archived reference server | `9be4674` (2025-05-28) | `src/slack/index.ts`, 8 tools, copied by hand |

Chosen because their schemas can be read without running anything, and because they are about different things: code, errors, pages, tickets, messages. They are not a sample of all MCP servers, and no share found here is one of "MCP servers in general".

## How it is decided

**Which argument names which object is decided by hand**, argument by argument, from its name and description. By an AI assistant (Claude), not by the maintainers of these servers. The whole list goes into the report, so that anybody can disagree with a line of it.

- **An object** is one record that is there already and that somebody could be asked "whose is it?" about: a repository, an issue, a page, a channel, a user. A value, a filter, a page number, a text, or the name of something that is about to be made is not one.
- **How many arguments an object takes** is how many it needs so that the value means one record on that server. An issue number needs owner and repository. A page id that is unique on the server needs nothing else. A server that is set up for one organization, and so never asks for it, is taken as it is.
- **Two ways to say the same** (`issueId` or `issueUrl`) are two names, not two needed arguments. They are counted apart.

Each tool then falls into one of four groups:

| Group | |
|---|---|
| **one argument** | every object it names takes one argument |
| **several arguments** | at least one object it names takes more than one |
| **not to be seen** | it reads or changes records, and no argument says which: a search, a list of everything, the user of the session, or an argument that may hold any kind of thing |
| **no record** | documentation, a calculation, the server's own state |

## What is counted

1. For each object, under how many different argument names it goes, on each server.
2. How many tools name an object by several arguments.
3. How many tools fall into "not to be seen", by reason.
4. What follows for `objects` as it is: how many tools could be bound with `{id}`, how many could not.

The reading of the schemas is a script, `scripts/perf/mcp_objects.py`, with the list of decisions in it. It stops when an argument that looks like it names something (`id`, `key`, `number`, `slug`, `name`, `owner`, `repo`, `url`, `sha`, `ref` and the like) is in no list, so that nothing is left out without a word.

## What is known already

The names of the tools, and the arguments of about five of them, were seen while looking for the files. Nothing was counted.

## What is expected

- GitHub: most tools name an object by several arguments, nearly always `owner` and `repo`.
- Notion and Slack: one argument for most, except a Slack message, which is a channel and a time.
- Sentry: an organization goes with almost everything.
- The same object under two or three names on most servers.
- A tenth to a third of the tools do not show what they touch.

## What follows

If several arguments are common, `{id}` is too little, and the report has a proposal for it. **Nothing is built from it before it is decided.** If they are rare, that is the result, and `objects` stays as it is.
