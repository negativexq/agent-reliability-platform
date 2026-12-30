# ADR-0071: Which tools the agent may call as it likes is visible

**Status:** accepted · **Date:** 2026-12-30 · **Builds on:** ADR-0034, ADR-0065

## Context

The gateway can ask a person, limit how often a tool is called, and refuse a call for what it would do. All of that has to be written into the policy for each tool. Where somebody forgets it, the policy loads, the page is green, and the agent can remove every person of the directory one after the other. Nothing says so.

That is what goes wrong most often elsewhere. Of 15 published cases that we read in December 2026, most of them press reports or the account of one side, 6 were, by our count, a destructive action with nothing in its way. In the [best known one](https://zenity.io/blog/ai-agent-database-deletion-pocketos) an agent deleted a production database with one call. It had found a token and went to the provider directly, so a gateway would not have been asked: that is [another question](0045-no-way-around-the-gateway.md). But what is behind the gateway can be open in the same way.

## Decision

**The gateway names the tools that change something and have no rule about what a call does or how often it is made, and no approval.** In its log at the start, and in every checkpoint as `no_rule`. The console shows them on the gateway's page, under **Free to act**.

| It counts as a rule | It does not |
|---|---|
| `constraints`, `escalate_when`, `ownership`, `tenant` | `authentication`, `subject`, `scopes`: they say who may call |
| `rate_limit`, and a total that counts the tool | `arguments`: the form of a call. A number that is too high belongs in a constraint |
| `approval`, also one that asks only for some calls | `idempotency`: it stops the same call, not a wrong one |
| | `session_risk`: it goes by what the session has read before |

**Whether a tool changes something is not guessed from its name.** The policy's `labels` say it, and of a route its method. An MCP server can say it too, with `readOnlyHint` and `destructiveHint`, and that is used in one direction only:

- **The server says that its tool changes something**, and the policy has no labels for it: it is on the list.
- **The policy says that the tool changes nothing, and the server says that it does:** it is named in a line of its own, also when it has a rule. Whether facts are read again before the call, what the session may still do and what counts as done all go by the label, so it has to be put right.
- **The server says that its tool only reads:** that takes nothing off the list. The protocol itself says not to trust these hints from a server that is not trusted.
- **The server says nothing.** By the protocol's default its tool is then destructive. That is no word of the server's, and the page says that the policy does not say it.

As in ADR-0065, an empty list is sent too, `NULL` on the platform means that the gateway does not say, and it is no finding: nothing has happened.

## What else could have been done

- **Refuse such a tool, or ask a person for it.** An agent that writes notes needs no approval for each of them. The operator knows which tools these are, and the gateway does not.
- **Go by words like "delete" in the name.** `purge`, `archive` and `sync` would be missed, and `delete_draft` would be named.
- **Count a schema that narrows a value as a rule.** `maxLength` is in nearly every schema, and would take a tool off the list that removes whoever it is told to.
- **A way to say "this is meant".** Then the list could be emptied without a rule. It would be one more setting, and can be added when somebody asks for it.
- **A release rule**, as `require_work_shown`. Not until it is known how long the list is where people use it.

## Tried

`tests/unit/test_gateway_no_rule.py`, an office that removes people and a shop, over HTTP and MCP. What is said is held against what the gateway does: each tool that is named without a rule let 30 of 30 removals through, and each kind of rule stopped at least one call. The MCP server says each combination of the two hints, says something else on the next day, or is away.

**31 faults were planted in the code, one at a time.** 28 were caught at once, and the other three after tests were added.

**In our own example it found something.** The gateway of the customer service agent has five tools that change something. Two of them, `send_email` and `escalate_to_human`, have no rule. Mail is stopped only after the session has read private data and text from outside.

## What it does not do

- **It says that there is a rule, not that it is a good one.** A limit of 100,000 calls takes a tool off the list, and so does an approval for a case that never comes.
- **What a tool does behind one call is not seen.** One call can delete one folder or all of them.
- **It knows only the tools behind the gateway.** What an agent reaches with a token of its own is not on it.
- **Without [pins](0039-tool-definitions-a-person-has-read.md) the server's word is known only after an agent has listed the tools**, and is on the page with the next checkpoint after that.
- **An older platform refuses the checkpoint.** Update it, with its migration `0065`, before the gateways.
