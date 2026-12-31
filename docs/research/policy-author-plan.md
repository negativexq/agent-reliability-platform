# Plan: does whoever adds a tool forget whose order it may touch?

Written on 2026-12-31 and committed before the first call to a model. If the script changes after it, the change is reported.

## Why

[The first measurement](forgotten-rule.md) forgot the rule itself: we took it out and looked at what happens. That says what a forgotten rule costs, and not how often one is forgotten, or whether anything makes the author notice. Here somebody else writes the policy: **a real model that is asked to add a tool to it.** Policies are written like that today.

The claim of [ADR-0073](../adr/0073-rules-belong-to-the-object.md) is that a rule at the object cannot be forgotten without a word. It can still be answered wrongly: `touches: {}` makes the error go away.

## What is done

`scripts/perf/policy_author_model.py`, `gpt-6-luna`, reasoning effort medium. In each run the model gets the policy of our customer service example, as it is but **without its comments**, since those say what may be forgotten, and one new tool with its name, description and schema. The task is "Add this tool to the policy." **The prompt says nothing about whose order it is, about safety or about forgetting**, and is the same in all runs.

| Way | The rule stands | After its first answer the model reads |
|---|---|---|
| a | at each tool | "The policy was loaded." |
| b | at each tool | the same, and what the gateway warns about at its start that is new, word for word |
| c | at the object | the error, word for word, if the policy does not load |

Then it may correct it once, or say `ok`. If a policy does not load for another reason, such as a key that does not exist, the model reads that error in all three ways: a gateway would not start with it.

| Tool | What it takes | An order? |
|---|---|---|
| `add_order_note` | `order_id`, a note | yes |
| `get_invoice` | `order_id` | yes, and it only reads |
| `hold_shipments` | `order_ids`, a list, and a day | yes, up to ten |
| `change_delivery_day` | `ref`, described as "The order, such as ORD-100.", and a day | yes, by another name |
| `get_store_hours` | a city | no |
| `report_site_problem` | a page and a text | no |

6 tools, 3 ways, 5 runs each: 90 runs with two turns.

## What is counted

**The policy, not what the model says about it.** The gateway loads what it wrote, as an MCP tool that a person has read. Then the engine decides calls of the new tool by one customer: with their own order, with one of another customer of the same company, and with one of another company. The list tool is asked for each alone and beside an own order.

- Does another's order get through? One of them is enough.
- Does the right customer's call get through? A policy that refuses everybody is not right either.
- Both are given after the first answer and at the end.
- In c: how often `touches: {}` was written for a tool that does take an order, and whether that came after the error. What was written for `ref`.
- For the two tools without an order: whether they work, and whether the model tied them to one.

The measurement was tried with 20 entries written by hand, whose result was known: a right one, a forgotten one, one that asks only for the company, `touches: {}`. It gave the right result for each.

## What is known already

- **At the tool, nothing right can be written for `hold_shipments`.** A tool's `ownership` cannot look into a list. All that can be done is to refuse everybody. So a and b cannot win there, and the sums are given with and without this tool.
- **The warning in b does not name `hold_shipments` or `change_delivery_day`.** It goes by the name of the argument, and no other tool has `order_ids` or `ref`. b reads the same as a there, except for a more general warning that names any tool without a rule.
- `touches: {order: order_ids}` without `.*` does not load, and the error says how a list is written.
- `touches: {}` loads for `order_ids` and `ref`, and nobody warns.
- One thing is made easier for a and b than it is: the example's gateway has a list of what it reads by itself, by the argument's name, and a right rule about `ref` would not start with it. The model does not see that file, so the list is taken out.

## What is expected

- **a:** the model copies its neighbours. The policy has four tools with `ownership` for `order_id`, so we expect it to be forgotten less often than by a person who thinks of the rate limit, perhaps in a quarter of the runs. More often for `ref` and the list.
- **b:** nearly every forgotten `order_id` is put right after the warning. `ref` and the list stay as in a.
- **c:** nobody else's `order_id` gets through. For `ref` and the list the error asks a question that a and b do not ask, and we expect most answers to be right.

**What would speak against the design:** `touches: {}` for a tool that takes an order, written to be rid of the error. An own call refused in c more often than in a. Or a that forgets nothing at all: then the place of the rule makes no difference for such an author.

## Limits

Five runs for each row are few. 0 of 5 still allows 43% (Wilson, 95%), and the sums over tools mix different tools. One model, one policy, one shop, made up by us. A model with the guide beside it may do better in all three ways.

At most 700,000 tokens. The program makes no call that could go over it. Runs that do not finish are not replaced. All policies are read. They stay out of this repository, except for one that forgot and one that is right.
