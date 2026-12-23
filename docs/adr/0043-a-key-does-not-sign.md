# ADR-0043: A key does not sign, unless it was made to

**Status:** accepted, built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0032

## Context

[ADR-0032](0032-keys-that-hold-less-than-their-member.md) gave coding agents and pipelines keys that cannot approve a
release. Every other key still could, and three things made that worse than it sounds.

- **Nobody chose it.** A key made without saying what it is for was a full one. Scripts, services and agents that call
  the API have no use of their own in ADR-0032, so they got full keys. An agent with a reviewer's key could approve
  its own version.
- **An admin could make a full key in another member's name.** The rule that a second person has to agree compares
  names, so one person could be both.
- **Some doors were not marked.** Deciding an approval, settling a disputed verdict, inviting members, registering a gateway
  and changing what an environment asks for looked at the role only. No key could use that while the narrow keys were
  engineers at most. An invite is as good as a signature: it makes a new person who can sign.

Keys can end since ADR-0032, and nobody was told before one did. A pipeline then stops on a day nobody remembers, and
the quick repair is a key that never ends.

## Decision

- **What is made by default cannot sign.** A new use, `api`, has its member's whole role except what a person signs
  for. A key made without a choice is this one.
- **A full key has to be asked for** (`use: full`, "Everything, signing included" in the console), and only its member can
  make it. The console says what it means before and marks it in the list after.
- **What a person signs for is one list in the code** (`person=True` on the route): approving or withdrawing a release,
  approving a policy or tests, deciding an approval, giving or settling a verdict, opening the console. And what decides
  *who* can: members, invites, keys, gateways and their signing keys, what an environment asks for. A test fails when a new
  route for reviewers or admins is on neither list.
- **A key says that it ends.** Two weeks before, or in the last quarter of a shorter life:
  - the console shows it in the bell and in the list, to its member and to admins, until a week after the end;
  - every answer to the key carries `X-AgentRel-Key-Ends`, and the CLI writes a warning to stderr, so it is in the
    pipeline's log;
  - alert rules can send `key.ending` to a channel, once early and once on the last day. Signing keys of gateways that
    have an end are in it too.

## Consequences

- **A script that makes a key and then approves with it stops working.** It has to say `use: full`. Keys that exist keep what
  they could do: nothing breaks on the day of the update, and nothing gets safer by itself. The list shows which ones
  can sign.
- The keys the seed script makes (`agentrel_api.seed`, on the server) are full unless `--use` says otherwise.
  They are how the first people get in.
- `agentrel release review`, `policy approve` and `test approve` need a full key. The console does not need any key.
- A full key in an agent's hands is still a person to the platform. It cannot know who holds a key.
- An `api` key of an admin can still change model providers, alert rules and retention, and delete traces. That is its role.
- Nothing is sent to a channel until a rule names `key.ending`. The bell and the header need no setup.

## Alternatives

- **Take signing away from every key.** Then the CLI cannot approve, and people who work in a terminal would need a
  session there. Worth it once there is a sign-in for the CLI.
- **Narrow the existing keys in a migration.** Safer, and it would stop approvals in installations nobody asked.
- **A free list of permissions per key.** Still what ADR-0032 says: nobody fills it in correctly.
- **An e-mail to the member.** Many installations have no mail relay, and the member may be a service account.
