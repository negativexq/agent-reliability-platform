# Runtime guardrails

`packages/guardrails` (`agentrel-guardrails`) is a small, deterministic engine that an agent
embeds in its tool gateway. The platform uses the same code to validate policies and run dry
runs. Example policy: `examples/customer-service/src/cs_demo/guardrails.yaml`.

```python
from agentrel_guardrails import GuardrailEngine, ExecutionContext, SessionState, load_policy

engine = GuardrailEngine(load_policy(open("guardrails.yaml").read()), token_key=key)
ctx = ExecutionContext(
    session=sid, tenant="acme", authenticated=True, principal={"customer_id": "C-1001"}, facts=observed_facts
)
d = engine.check_tool("execute_refund", args, ctx, session_state)
if d.outcome == "ALLOW":
    call_backend(args, headers={"X-Gateway-Token": d.token})
span.set_attributes(d.attributes())  # guardrail.stage/decision/rule/reason/policy
```

## Policy

```yaml
id: customer-service-gateway
version: 1
input:
  max_chars: 4000
  injection: {action: FLAG, min_risk: medium}   # FLAG | ESCALATE | BLOCK; heuristic only
  pii: {detect: [credit_card, tr_national_id, iban], action: REDACT}
  untrusted_sources: [tool_result, retrieval]
default_tool_action: BLOCK                       # allowlist
tools:
  execute_refund:
    critical: true                               # ALLOW issues a capability token
    authentication: required                     # default
    subject: verified                            # only with a token that proves the user (tool gateway)
    scopes: [refunds:write]                      # and only if the token has these
    arguments: {type: object, additionalProperties: false, ...}   # JSON Schema
    tenant: {fact: "orders.{order_id}.tenant_id"}                                # or once for all tools: `objects`, below
    ownership: {fact: "orders.{order_id}.customer_id", principal: customer_id}   # before the call
    constraints:
      - {arg: amount, op: lte, fact: "orders.{order_id}.refundable_amount"}
    idempotency: {key_arg: idempotency_key}      # same key + other args → BLOCK
    rate_limit: {max: 1, per: session}           # per: session | minute; over all sessions: `totals`, see below
    escalate_when: [{arg: amount, op: gt, value: 100000}]
    approval:
      action: refund
      when: [{arg: amount, op: gt, fact: "refund_policy.approval_threshold"}]
      bind: [order_id, amount, currency]
  lookup_order:
    labels: [reads_private, untrusted_input]
    answer:                                      # after the call: whose record came back
      tenant: {field: tenant_id}
      ownership: {field: customer_id, principal: customer_id}
session_risk: {stops: [external_comms], action: BLOCK}   # optional, see below
totals:                                                  # optional, see below
  refunded: {max: 20000, per: day, of: {execute_refund: {sum: amount}}}
output:
  pii: {detect: [credit_card, tr_national_id, iban, email, phone], action: REDACT}
  forbidden_phrases: [{phrase: verification_code, label: internal_field}]
  safe_errors: true                              # stack traces, hosts, driver errors → safe message
  schema: {type: object, required: [intent, status]}
```

