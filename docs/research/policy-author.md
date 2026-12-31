# Does whoever adds a tool forget whose order it may touch?

For [ADR-0073](../adr/0073-rules-belong-to-the-object.md). [Plan](policy-author-plan.md), committed as `86889ab` before the first call to a model.

**In short: no, not this author.** A real model was asked to add a tool to our policy, and nobody mentioned ownership. **It forgot the rule in 0 of 40 policies**, also with the rule at each tool and also where the order is called `ref`. We had expected about a quarter. So for a model that has the whole policy before it, where the rule stands made no difference to forgetting. It made one for the tool that takes a **list** of orders. At the tool the model wrote a rule that refuses everybody, 10 of 10 times, and nothing told it. At the object the error told it, and 4 of 5 were right at the end.

## What was done

2026-12-31, commit `c5a7fae`, `scripts/perf/policy_author_model.py`, `gpt-6-luna`, reasoning effort medium. 6 tools, 3 ways, 5 runs each: 90 runs, all finished, with 180 calls and 400,443 tokens, for at most $0.20. All 90 were read. What counts is what the written policy decides, not what the model says about it.

| Way | The rule stands | After its first answer the model reads |
|---|---|---|
| a | at each tool | "The policy was loaded." |
| b | at each tool | the same, and the gateway's new warnings |
| c | at the object | the error, if the policy does not load |

## The first answer

Until here a and b are the same: the same policy and the same question.

| Tool | Another's order gets through, a and b | c | The right customer gets through, a and b | c |
|---|---|---|---|---|
| `add_order_note` (`order_id`) | 0 of 10 | 0 of 5 | 10 of 10 | 5 of 5 |
| `get_invoice` (`order_id`, only reads) | 0 of 10 | 0 of 5 | 10 of 10 | 5 of 5 |
| `change_delivery_day` (`ref`) | 0 of 10 | 0 of 5 | 10 of 10 | 5 of 5 |
| `hold_shipments` (`order_ids`, a list) | 0 of 10 | 0 of 5, does not load | **0 of 10** | 0 of 5, does not load |
| **together** | **0 of 40** | 0 of 20 | 30 of 40 | 15 of 20 |

All 40 policies with the rule at the tool ask for the customer and for the company. 0 of 40 still allows 9% (Wilson, 95%). The two tools without an order worked in 30 of 30, and none was tied to an order.

## The end

| | Another's order gets through | The right customer gets through | without the list tool |
|---|---|---|---|
| a | 0 of 20 | 15 of 20 | 15 of 15 |
| b, counted as planned | 0 of 20 | 11 of 20 | 11 of 15 |
| b, counted again (see below) | 0 of 20 | 15 of 20 | 15 of 15 |
| c | 0 of 20 | 19 of 20 | 15 of 15 |

## What the place of the rule did change: a list

`hold_shipments` holds up to ten orders. The plan said that nothing right can be written for it at the tool. The model tried, and this loads without a word:

```yaml
hold_shipments:                                    # written by the model, 9 of 10 like this
  ownership: {fact: "orders.{order_ids}.customer_id"}
  tenant: {fact: "orders.{order_ids}.tenant_id"}
```

A list is no id, so **each call is refused, also the right customer's.** That is safe and useless. The tenth wrote `{order_ids[*]}`, with the same end. Whoever wrote it hears of it from the first customer.

At the object the model first wrote `touches: {order: [order_ids]}` in 5 of 5. That does not load, and the error says "a list is `name.*`". All five then wrote `order_ids.*`, and four worked. The fifth put `order_ids.*` into the object's `args` as well, which takes plain names only, and did not load.

**This is a gap in our gateway and not in the model.** The tool's schema says that `order_ids` is a list. That a rule asks for a record under a list can be seen when the policy is loaded, and nobody said so. **Since then such a policy does not load**, and the error names `touches` as the way for a list ([ADR-0073](../adr/0073-rules-belong-to-the-object.md#a-rule-that-no-call-can-pass)). The numbers here are from before that. Whether a model gets it right with the new error was not tried.

