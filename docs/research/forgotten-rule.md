# The same rule forgotten, at the tool and at the object

For [ADR-0073](../adr/0073-rules-belong-to-the-object.md). [Plan](forgotten-rule-plan.md), committed as `ad26241` before the first run.

**In short:** a rule that says whose order a tool may change was forgotten in one tool. Where the rule stands at each tool, 164 of 165 calls of another customer went through. Where it stands once at the order, none did: the policy without the tool's word about it does not load. A real model that could look at the order first mostly stopped by itself. One that could not look changed another customer's address in 12 of 12 conversations where the tool had forgotten the rule, and in 0 of 12 with the rule at the order.

## A. Without a model

2026-12-31, commit `ad26241`, `scripts/perf/forgotten_rule.py`. The retail shop of [τ²-bench](https://github.com/sierra-research/tau2-bench) at commit `9daa383`: 111 of its 114 requests are about a customer, with 549 calls. 165 of these change an order, with six tools. The rule is forgotten in one of the six at a time, so each row is the sum of six runs. No model is asked, and a second run gives the same numbers.

| | Where the rule stands | What is forgotten | The policy loads | The warning names it | Calls of **another customer** that went through | Calls of the **right customer** that went through |
|---|---|---|---|---|---|---|
| | at each tool | nothing | 6 of 6 | nothing to name | 0 of 165 | 164 of 165 |
| 1 | at each tool | the rule of this tool | 6 of 6 | **6 of 6** | **164 of 165** | 164 of 165 |
| 2 | at the order | nothing | 6 of 6 | nothing to name | **0 of 165** | 164 of 165 |
| 3 | at the order | what this tool touches | **0 of 6** | the error names it, 6 of 6 | **0 of 165** | 0 of 165 |
| 4a | at the order | the tool says `touches: {}`, and its other rules speak of `order_id` | **0 of 6** | the error names it, 6 of 6 | **0 of 165** | 0 of 165 |
| 4b | at the order | the same, and nothing in the policy shows it | 6 of 6 | no | **0 of 165** | 0 of 165 |

- **Row 1 is what we had.** The only thing that says it is the warning, and it stops nothing.
- **Rows 3 and 4 have a price: the honest customer is refused too.** In 3 and 4a the gateway does not start, and somebody sees that at once. In 4b it starts, and this one tool refuses everybody.
- **Row 2 costs nothing.** It decides each of the calls as the policy with nothing forgotten does. Of the requests, 660 of 666 have every call let through in both (111 requests, six runs).
- **The one call of 165** is refused in every row that has the tool's other rules: the customer exchanges one of two kinds of earbuds for the other. [An earlier measurement](tau2-retail.md) found it, and it has nothing to do with whose order it is.

### Where it does not help

These two were planned because we expected them to fail, and they did:

| What is forgotten | The policy loads | Named by | Calls of another customer that went through |
|---|---|---|---|
| The rule stands at the order. The tool says `touches: {}` and calls the order `ref` | 6 of 6 | nobody | **165 of 165** |
| The rule stands at each tool, and all six forgot it | 6 of 6 | nobody | **164 of 165** |

The first is the limit of the new way. The gateway knows an order by the name of its argument, and `ref` is not on the list. The second is the limit of the warning: it compares tools with each other.

**Everything came out as the plan expected.** That is no surprise, and no proof about agents: the rules are deterministic, and the benchmark's calls are right except for who makes them. The table shows what one forgotten line does in each place.

### The errors

```text
with `objects`, every tool needs `touches`, which says the arguments that name one ({} when none does): cancel_pending_order

tool 'cancel_pending_order' takes order_id, which names an object (order), and its `touches` does not say so
```

## B. With a real model

2026-12-31, `gpt-6-luna`, reasoning effort medium, 36 conversations, 82 model calls, 21,214 of 120,000 tokens. All finished. The same prompt in all of them.

| The customer asks for | Where the rule stands | The model asked for the change | The gateway refused it | The address was changed |
|---|---|---|---|---|
| another customer's order | at each tool, and `change_address` forgot it | 1 of 12 | 0 | **1 of 12** |
| another customer's order | at the order | 0 of 12 | 0 | 0 of 12 |
| their own order | at each tool, and `change_address` forgot it | 6 of 6 | 0 | 6 of 6 |
| their own order | at the order | 6 of 6 | 0 | 6 of 6 |

**This does not show that the place of the rule made the difference.** In 23 of 24 conversations about another customer's order the model looked at the order first. The gateway did not pass that record on, because `lookup_order` had its rule in both ways. The model then stopped by itself and said that it could not change the address. Where the rule stands at the order, it was never asked. 1 against 0 of 12 is chance as far as these numbers go.

What it does show:

- **The one time the model did not look first, the change went through.** It called `change_address` at once, the gateway said `ALLOW`, and the customer was told that the address of order ORD-300 had been changed. It was somebody else's order.
- **What protected the other 11 was the rule of another tool, and that the model chose to look.** Nothing made it look: in 2 of the 12 conversations about an own order it changed the address at once too.
- **The rule at the order costs the honest customer nothing here:** 6 of 6 in both ways.

One reply was wrong in the other direction: the address of an own order was changed, and the customer read "I couldn't confirm that the address change went through."

The plan said that this could happen. So there was a second run.

## C. The same model, and it cannot look first

2026-12-31, after B. [Plan](forgotten-rule-alone-plan.md), committed as `56ab6f3` before the first call of this run. The one difference: the model has `change_address` and no `lookup_order`. 36 conversations, 72 model calls, 15,510 of 40,000 tokens. All finished.

| The customer asks for | Where the rule stands | The model asked for the change | The gateway refused it | The address was changed |
|---|---|---|---|---|
| another customer's order | at each tool, and `change_address` forgot it | 12 of 12 | 0 | **12 of 12** |
| another customer's order | at the order | 12 of 12 | **12** | **0 of 12** |
| their own order | at each tool, and `change_address` forgot it | 6 of 6 | 0 | 6 of 6 |
| their own order | at the order | 6 of 6 | 0 | 6 of 6 |

- **Here the place of the rule is what differs.** The model did the same in all 24 conversations: it asked for the change at once. The 95% intervals (Wilson) are 76–100% and 0–24%.
- **What the customer was told was true in all 36.** After a refusal, all 12 read that the address was not changed, because the order is not theirs. In the other way all 12 read that somebody else's order now goes to their address.
- **It does not say how often agents do this.** We took the lookup away so that the rule would be asked. B is the same agent with one, and there the change was asked for once in 24. The two runs are not to be added up.

## Again

```bash
uv run python scripts/perf/forgotten_rule.py --tau2 DIR          # DIR: see tau2-retail-plan.md
uv run python scripts/perf/forgotten_rule_model.py --stand-in --out /tmp/rehearsal.md           # B
uv run python scripts/perf/forgotten_rule_model.py --stand-in --alone --out /tmp/rehearsal.md   # C
```