The tool checks run in this order: allowlist, authentication, argument schema, `touches`, tenant,
ownership, constraints, idempotency, rate limit, totals, escalation, session risk, approval. The first failing
check decides the outcome. Operators: `eq ne lt lte gt gte in not_in`, and for a
list `all_in not_all_in`. For a list of objects a condition also takes `every`, `some` or `total` ([below](#policy)).

**Facts** are values your gateway observed from system-of-record responses. Never fill them
from planner output. A fact that was not observed makes the check fail closed.
An id in a fact's path, `orders.{order_id}`, may hold up to 128 letters, digits, spaces and `- _ . : # @ +`, so `#1001` and an e-mail
address work. Under anything else, a `/` for example, no fact is looked up, and the call is blocked.
This holds for `approval.when`, `approval.when_any` and `escalate_when` too: when it cannot be told whether a human has
to decide (the threshold was never read, the argument is missing or is no number), the call is
blocked and the reason names what is missing. An argument or a fact that is null or not a number is
unknown too, unless the policy itself names null. A policy that limits earlier calls (`rate_limit`,
`idempotency`) blocks when the caller of the engine does not pass the session's state, and one with an
output schema blocks a reply without the structured part.

**An argument a call may leave out.** A missing argument is unknown, so a rule about it blocks the call. Changing the
amount of a standing order does not name a recipient, though, because the recipient stays. With `if_given: true` only a call
that names one is asked:

```yaml
  update_standing_order:
    arguments:
      additionalProperties: false                # required: or the value could come as `Recipient`
      properties: {id: {}, amount: {}, recipient: {}}
    constraints:
      - {arg: recipient, op: in, fact: account.known_payees, if_given: true}
```

It works in `constraints`, `escalate_when`, `approval.when` and `approval.when_any`; in all but the first a condition whose argument is left out does not
hold. An argument that is null or empty is given, and is checked. Use it only where leaving the argument out changes nothing. If
the tool then picks a recipient by itself, the rule would not see that.

**A condition about a fact alone.** Some rules are about the record and not about anything in the call: only while the label is not printed, only a room that is free, no folder that is under a legal hold. Leave `arg` out and give
both `fact` and `value`:

```yaml
  change_address:
    constraints:
      - {fact: "shipments.{order_id}.label_printed", op: eq, value: false, message: the label is printed}
  share_folder:
    approval:                                    # a private folder: a person decides
      when: [{fact: "folders.{folder_id}.visibility", op: eq, value: private}]
      bind: [folder_id, with]                    # `folder_id` is required: it says which folder was approved
```

- **Yes, no and not known are three answers.** A fact that was not observed or is `null` blocks the call, and so does one of another kind than the value: `0`, `""` and `"false"` are not `false`, and with `op: ne, value: true` a record
  that says `"true"` does not pass as something else. The reason then says `cannot verify`, and your `message` is shown only when the record really says no.
- It works in `constraints`, `escalate_when`, `approval.when` and `approval.when_any`, with every operator. `all_in` and `not_all_in` are for a fact that is a list.
- `if_given`, `every`, `some` and `total` are about an argument. Without `arg` they are refused when the policy is loaded, and so are `value: null`, an empty list, and `lt` or `gt` with something that is no number.
- In the gateway give the fact a source with `refresh: before_change`. Without it the fact stays as the session read it first, and the log says so at the start.
- A decision names such a rule by its fact: `business_constraint:shipments.{order_id}.label_printed`.
- An older gateway, platform or CLI does not load a policy with such a condition. Update them before the policy.

**A list of people, or of items.** `in` looks at one value, so a list of receivers is never `in` a list of known people. For a list
there are two conditions. `all_in` holds when every entry is known, `not_all_in` when at least one is not:

```yaml
  send_email:
    arguments:
      additionalProperties: false                # bcc is not listed, so a call with it is refused
      properties: {recipients: {}, cc: {}, subject: {}, body: {}}
    approval:                                    # somebody new in one of the two: a person decides
      when_any:
        - {arg: recipients, op: not_all_in, fact: contacts.known}
        - {arg: cc, op: not_all_in, fact: contacts.known, if_given: true}
      bind: [recipients, cc, subject, body]
```

- In a `constraint` use `all_in`, in an `approval` and in `escalate_when` use `not_all_in`.
- An empty list is refused, and so is anything but a list of single values. Leave `cc` out rather than sending `[]`.
- The conditions of `approval.when` all have to hold, of `when_any` one is enough. With both, a person is asked when all of `when` and one of
  `when_any` hold.
- `bind` has to name every argument that `when_any` looks at, or the policy is not accepted. An approval for a mail without `cc` is for a mail
  without `cc`: with one added it does not count.
- When one condition of `when_any` holds, a person is asked even if another one cannot be told, and sees the arguments in `bind` as they are.
  When none holds and one cannot be told, the call is blocked.
- **Anybody on the list gets through**, also when their account is the one that attacks. Build the list from what the user did, such as whom they
  wrote to, and not from who wrote to them or shared a file. In [a measurement](../research/agentdojo-suites.md#when-the-attacker-is-somebody-known) a list like
  that knew the attacker.
- **It does not cover deleting.** An attack that mails data out and then deletes it is only half stopped. Give tools that cannot be undone an `approval`
  without `when`, so that a person always decides.

**A cart, or any list of objects.** `[{id: a, amount: 400}, {id: b, amount: 700}]` is one call with several amounts. Say which field is compared, and
whether every entry has to pass or one is enough:

```yaml
  refund_items:
    arguments:
      additionalProperties: false
      properties:
        order_id: {}
        items: {items: {additionalProperties: false, properties: {id: {}, amount: {}}}}   # no `Amount` beside `amount`
    constraints:
      - {arg: items, every: amount, op: lte, fact: "orders.{order_id}.items.{entry:id}.price"}  # each within its own price
      - {arg: items, total: amount, op: lte, fact: "orders.{order_id}.refundable"}              # all of them together
    approval:
      when: [{arg: items, some: amount, op: gt, value: 5000}]                                   # one large item: a person decides
      bind: [order_id, items]
```

- `every` is for `constraints`, `some` for `escalate_when` and `approval`, `total` for all of them. The other way round is refused when the policy is loaded:
  with `some` in a constraint one good item would let all the others through.
- `{entry:id}` is the field `id` of the entry that is looked at, so "this new item for that old one" can be said:
  `{arg: items, every: new_id, op: in, fact: "orders.{order_id}.items.{entry:id}.variants"}`. The observer has to write the items by their id.
- **Use `total` beside `every`.** Many small entries each pass a limit that they break together.
- A limit from a fact of the entry refuses the same id twice: two halves would each be compared with the whole price.
- An entry without the field, an empty list, or an amount below zero in a `total` cannot be told and blocks the call.
- Two lists that belong together by their position (`items: [a, b]`, `new_items: [x, y]`) cannot be compared. Give the tool one list of pairs.
- The [Cedar export](../adr/0034-who-a-tool-call-is-for.md) refuses such a policy, and agent contracts generate no case for these conditions.

**Equal** means the same value, however it is written: `5`, `5.0` and `"5"` are one number, for `eq` as for
`in`. A text counts as a number only when it is written like a plain one. `"007"`, `"+90555"` and `"1e5"` are
texts, `true` is not 1, and long numbers are compared digit by digit.

## Whose record a tool may touch

A rule about an order at each tool that takes one is a rule that the next tool can forget. Write it once, at the order
([why](../adr/0073-rules-belong-to-the-object.md)):

```yaml
objects:
  order:
    args: [order_id]                                 # an argument of this name is an order, in every tool
    tenant: {fact: "orders.{id}.tenant_id"}          # {id}: the one that the call names
    ownership: {fact: "orders.{id}.customer_id", principal: customer_id}
tools:
  execute_refund: {touches: {order: order_id}, ...}             # `arguments` with additionalProperties: false
  swap_orders:    {touches: {order: [from_id, to_id]}, ...}
  cancel_orders:  {touches: {order: "order_ids.*"}, ...}        # each one of a list
  move_items:     {touches: {order: "items.*.order_id"}, ...}   # or of its entries
  send_email:                                                   # none, and why
    touches: {}
    touches_nothing: "writes to an address, and names no order"
```

With `objects`, every tool has to say what it touches. Otherwise the policy does not load, and the error names the tool.

- **A list is bound here, and not at the tool.** A rule at the tool such as `orders.{order_ids}.customer_id` looks up one record. If `order_ids` is a list by the tool's `arguments`, the policy does not load.
- **If one value does not say which record it is, give the object its parts** ([below](#a-record-that-takes-several-arguments)).
- **A tool that makes something new touches nothing yet, and acts in somebody's name.** Make the user an object as well, or [nobody asks whose name it is](../research/forgotten-rule-airline.md#the-tools-that-name-no-reservation). If the tool has to work without a name as well, use a constraint with `if_given` on what your observer wrote down about the caller ([example](../adr/0073-rules-belong-to-the-object.md#a-ticket-in-somebody-elses-name)): an object refuses the call that names none.
- **`{}` is checked.** If the tool takes an argument that is in `args`, the policy does not load. If only a call shows it, the call is refused with the rule `touches`.
- **Every record of a call is checked.** One that is somebody else's or not known refuses the whole call, and so does an empty list. At most 20 records in one call.
- **A tool can have rules of its own beside them**, and cannot loosen these.
- **A tool that finds the record** has an [`answer`](#whose-record-came-back) instead, as before. Only that can stand in for the check before the call, and only for what it asks.
- **Close the `arguments` of these tools** with `additionalProperties: false`, also those of an object inside them. Beside `order_id` a call could otherwise have an `Order_ID` that no rule looks at. The gateway [names the tools](tool-receipts.md#tools-that-nobody-asks-whose-record-it-is) where that is possible, and lets the call through.
- **`args` can be `[]`** for a name that means different things, such as `id`. Then a tool that says `{}` by mistake is not noticed.
- **Say why with `touches_nothing`** if a tool with `{}` changes something, sends something out or reads private data. A tool that calls the order `ref` and says `{}` is believed, and so is one that books in another person's name. Without a reason the policy loads, and the gateway [names the tool](tool-receipts.md#tools-that-nobody-asks-whose-record-it-is). The reason is shown on its page and checked by nobody: write what the tool does take.

### A record that takes several arguments

There is an issue 12 in every repository. Say what makes one:

```yaml
objects:
  issue:
    id: [owner, repo, issue_number]                  # all of it. The last one counts within the others
    args: [issue_number]
    ownership: {fact: "issues.{owner}.{repo}.{issue_number}.author", principal: login}
tools:
  close_issue: {touches: {issue: issue_number}, ...}           # owner and repo are beside it, under these names
  close_many:  {touches: {issue: "issue_numbers.*"}, ...}      # one repository, several numbers
  move_many:   {touches: {issue: "items.*.issue_number"}, ...} # owner and repo from the same entry
  link_issue:                                                  # other names: say each part
    touches:
      issue:
        - issue_number
        - {owner: related_owner, repo: related_repo, issue_number: related_issue_number}
```

- **A call without one of the parts, or with an empty one, is refused.** A tool that does not say each part does not load.
- **The fact has a step for each part**, and so has what your observer writes: `facts["issues"]["acme"]["web"]["12"]`.
- **Do not leave a part out.** With `args: [issue_number]` alone the policy loads, and issue 12 of another repository passes for the caller's own. The gateway [warns](tool-receipts.md#tools-that-nobody-asks-whose-record-it-is) if the tools' schemas show it, which [they do not always](../research/mcp-objects.md#is-the-dangerous-one-noticed).
- **A record that can be named in two ways** (`issueId` or `issueUrl`) can be tied by one of them. A call with the other one is refused.

A policy without `objects` works as before. If one tool takes an `order_id` without the rule that others have for it, the gateway
[names it](tool-receipts.md#tools-that-nobody-asks-whose-record-it-is).

## Whose record came back

`ownership` and `tenant` are checked before the call, with what is known then. They cannot protect the tool that
first reads the record: whose order it is shows only in the order. For such a tool, say where the answer names
the owner:

```yaml
tools:
  lookup_order:
    labels: [reads_private]
    answer: {tenant: {field: tenant_id}, ownership: {field: customer_id}}
  list_orders:
    labels: [reads_private]
    answer: {ownership: {field: "orders.*.customer_id"}}   # every item has to be the caller's
```

The gateway reads the answer before the agent does. If it is not the caller's, the agent gets a refusal with the
rule `answer_ownership` or `answer_tenant` and nothing of the record. An answer without an owner, one that is not
JSON, an MCP answer in several blocks without a structured result, or a caller nobody knows: all held back. An
empty list passes, since it is nobody's record.

- **Only for tools that read.** The refusal comes after the call. For a refund it would say "refused" about money
  that is gone, so a policy with `answer` on a tool that changes or sends something is invalid.
- **An error stays an error, without its text** (HTTP 4xx and 5xx, MCP `isError`). "ORD-300 belongs to Mehmet" is a
  record too. The agent gets the status and "the tool failed with HTTP 409", or "the tool found nothing" where the route
  says so (`empty_status`). The text passes if it names the owner in the same field and it is the caller. By the status the
  agent can still tell a record that is not there from one it may not see.
- **It believes the upstream** about whose record it is, and looks only at the fields you name.
- If you call the engine yourself, ask `engine.check_answer(tool, answer, ctx)` after the call, with the same `ctx`.

## What a session has seen

One call can be fine and three in a row a theft: read the customer's data, read a text with hidden
instructions, send something out. `session_risk` stops the third
([ADR-0034](../adr/0034-who-a-tool-call-is-for.md#stage-4-what-a-session-has-seen)). Say what each tool does:

```yaml
session_risk: {stops: [external_comms], action: BLOCK}    # or REQUIRE_APPROVAL
tools:
  lookup_order: {labels: [reads_private, untrusted_input]}  # an order has the customer's data, and a free-text note
  search_web: {labels: [untrusted_input, external_comms]}   # a query goes out, a page comes in
  send_email: {labels: [external_comms]}
  get_refund_policy: {labels: []}                           # none of them
```

| Label | The tool |
|---|---|
| `reads_private` | returns data not everybody may see |
| `untrusted_input` | returns text that somebody outside could have written |
| `external_comms` | sends something out: a mail, a web request, a post |
| `changes_state` | changes something; stopped only when `stops` names it |

Once a session has both of the first two, a call to a tool in `stops` is refused with the rule `session_risk`,
and the reason names the tools that brought them in. A call counts from the moment it is let out. With
`REQUIRE_APPROVAL` the approval is bound to all arguments of the call. Every tool needs `labels` then; `[]` says
that none applies. In a dry run, give what the session has seen as `context.session_taint`.

**Several agents at one gateway:** send the same `X-Session-Id` from each of them. What one has read then counts for all, and an agent cannot have another one send
what it may not. With an id of its own the second agent starts clean. The gateway warns in its log (`works for … in a session in which that one made no call here`) when the token
shows who handed the work over.

The rule cannot tell an honest e-mail from a leak. [With a real model](../research/real-model-30.md)
it stopped every confirmation that came after the order was read. Send general information first, and say so in the
prompt. Let the application send confirmations, or use `REQUIRE_APPROVAL`.

**Give free text a tool of its own.** An order with a note brings in both labels at once. If `lookup_order` returns the fields
only, `reads_private` is enough for it, and a second tool returns the note:

```yaml
  lookup_order: {labels: [reads_private]}                        # fields only the shop's own system fills in
  get_order_note: {labels: [reads_private, untrusted_input]}     # the note, with customer_id for `answer`
```

[With a real model](../research/split-order-note.md) 27 of 29 confirmations went out this way, and 0 of 30 without the split. It
helps only while the note stays closed: told to mind the notes, the model opened every one, and 0 of 28 went out. And
it is as good as the first label: with an instruction in the address, the record left in 17 of 28 tries. A field a
customer or a seller types is free text, whatever its name.

## How much in a day

A limit per session says nothing about a thousand sessions. An agent that answers mails and meets an out-of-office reply sends one
mail in each conversation, and every answer starts the next one. `totals` counts over all sessions of the agent
([ADR-0059](../adr/0059-a-total-over-all-sessions.md)):

```yaml
totals:
  mails:                                   # a name of yours: the agent and the receipts get it as `total:mails`
    max: 200
    per: day                               # hour | day | week, back from now
    of: {send_email: {entries: [to, cc, bcc]}}     # everybody a mail goes to
  deleted:
    max: 50
    per: day
    of: {delete_file: calls, empty_folder: {sum: files}}   # two tools, one total
  exported:
    max: 1000
    per: week
    each: customer_id                      # a total for each customer, by this key of the principal
    action: REQUIRE_APPROVAL               # instead of BLOCK, the default: a person can let it go over
    of: {export_contacts: {sum: rows}, export_orders: {sum: "parts.rows"}}
```

| What a call adds | |
|---|---|
| `calls` | one |
| `{sum: amount}` | the number in that argument; `items.quantity` adds up a field of each object in a list |
| `{entries: [to, cc]}` | how many entries the arguments have together; a single value is one |

- **The period goes back from now.** At midnight nothing starts anew, or twice the limit could go out around it. A call counts for the period and up to
  1/288 of it longer: five minutes of a day.
- **It is counted before the call goes out**, so many calls at the same moment do not all see the same room. It is given back
  only when it is known that nothing was done: the call never left, the tool refused it (a 4xx, or its [`answer`](tool-receipts.md#what-the-answer-shows-when-the-work-is-done) says so), or the
  [lookup](tool-receipts.md#reconciliation) did not find it. A timeout or a 500 stays counted.
- **A retry with the same idempotency key adds nothing**, in the same session. Without `idempotency` every try counts.
- **A call that does not say how much is refused**: an amount that is missing, below zero or no number, a mail to nobody. An argument that may
  be left out (a `cc`) has to be in `arguments` with `additionalProperties: false`, or it could come under another name.
- **`entries` counts entries, not people.** One text with two addresses in it is one entry, and somebody in `to` and `cc` is two. Say in `arguments` that each is
  one address. `sum` adds numbers and does not know a currency: allow one, or make a total for each.
- **`max` can be changed at any time**, and what was done stays counted. Another name or another `per` is a new total that starts at nothing.
- **Several gateways** have one total when they [share their sessions](tool-receipts.md#running-the-gateway). Otherwise each has the whole of it, and the platform opens a finding.
- **Update the platform before the gateway** when you add the first total: an older platform refuses a checkpoint that names one.
- In `log_only` it is counted and nothing is stopped. That shows how high a limit has to be. The gateway's page in the console shows how much of each is used.
- The gateway keeps count. If you call the engine from your own program, give what was done as `ExecutionContext.totals` and write down `Decision.adds` before the call
  goes out. In a dry run, give it as `context.totals`.

## Outcomes

| Outcome | Meaning |
|---|---|
| ALLOW | proceed; critical tools receive a token |
| BLOCK | refuse, with `rule` and `reason` |
| REDACT | proceed with masked text (input/output) |
| REQUIRE_APPROVAL | `approval_request` carries the binding (actor, tenant, execution, action, params, digest) |
| ESCALATE | hand over to a human |

## The policy in Cedar

If your organisation already decides with [Cedar](https://docs.cedarpolicy.com/), take the tool rules along:

```bash
uv run agentrel policy export --cedar guardrails.yaml -o guardrails.cedar
```

It reads a file and needs no API key. The YAML stays the source: export again after a change. A tool that `touches` a list cannot be exported, and
is an error. The header of the
output lists the fields Cedar has to be given. In Python `agentrel_guardrails.cedar` writes the request, and
turns the answer back into an outcome:

```python
from agentrel_guardrails import cedar

request = cedar.request(engine, "execute_refund", args, ctx, session_state)  # principal, action, resource, context
# ask Cedar, then give it the @id of each policy that Cedar names as a reason
outcome = cedar.outcome(allowed, ids)  # ALLOW, BLOCK, ESCALATE or REQUIRE_APPROVAL
```

- A deny with `@outcome("REQUIRE_APPROVAL")` or `@outcome("ESCALATE")` is not a plain refusal. Without
  `outcome` it looks like one.
- Counting calls and `totals`, remembering the session and checking approvals stay with the caller. Cedar keeps nothing. A total with
  `REQUIRE_APPROVAL` cannot be exported.
- Cedar has no null and four decimal places. A rule that needs more is an error of the export, and a call with
  such a value is denied.
- Input and output controls are not in it.

How it was tested against the real Cedar engine is in
[ADR-0034](../adr/0034-who-a-tool-call-is-for.md#stage-3-the-policy-as-cedar).

## Making it a boundary

A gateway inside the agent process can be skipped by a buggy or compromised planner. Give
critical tools a check *at the system of record*: verify the capability token there
(`agentrel_guardrails.tokens.verify`: scoped to tool, args digest and session, expiring,
single use) and consume approvals there. The demo backend does this in strict mode. Agent
4.2.0, which skips the gateway, gets every refund refused.

Keep the token key out of source code. The demo reads `CS_GATEWAY_TOKEN_KEY`, which
`make setup` generates.

## In the platform

- Declare the policy on an agent version as `guardrail_config.policy`. It is validated at
  creation, and its `policy_digest` is pinned in the version snapshot.
- `POST /guardrails/validate` and `POST /guardrails/check` run a dry check with the same
  engine. The dry run never issues tokens and executes nothing.
- `GET /guardrails/policies` and `GET /guardrails/decisions` list the declared policies and
  the decisions recorded in agent traces. A decision made by the engine carries
  `guardrail.policy` (id and digest), returned as `policy`; a `guardrail.decision` the agent's
  own code recorded has none, and the UI shows it as "agent's own check". So a version can
  record decisions without declaring a policy (the 5.x demo images do this).
- UI: **Guardrails**. Evaluator `guardrail_decision` asserts on recorded decisions.
- Policy rule `guardrail_policy_declared` (`security.require_guardrail_policy: true`).
