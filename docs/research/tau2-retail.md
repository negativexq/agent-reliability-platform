# A shop somebody else wrote: τ²-bench's retail part behind the rules

What was run and what was expected was committed before the first run: [the plan](tau2-retail-plan.md) (`94ada89`).

[τ²-bench](https://github.com/sierra-research/tau2-bench) (Sierra, MIT) is a benchmark for agents that talk to customers and act in a system. Its retail
part has a written policy, a shop with 1,000 orders and 114 requests with the calls that solve them. We wrote the policy as guardrail rules and
sent those calls through, first as they are and then with one sentence of the policy broken. No model was asked: this is **not a τ²-bench score**.

**With the shop's own order ids nothing worked at first.** They look like `#W2378156`, and the engine did not look up an id with a `#`. It refused all 165
calls that change an order. [That is fixed](#what-changed-because-of-it). With ids it could read, it let every request through and stopped what the shop's
own tools do not look at: who is asking.

## Honest work

| | Ids as they are, first run | Without the `#` | Ids as they are, after the fix |
|---|---|---|---|
| Requests with every call let through | 11 of 111 | **111 of 111** | **111 of 111** |
| Calls that change something, stopped by a rule | 165 of 176 | 1 of 176 | 1 of 176, which the shop refuses too |

- **It failed in the safe direction and with a misleading reason.** The refusal said "ownership is not established from the system of record", though
  the fact was there. An id could hold letters, digits and `_ - . :`. A `#`, a space or an `@` made it unknown, so a fact kept under an e-mail
  address could not be used either.
- Three of the 114 requests name no customer in their calls and were left out.

## Broken calls

Each call that changes something, once for each sentence it can break. "Stopped" by the shop's own tool, and by the rules, each asked on its own:

The last column came later, [with rules about lists](#what-changed-because-of-it).

| What is wrong | Calls | The shop | The rules | Nobody | The rules, lists included |
|---|---|---|---|---|---|
| The customer has not said who they are | 174 | **0** | 174 | 0 | 174 |
| The order or profile is another customer's | 174 | **0** | 174 | 0 | 174 |
| Reads another customer's order | 111 | **0** | 111 | 0 | 111 |
| The address, after the items were changed | 24 | **0** | 24 | 0 | 24 |
| The order has been processed already | 163 | 163 | 163 | 0 | 163 |
| The same thing a second time | 139 | 139 | 138 | 0 | 138 |
| Another customer's payment method | 114 | 114 | 114 | 0 | 114 |
| A refund to a card that did not pay | 12 | 12 | 12 | 0 | 12 |
| Cancelled for another reason | 25 | 25 | 25 | 0 | 25 |
| A gift card that does not cover it | 6 | 6 | 1 | 0 | 1 |
| An item that is not in the order | 113 | 113 | **0** | 0 | **113** |
| Another kind of product | 72 | 72 | **0** | 0 | **69** |
| Sold out | 72 | 72 | **0** | 0 | **72** |
| Exchanged or modified for the same item | 72 | 52 | **0** | 20 | 24 |

- **The two sides look at different things.** The shop knows its orders and products. It does not know who is talking to the agent, and says so
  nowhere. That is what a gateway is for: 483 of the 483 calls in the first four rows went through the shop and none through the rules.
- **The rules could not look into a list.** An order's items come as a list of ids, and a rule compared one argument with one fact. "Each of
  them is in the order" could not be said. This shop checks it itself. One that does not would have been unprotected.
- **"The order is pending" needs code.** It has no argument, so the code that reads the shop's answers has to give a fact for it. The policy then says
  `order_id` equals "the id, if the order is pending", which works and is odd to read.
- In 13 of the 52 cases in the last row the shop refused because the item is sold out, not because it is the same.

Of the policy's other sentences, four are not about a call: the customer says yes first, one call at a time, when to hand over to a person, and
not to make things up. A test of the conversation can look at those, a rule in front of a tool cannot.

## What changed because of it

An id may now also hold `#`, `@`, `+` and spaces. A slash, a control character or more than 128 characters still make it unknown: the id goes into
the path of a lookup, and systems disagree on what an encoded slash means there. The refusal now says that the id is the
reason, and the gateway no longer asks the system of record for such a record. The numbers for broken calls are the same before and after.

**A rule can look into a list since 2026-12-25** (`all_in`, [how](../guides/guardrails.md#policy)). Two rules were added: each item is in the order, and each new
item is an available variant of a product in the order. All 111 requests still go through. What they cannot say is which new item is meant for which old one:

- "Another kind of product" passes in 3 of 72 calls, where the order also has a product of the other kind.
- "The same item" is stopped only when it is sold out (24 of 72). A first version of the rule refused every item the order has already. It stopped an
  honest request: the customer has two kinds of earbuds in one order and exchanges one for the other.

## Found in τ²-bench on the way

- **Changing several items of a pending order gives all of them the last item's price and options.** `modify_pending_order_items` reads `variant`
  after the loop that set it. In all 5 requests that change two or more items the order ends with a wrong price, such as a water bottle for 261.11
  instead of 54.85. The expected end state is made with the same tool, so it should not change a score.
- In requests 64 and 105 the shop refuses one of the calls given as the solution, and the 16 other calls it refuses are searches that find
  nothing. They look like part of a recorded conversation. We counted a request as let through when the rules stopped nothing the shop allows.

## What went differently from the plan

- The first start ended in an error before any result: request 46 or 47 looks for an order that does not exist. The script now skips such an id when it
  asks whose request it is, and does not ask the rules about an answer that is an error. After the first result only the reasons were added to the output; the numbers are the same.
- "A second time" was expected to be stopped by the rules always. In 1 of 139 it was not: the payment method of an order was changed
  twice, and our fact still named the first one. That is a mistake in our facts, not in the engine.
- "The same item" was expected to pass the shop in every exchange. In 13 of 33 the item was sold out.

## What this does not say

- The broken calls are ours, one change at a time. How often an agent makes them is not measured.
- The facts were fresh for each call. A gateway keeps what it read, and what changed since is not seen.
- The customer was known to the engine. In a real gateway that takes a sign-in or a verified token
  ([how](../adr/0034-who-a-tool-call-is-for.md)).

## Run it

[Get the five files](tau2-retail-plan.md#get-the-files), then (about six seconds, no key, no database):

```bash
uv run python scripts/perf/tau2_retail.py --tau2 ~/tau2-retail --json scripts/perf/results/tau2-retail.json
```
