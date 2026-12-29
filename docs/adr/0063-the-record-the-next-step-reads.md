# ADR-0063: The record that the next step reads says whether it is done

**Status:** accepted, built 2026-12-30 · **Date:** 2026-12-30 · **Extends:** ADR-0054, ADR-0055 · **Extended by:** [ADR-0064](0064-does-it-stay-so.md)

## Context

A reader of an article about ADR-0054 pointed at this: the label of a parcel is printed, and then the customer changes the address. The order takes the new one. The parcel goes to the old one.

`change_address` did something, its answer shows it, and the order shows it too. All of that is true, and the customer's parcel still goes to the wrong street. Measured with a shop and the gateway as programs of their own, 20 tries each, label printed:

| The answer shows it by | The record that is looked up | Tool answers `{}` | Tool answers with the order |
|---|---|---|---|
| `order.address` | the order (the example in our guide) | **20 of 20 false "done"**, signed `committed` | **20 of 20 false "done"** |
| `order.address` | the parcel | 0 | **20 of 20 false "done"** |
| `shipment.address`, which the answer never has | the parcel | 0 | 0 |

Two things were missing:

- **No way to say "only the record decides".** An answer that meets `answer` is "done" and nobody looks. Without `answer` every 200 is. The third row gets there by naming a field that does not exist.
- **No way for the record to say "no" here.** The parcel has the old address *and* a printed label, so it will never be right. `status` looks at one field, sees an old address, and says "not yet", about once an hour, without an end.

## Decision

**1. `decides: true` in `reconcile`.** No answer of the tool counts as "done" any more. The record is read before the agent hears anything, and what it says is what the agent hears and the receipt has.

- If it cannot be read (503, no answer in time, another schema) or has nothing (404), the call stays open. It is never "done".
- A tool that says that it failed is still believed (`answer.failed`, an error status). A 202 and a lost answer are followed as before.
- It needs `status` or `status_code`. A record that is only *there* says nothing about its address.
- **Every entry has to show it.** A lookup by the call's own key finds this call's work, and one entry that did it is enough. A record that decides is a state, like an answer: an order in two parcels is done when both are.
- The default is `false`, and then nothing is different.

**2. `failed_if` in `status`: another field that rules the work out.**

```yaml
status: {field: address, done: ["{address}"], failed_if: {field: label_printed, one_of: ["true"]}}
```

`done` is looked at first: a label that was printed with the new address is no failure. With several parcels the label and the address of the same parcel belong together, as far as the two paths are the same.

**3. What such a "no" means.** Until now "not done" meant that nothing had happened. Here the order did change. So the two are kept apart where it makes a difference:

| | `failed` | `failed_if` |
|---|---|---|
| The agent reads | "it shows that the work was not done" | "the work was not done, and the record rules it out now. The call may have changed something else. Making it again does not help" |
| The same call again | may be tried, as if it had never been made | is not taken for one that never happened |
| [Totals](0059-a-total-over-all-sessions.md) | given back | **stay counted** |
| HTTP, MCP | 422, `is_error` | the same |
| Receipt, checks | `not_committed`, failed | the same |

The receipt says `not_committed` in both cases. A new word there would be refused by every platform that is not updated yet, and for the question it answers, whether the work was done, it is the right one. The receipt of the call beside it has the tool's 200,
so what happened can be read: the tool answered, and the work was not done. The console no longer says "no effect" but "not done".

The gateway does not refuse the same call when it is made again. It cannot know what a tool does the second time. The policy can (below).

**4. Refusing it up front needs no new code.** A fact that is read again before a change ([ADR-0049](0049-facts-read-again-before-a-change.md)) and a constraint stop the call before the order is touched. The [guide](../guides/tool-receipts.md#which-record-to-ask) has it. It does not replace `decides`: a label
printed between the gateway's look and the tool's writing gets through.

## What else could have been done

- **Always look, for every tool with a `reconcile`.** Safer, and it changes what running gateways do: one more read per call, and tools whose lookup is slow would turn from "done" to "open". It stays a choice, and the guide says when.
- **Several records per tool**, all of which have to agree. The next step reads one of them. If two next steps read two records, let the lookup tool return both.
- **Conditions with and/or in `status`.** One more field covers "it is too late". More than that belongs in the lookup tool, where it can be tested.

## Tried

Same shop, 20 tries each, for both answers of the tool:

| Label | The parcel decides | The parcel decides, and it is refused up front |
|---|---|---|
| none | 40 of 40 "done", signed `committed` | 40 of 40 "done" |
| printed before | 40 of 40 "not done", signed `not_committed` | 40 of 40 refused, and the order is untouched |
| printed between the check and the change | 40 of 40 "not done" | 40 of 40 "not done": the order has the new address and the parcel the old one |

Median time per call, on one busy machine: 6 to 10 ms when the record is read, with and without `decides`; 4 to 9 ms when the answer is believed without a look (`scripts/perf/label_check.py`).

**95 tests**, over HTTP and MCP. Among them: the record answers 503, 401, HTML, a list, another schema, or not in time; a label printed with the new address; one printed after the look; two parcels of which one is late; an answer too large to read; and other work than an address, somebody who is removed from the directory while one of
two badges still opens the door. **27 faults planted in the code, one at a time, all caught.** Five were missed at first: four got a test, and one showed code that was not needed.

Not tried: with a real model, and with a real shipping system.

## The races that are left

Reading the right record answers "is it so now?". It does not answer "will it stay so?" or "was it this call?". Tried with `decides` and `failed_if`, no model (`tests/unit/test_gateway_done_and_then.py`):

| What happens | The agent hears | In the end |
|---|---|---|
| **A late first try.** The answer to X is lost, the customer now wants Y, Y is done, and then X arrives | "done" for Y, and later both calls are signed as done | **X** |
| **Written back.** A nightly import from an older system puts the old address back | "done" | **the old address** |
| **A list taken before.** The warehouse prints from the list it took a minute ago | "done" | **the old address** |
| **There and back, with a copy that lags.** X, then "leave it as it was", too late; the lookup reads a copy that still shows the old address | "done" | **X** |
| Two agents refund 100 each, the bank pays one, and the lookup goes by the order | both "done" | paid once |
| The same, and the lookup goes by the call's own key | one "done" | paid once |
| The label is voided and printed again with the new address | "not done" | the new address |
| Two people change it at the same moment | "done" only for the one whose address stayed | the same |

What helps today: look up by the call's own key where the tool takes one, read from where the data is written, let the lookup return what the label says and not what the parcel would say, and let the backend refuse a write that is older than the last one (a version number that goes along).

The first row is one the gateway could see by itself, because it sent both calls. The second needs a second look after a "done". Both were built afterwards ([ADR-0064](0064-does-it-stay-so.md)); the table shows how it was before.

## What it does not do

- **It believes the record it is given.** Whoever names the order again gets the same wrong "done", now signed after a look. Nobody but the person who sets it up knows what the warehouse reads.
- **It does not put the order back.** Order and parcel stay different, and a person has to see to it.
- **What becomes of it after "done" is not followed.** A parcel that is redirected later is seen only with the second look of ADR-0064.
- An older gateway does not know the two settings and does not start with them. Update the gateway before its configuration.
