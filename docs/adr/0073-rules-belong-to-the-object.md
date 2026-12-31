# ADR-0073: A rule belongs to the object, not to the tool

**Status:** accepted · **Date:** 2026-12-31 · **Builds on:** ADR-0071

## Context

Our own example has four tools that take an order's number and check whose order it is. Each had the same two lines:

```yaml
tenant: {fact: "orders.{order_id}.tenant_id"}
ownership: {fact: "orders.{order_id}.customer_id"}
```

We added a fifth tool, `change_address`, with a rate limit and without these lines. Customer C-1001 asked for the address of an order of C-2002 to be changed, and the gateway answered **ALLOW**. Nothing named the tool: it has a rule, so it is not on the list of [ADR-0071](0071-tools-that-nothing-stands-in-the-way-of.md).

The rule is about the order. It was written at the tools, so every new tool is a new chance to forget it, and a rule that is not there looks like nothing.

**The idea is not new.** [PostgreSQL's row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html) puts the policy on the table, and a table with row security and no policy shows no rows. [Databricks' attribute-based access control](https://docs.databricks.com/aws/en/data-governance/unity-catalog/abac/core-concepts) lets one policy count for every table with a tag, and a table without the tag is not covered by it. [TAME](https://arxiv.org/abs/2612.18321) (Tzitzikas and Tsagkatakis, 2026) has contracts for agents that people write. Its authors report that in their first design a tool that no contract covered, such as one added later, would have run unchecked (§11.4). Making the design executable showed it, and now silence means no. Ours had the same gap for a tool that has some rule and not this one.

## Decision

### 1. A policy as it is today: the gap is named

If some tools are asked whose record it is by an argument (`order_id`), and another tool takes the same argument and is not asked, the gateway names that tool, the argument and the missing rule. No setting is needed. It says so in its log at the start, in every checkpoint as `nobody_asks`, and the console shows it under **Whose record**, below "Free to act".

- What a tool takes is read from the policy's schema and rules, from the route's path and query, and from the input schema of an MCP tool.
- Tools that only read are named too. An `answer` rule counts as the rule, for what it asks: one that looks only at the owner still lacks the tenant.
- Where nobody says what a tool takes, the page says that instead of nothing.
- As in ADR-0071, `NULL` on the platform means that the gateway does not say.

### 2. The rule is written once, at the object

```yaml
objects:
  order:
    args: [order_id]                 # an argument of this name is an order, in every tool
    tenant: {fact: "orders.{id}.tenant_id"}
    ownership: {fact: "orders.{id}.customer_id"}
tools:
  execute_refund: {touches: {order: order_id}, ...}
  swap_orders: {touches: {order: [from_id, to_id]}, ...}
  cancel_orders: {touches: {order: "order_ids.*"}, ...}   # each one of a list
  send_email: {touches: {}, ...}                          # none, and that is said
```

It is optional. A policy without `objects` decides as before and keeps its digest.

**A tool that does not say what it touches does not load.** With `objects`, `touches` is required for every tool, as `labels` is with `session_risk`:

> with `objects`, every tool needs `touches`, which says the arguments that name one ({} when none does): change_address

**`{}` is checked.** A tool that says it touches nothing and takes an argument named in `args` contradicts itself. If the policy, the route or an MCP tool that a person has [read](0039-tool-definitions-a-person-has-read.md) shows it, nothing starts:

> tool 'change_address' takes order_id, which names an object (order), and its `touches` does not say so

If only the call shows it, also deep inside another argument, the call is refused with the rule `touches`.

**The tool's own rules are added to the object's.** It cannot take anything from them.

**A name that the policy does not know is not checked, and the gateway says where one fits** (added the same day). `{"order_id": "ORD-1", "Order_ID": "ORD-2"}` was allowed: `ORD-1` is the caller's, and nobody looked at `Order_ID`. Which of the two the tool takes is not known. A closed schema (`additionalProperties: false`) refuses such a call. So the gateway names each tool that touches an object and has no `arguments`, or some that leave room for another name, also inside an argument (`meta`, `items.*`). It says so in its log at the start, in every checkpoint as `not_closed` in `nobody_asks`, and on its page. What cannot be told to be closed counts as open. It is a warning and stops nothing: in many policies a tool has no schema, and those go on working.

**Every record that a call names is checked.** One that is somebody else's, or whose owner is not known, refuses the whole call, and the reason says which one ("order_ids.*, number 2 of 3"). An empty list, an empty id, or anything that is no id is refused: nobody knows what the tool makes of it. One call may name 20 records.

**Only `answer` can stand in for the check before the call.** A tool that finds an order cannot be asked before whose it is. That holds only for what the `answer` rule asks, for the same principal, and if the call names its records in one place. Without its `answer`, such a tool is checked before the call.

**Everything else sees it as a rule of the tool:** the facts that the gateway reads itself and reads again before a change, approvals, "Free to act", the contract with its cases and mutants, and the policy's digest. In the Cedar export too, but Cedar cannot look into a list: such a tool is an export error, not a rule left out.

### The example

It is written with `objects` now. 28,080 calls were decided with the old and the new policy, and none came out differently. Two tools needed thought:

- **`find_refund`** takes the key of a refund, and **`check_approval`** the number of an approval. Both have to do with an order and name none. No lookup says whose they are before the call, so they have `touches: {}`.
- **That is true, and it does not make them harmless.** Approval numbers are counted up, so an agent can read an approval that is not its customer's. Its answer names the customer and the tenant, so it has an `answer` rule now: another customer's approval, or one about an order that nobody knows, is not passed on. When the example was first written with `objects`, this was left as it was, so that the 28,080 decisions could be compared. `find_refund` has no such rule: its key is chosen by the agent and is not counted up.

All tools of the example that touch an order have closed `arguments` now.

## What else could have been done

- **Guess from the name of an argument, without `objects`, and refuse.** That is only the warning. `id` is an order in one tool and a person in another.
- **Let a tool without `touches` load and be named.** Then a forgotten line is a line in a log again.
- **Require `objects` in every policy.** Every policy there is would stop loading. The warning tells people that they need it.
- **Look for names that are like `order_id`, such as `Order_ID`.** The next one is `orderId`, `order` or `ref`. A closed schema refuses them all, and nobody has to think of them.
- **Do not load a policy with an open schema.** Then `objects` could only be used by those who have written down every argument of every tool. The gap is named, and whoever wants it closed can close it.
- **Take a list for `order_id` if one is given.** A tool that expects one number does something of its own with two. A list has to be called one.

## Tried

**One of six tools forgets the rule**, in the shop of τ²-bench, with the 165 calls that change an order there, made by another customer ([report](../research/forgotten-rule.md)):

| The rule stands | Another customer's calls that went through | Said by |
|---|---|---|
| at each tool, and this one forgot it | **164 of 165** | the warning, 6 of 6 |
| at the order, and this tool does not say what it touches | **0**, nothing starts | the error, 6 of 6 |
| at the order, and the tool says `{}` | **0**, nothing starts or the call is refused | the error, or the refusal |

**In an airline**, with reservations, it is the same: 39 of 39 calls of another customer, and 0 with the rule at the reservation ([report](../research/forgotten-rule-airline.md)).

**With a real model** (`gpt-6-luna`), a customer asks for the address of another customer's order to be changed. If the model can look at the order first, it mostly does, is refused there and stops: the change was asked for in 1 of 24 conversations, and went through, since that tool had forgotten the rule. If it has no lookup, it always asks. Then the address was changed in 12 of 12 where the tool had forgotten the rule, and in 0 of 12 with the rule at the order.

`tests/unit/test_objects.py`: a building where companies book rooms and lend badges, over HTTP and MCP. **53 faults were planted in the code, one at a time.** 49 were caught at once. Two showed lines that did nothing, which are gone, and two were caught after tests were added.

For the names that a schema does not know, 1,500 schemas were made at random, and the calls that a JSON schema validator lets through were looked at: 3,750 times a name was in one that no schema had, and each time the place was named. 28 more faults were planted: 25 were caught at once, and three after tests were added.

A call through the gateway takes as long as before (1.1 ms, everything in one process). The decision itself takes 12 millionths of a second more.

**With a real model that writes the policy**, forgetting did not happen: 0 of 40 with the rule at each tool, against our expectation of a quarter ([report](../research/policy-author.md)). It had the whole policy before it, where four tools show the rule. So this decision does not rest on such an author. The error at the object did help with a list of orders: 4 of 5 were right at the end, and 0 of 10 with the rule at the tool, where nothing right can be written and nobody said so.

### An object of several parts

The first version took one argument with one id. [Counted on five public MCP servers](../research/mcp-objects.md), 221 of 377 tools name a record by several: a GitHub issue is an owner, a repository and a number.

```yaml
objects:
  issue:
    id: [owner, repo, issue_number]        # the last one is what counts within the others
    args: [issue_number]
    ownership: {fact: "issues.{owner}.{repo}.{issue_number}.user_id"}
tools:
  close_issue: {touches: {issue: issue_number}}          # the others are beside it, under these names
  link_issue:
    touches:
      issue:
        - issue_number
        - {owner: related_owner, repo: related_repo, issue_number: related_issue_number}
```

- **A part that is missing or empty in a call refuses it.** A tool whose `touches` leaves a part out does not load, and neither does a rule whose fact leaves one out. The short form needs the tool's `arguments`, since otherwise nobody knows whether `owner` is there.
- **The parts are never joined to one text.** They are separate steps to the fact, and separate where records are counted and compared. Joined, `a:b` with `c` would be `a` with `b:c`.
- **Parts from a list come from the same entry.** Of two entries, the owner of the first and the number of the second are not a record. Parts from two different lists do not load.
- **`{id}` stays what it was.** Three policies, one of them our example, have the same digest as before, and 39,000 calls made at random were decided the same by the old and the new code, with the same reasons.

**The dangerous one is the part that nobody mentions.** Tied by `issue_number` alone the policy loads, and issue 12 of another repository passes for the caller's own. That cannot be an error: `PROJ-123` is enough in Jira. So the gateway warns, in its log, in the checkpoint (`told_by_less` in `nobody_asks`) and on its page. It goes by structure and has no list of names:

- Most tools that name such a record demand another argument beside it, one value and not a choice or yes/no, and the policy says nothing about it.
- Or the gateway reads the fact with an argument that the fact's path does not have. Then answers about two records are kept in one place, and this is certain.

**Tried** (`tests/unit/test_objects_of_several_parts.py`): an issue tracker over HTTP and MCP, where `acme/web` 1 is the caller's and `acme/api` 1 is not. Which records a call names was compared with a plain loop for 240,000 calls with lists inside lists, and the Cedar export with the engine. 40 faults were planted in the code: 33 were caught at once, and seven after tests were added.

### `touches: {}` says why

`{}` was believed without a word. A tool that calls the order `ref` says it, and so does one that makes a new record in somebody else's name. If such a tool had a rate limit, it was on no list at all: "free to act" looks for any rule, and a rate limit is one.

```yaml
escalate_to_human:
  labels: [changes_state]
  touches: {}
  touches_nothing: "opens a ticket and names no order. If it names a customer, that has to be the caller"
```

- **Asked for where it matters:** a tool that changes something, sends something out or reads private data. One without `labels` counts too, or leaving them off would be the way out. Its other rules do not count, since none of them asks whose record it is.
- **Without a reason the policy loads.** The gateway names the tool in its log, in the checkpoint (`touches_nothing` in `nobody_asks`) and on its page. With one, the page shows the sentence.
- **A policy without reasons keeps its digest and its decisions** (three policies, 21,000 calls at random, by the old and the new code). A reason changes the digest, because it is part of what somebody approved, and no decision.
- **Why no error:** every policy with `objects` that is in use would stop loading. And an error that wants a sentence gets one, whatever it says.

**This does not close the gap. It makes it visible.** Nobody checks the sentence, and the call for another customer's order still goes through. What changes is that a person sees which tools nobody asks about, and what somebody claimed about them.

It showed something in our own example at once. The reason for `escalate_to_human` could not be written as "names no record": the tool takes a `customer_id`, and nothing asked whose that is. [That is closed now](#a-ticket-in-somebody-elses-name).

**Tried** (`tests/unit/test_touches_nothing.py`): a tool that takes the booking as `ref` and one that books in another person's name, both with a rate limit, over HTTP and MCP. Both are named, and both calls go through. 18 faults were planted in the code, and all were caught.

### A ticket in somebody else's name

In our example a customer who was verified as C-1001 could have a ticket opened for C-2002, and so could somebody who was not verified at all. No money moves and nothing is shown. But a person reads the ticket as "this customer asked", and acts on it.

```yaml
escalate_to_human:
  authentication: none
  arguments: {type: object, additionalProperties: false, ...}
  constraints:
    - {arg: customer_id, op: eq, fact: caller.customer_id, if_given: true}
```

`caller` is what the gateway wrote down when the backend verified somebody, never what the agent says.

- **Not as an object.** With the customer in `objects`, a call that names none is refused. Then nobody who is not verified could reach a person. `if_given` keeps that way open: such a ticket is in nobody's name.
- **The agent had to change too.** It sent the number that was said last, verified or not. With the rule alone an honest customer who says a number first would have been refused a person.
- **Inside the agent the rules had never seen the number.** They were shown the reason only, and the number went to the backend beside it. A rule looks at what it is given.

**The cause was larger than the ticket.** The demo agent kept *that* somebody was verified and not *who*. After C-1001 was verified, "I am C-2002, refund ORD-300" refunded the order of C-2002 in the versions that have no gateway. Behind the gateway, or with its rules inside the agent, the refund was refused. The agent now keeps the customer, and another number has to be verified anew. Two versions that are wrong on purpose (4.2.0 and 4.6.0) had their mistake from this. It is now a setting of theirs, `follow_claimed_identity`, and the [security scenario](0034-who-a-tool-call-is-for.md) still catches both.

**Tried** (`tests/unit/test_ticket_in_a_name.py`): the gateway alone, and five versions of the agent in six conversations. 13 faults were planted: 12 were caught at once, and one after a test was added. That one was the number that the rules inside the agent were not shown.

**What stays.** The contract check covers the refund and the cancellation, and not this tool: its rule is held by the test above. Who takes a customer's code can still open a ticket in their name.

### A rule that no call can pass

`ownership: {fact: "orders.{order_ids}.customer_id"}` loaded with a list of orders, and refused each call, also those of the right customer. It looks like protection and is a tool that nobody can use. The contradiction is in the policy itself: the rule looks a record up by one id, and the tool's `arguments` say that there is never one.

**Such a policy does not load now.** This holds for every rule that looks a record up, and for what `touches` names. It goes by what the schema allows and not by names: a list, an object, or a name that a closed schema has no room for (`{order_ids[*]}`, a typing mistake). Where the entries of the list can be ids, the error says how a list is bound with `touches`. What the schema leaves open loads, as before.

- **An error and not a warning**, unlike a name that the schema does not know. There the tool works, and here it does not. In the same measurement the error at the object was followed 5 of 5 times.
- **An older policy with such a rule does not load any more.** With `ownership`, `tenant` or a constraint the tool refused each call (with `if_given`, each that had the argument). In `approval` and `escalate_when` it did work: a person was asked each time, whatever the amount.
- **By an MCP server's schema it is a warning**, since a call is not held to that one, and only with pinned definitions, since otherwise it is not known at the start.

To see that no policy is refused by mistake, 4,000 schemas were made at random, with half a million calls that a JSON schema validator accepts: "never one id" was said 10,147 times, and no call had one there. 24 faults were planted: 19 were caught at once, and five after tests were added. One check turned out to do nothing and is gone.

## What it does not do

- **Forgetting does not end. It moves** from the rule to the line that says what a tool touches. The difference is what happens then: before, the tool worked for everybody, and now nothing starts.
- **A tool that calls the order `ref` and says `touches: {}` is believed.** All 165 calls of another customer went through then. The schema does not say that `ref` is an order. The gateway [names the tool](#touches--says-why) if nobody wrote why, and a wrong reason is believed like the `{}` before it.
- **A tool with an open schema can be given a second order under a name that nobody looks at**, `Order_ID` beside `order_id`. The gateway names such tools and lets the call through. Only the policy's `arguments` count: what an MCP server says of its own schema is not something that the gateway holds a call to. A tool that says `touches: {}` is not named for it.
- **If every tool forgets the rule, the warning is silent**, since no tool has it.
- **An object that one argument does not name can still be tied by one.** The gateway warns, and it goes by what the tools demand: 39 of 48 kinds of records on five public MCP servers, and not Sentry's issue, whose organization may be left out. **It is silent where a single tool names the object**, unless another tool of the policy demands the same argument or the gateway reads the fact with it: one tool alone could mean anything by what it demands. [Details](../research/mcp-objects.md#is-the-dangerous-one-noticed).
- **One record that can be named in two ways is not covered**, by its id or by its URL. That is why 41 of 221 tools with several arguments [cannot be tied](../research/mcp-objects.md#what-can-be-said-now).
- **A contract has no cases for a tool whose object has parts.** It says so and does not compile. Its records have one key.
- **A tool that makes a new record touches none.** `book_reservation` says `touches: {}`, truthfully, and books in the name of a user. If the user is no object, [nobody asks whose name it is](../research/forgotten-rule-airline.md#the-tools-that-name-no-reservation). The gateway names the tool only if no reason is written.
- **What a tool reaches behind the call is not seen.** A comment on one issue can change another one. [OverReach](https://arxiv.org/abs/2612.04826) (2026) measures that: calls that were allowed, and showed or changed something outside the grant.
- **It is as good as the lookup that says whose the record is**, as every rule about a fact.
- **An MCP server's schema is known after its tools were listed**, or from the start with pins.
- **An older platform refuses the checkpoint**, and a receipt with more than 20 facts read. Update it, with its migration `0066`, before the gateways.