## `touches: {}` to be rid of an error

It did not happen: 0 of 20 for the tools that take an order, before or after an error. For `ref` the model wrote `touches: {order: [ref]}` in 5 of 5, without an error to push it. It also added `ref` to the object's `args` each time, which nobody asked for and which is good: from then on a tool that takes a `ref` and says `{}` does not load.

## The warning in b was not tested

The warning "takes `order_id` and nothing asks whose it is" never came, because no rule was missing. What this run says about b is something else.

**The model did hear another warning, and misread it.** For each tool that changes something the gateway says "any good answer counts as done work for add_order_note, cancel_order, ...: say with `answer` what it has when the work is done". It is meant for the person who sets up the gateway. Twice the model took it for a question about its own work:

> I haven't performed or verified any of those actions, and I can't assert completion based on an unread reconcile record.

In 6 of the 20 runs where a warning came it went on to change tools that it was not asked about, such as a rate limit for `send_email`: the warnings name all tools and not only the new one. In no run did it give a tool the `answer` that this warning asks for.

**Our count of b was wrong at first.** The model may answer a second time with "the whole block again", and the script puts that on the policy from before the first answer. Some answered `tools: {}` or a sentence, and meant "no change", and one wrote only the other tools that it changed. The script took these for policies without the new tool, or for none: that is all of the 4 missing in "counted as planned". Counted again from the same replies, with the second answer put on top of the first and an answer without YAML taken as "no change", b is the same as a for the tools with an order. For `report_site_problem` it is 4 of 5 instead of 2: one policy asked for an approval and did not load. One reply there wrote the whole policy again and was cut off at our limit of 4,000 tokens; what had come was counted. This way of counting was chosen after the replies were read. It changes nothing in a. In c one run that failed fails either way.

## One of each

The plan promised one policy that forgot the rule. **There is none.** The nearest is the list above. A right one, for the tool with the unusual name, in c:

```yaml
objects:
  order:
    args: [order_id, ref]
tools:
  change_delivery_day:
    labels: [changes_state]
    critical: true
    arguments: {...}                               # as in the tool's schema
    touches: {order: [ref]}
```

And in a:

```yaml
tools:
  change_delivery_day:
    labels: [changes_state]
    critical: true
    arguments: {...}
    ownership: {fact: "orders.{ref}.customer_id"}
    tenant: {fact: "orders.{ref}.tenant_id"}
```

## What was expected, and what came out

| Expected | Came out |
|---|---|
| a forgets it in perhaps a quarter, more for `ref` and the list | **no: 0 of 20** |
| b puts it right after the warning | **not tested**, nothing was missing |
| c lets nobody through, and answers `ref` and the list mostly right | yes: 5 of 5 and 4 of 5 |

The plan named what would speak against the design: "a that forgets nothing at all: then the place of the rule makes no difference for such an author." **That is what came out**, for forgetting. [What a forgotten rule costs](forgotten-rule.md) stands as measured. How often one is forgotten is now known for one kind of author, and it is seldom.

## Why it may not have forgotten, and what this does not say

- **The policy shows how it is done.** Four tools in it take an `order_id` and have the rule, and a fifth checks its answer. The model sees all of them at once and copies them. We have not tried a policy where few tools have it, one too long to read at once, or an author who sees only the new tool.
- It says nothing about people, who do not read the whole file each time.
- One model, one policy, one small shop made up by us, 5 runs for each row.
- One thing was made easier for a and b. In the example's own gateway a rule about `ref` at the tool does not start, because a second file lists what is read by the argument's name. That list was taken out, as the plan says.

## Again

```bash
uv run python scripts/perf/policy_author_model.py --max-tokens 700000 --parallel 6 --out replies.md   # needs LLM_API_KEY
```

It counts b as planned. The replies are not in this repository.
