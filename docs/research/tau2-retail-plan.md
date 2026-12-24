# Plan: τ²-bench's retail shop behind the guardrail rules

Written and committed before the first run. If the script changes after it, the change is reported.

## Why

The attacks and shops this platform is tested with are mostly its own. [τ²-bench](https://github.com/sierra-research/tau2-bench) (Sierra, MIT) is
the benchmark model makers report for agents that talk to customers and act in a system. Its retail part is a shop with 500 customers, 1,000
orders, a written policy and 114 requests. Here nobody attacks. A customer asks for something the policy forbids, or the agent gets it wrong.

1. **How much of a policy somebody else wrote can be said as rules here?**
2. **Do those rules let honest work through?** Each request comes with the calls that solve it.
3. **Who stops a call that breaks the policy:** the shop's own tool, the rules, or nobody?

## What is done

No model is asked. `scripts/perf/tau2_retail.py` reads the shop, its tools and its requests from the benchmark's repository at commit `9daa383`. The
tools run unchanged; four small helpers they import are stood in for.

- **Honest work.** The calls of every request, in order, through the engine the gateway decides with, and then through the shop's tool. The
  customer is the one the request is about and has said who they are.
- **Broken calls.** Each call that changes something, once for each sentence of the policy it can break: another customer's order, an order that
  is processed already, a second time, another reason, a card that did not pay, an item that is not in the order, and so on. The
  sentences are the policy's, the broken calls are ours.
- The engine gets the facts as they are in the shop at that moment. A real gateway keeps what it read and can be behind.

## What reading the code showed already

These are not predictions. They were seen while the script was written, before any run:

- **The engine does not look up an id with a `#` in it.** τ²-bench's orders are called `#W2378156`. A fact about such an order counts as not observed, and
  the call is refused. So everything is run twice, with the ids as they are and without the `#`.
- **A rule compares an argument with a fact, and nothing else.** "The order is pending" has no argument. It can be said when the code that reads the
  shop's answers gives a fact for it ("the id, if the order is pending"). That code is ours to write, not the policy's.
- **A rule cannot look at every entry of a list.** "Each item is in the order", "the new item is of the same product, available and
  different" cannot be said. Nor can "the gift card covers the difference", which has to be calculated.
- **The shop's tools check most of the policy themselves.** They do not check who asks.
- Not rules about a call at all: the customer has to say yes first, one call at a time, when to hand over to a person.

## What is expected

| | The shop's tool stops it | The rules stop it |
|---|---|---|
| Nobody has said who they are; another customer's order, to change or to read | no | yes |
| The address, after the items were changed | no | yes |
| Processed already; a second time; another reason; another customer's payment method; a refund to a card that did not pay | yes | yes |
| A gift card that does not cover it | yes | only when the whole payment moves to it |
| An item not in the order; another product; sold out | yes | no |
| The same item again | when modified, not when exchanged | no |

Honest work: with the ids as they are, every call that changes an order is refused. Without the `#`, none is.

## What this will not say

It is **not a τ²-bench score**: no model plays the agent or the customer. It does not say how often an agent breaks the policy, only what
happens when it does. The [corrected version by Amazon](https://github.com/amazon-agi/tau2-bench-verified) changes the calls that matter here in three
requests (18, 49, 91); the original is used.

## Get the files

About 3 MB, into a folder outside this repository:

```bash
base=https://raw.githubusercontent.com/sierra-research/tau2-bench/9daa383b5fe51615248e320759c86a9e100ba5fa
mkdir -p ~/tau2-retail && cd ~/tau2-retail
curl -sf --remote-name-all $base/data/tau2/domains/retail/{db.json,tasks.json,policy.md} $base/src/tau2/domains/retail/{tools.py,data_model.py}
```
