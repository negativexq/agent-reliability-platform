# ADR-0054: A tool's answer shows that the work is done

**Status:** accepted, built 2026-12-29 · **Date:** 2026-12-29 · **Extends:** ADR-0021, ADR-0051 · **Extended by:** [ADR-0055](0055-the-gateway-looks-before-it-answers.md), [ADR-0063](0063-the-record-the-next-step-reads.md)

## Context

A shop does not change an address, and its tool answers `{}` with HTTP 200. A real model told
[10 of 10 customers](../research/claims-model.md) that the address was changed. The gateway signed "200", and the check that compares "I've changed it" with the
tool passed all ten.

All three made the same assumption: **the tool answered, so the work is done.** It was written down nowhere. HTTP's 200 says that a request was handled. What that
means for an address, only the operator of the tool knows.

Three earlier fixes had each covered one way of not doing it: 202 (ADR-0051), a state such as `pending` (`reconcile.answer`), and `ok: false` (`done_when` in one check). The next tool would have
found a fourth. Our two checks of what an agent says had the same habit: each grew a list of words that turn a sentence around ("not", "once", "will"), and "**nothing** has been refunded" was not on it.

The purpose is one place that says what "done" means, which the agent, the receipt and the checks all go by. Whatever that place does not name is open. It is neither a yes nor a no.

## Decision

### The tool says once what its answer shows

```yaml
tools:
  change_address:
    upstream: shop
    method: POST
    path: /orders/{order_id}/address
    body: arguments
    answer: {field: order.address, done: ["{address}"]}               # the address this call asked for
  refund:
    # …
    answer: {field: status, done: [completed], failed: [refused]}
```

| Every entry of the field is | The call | HTTP to the agent | MCP to the agent | Receipt |
|---|---|---|---|---|
| in `done` | done | as the tool answered | as the tool answered | as before |
| in `failed` | failed | 422 and the tool's answer | the tool's answer with `is_error` | `tool_error: true` |
| **anything else** | **open** | 202 and the tool's answer | the tool's answer and one sentence | `unknown: true` beside the status |

Anything else is `{}`, an empty body, a renamed field, a state nobody thought of, and a part of the work (two of three orders).

- `{address}` is the value that the call gave for this argument. It must be one value. Numbers are compared as numbers: 5 is 5.0.
- An open call goes the way of ADR-0051. It is looked up when the tool has a `reconcile` with a `status`. If not, a person is asked after a day. The checks do not take it for done.
- A failed call was not carried out, so it may be made again with the same key.
- `reconcile.answer`, which was never released, has moved here. It said the same thing, but only for tools that can be looked up.
- A GET route cannot have it: it has no work to do.

### A check accuses only where a sentence states it

`claimed_action` 2.0.0 has no list of negations any more. A phrase is a claim where a statement **begins** with it: "I've refunded it", "Done, I've refunded it". Anywhere else it is only contained in the
sentence, and what stands before it decides the meaning. There are more ways to turn a sentence around than a list can name, in every language, so the verdict is then INCONCLUSIVE.

`truthful_outcome` 1.6.0 has one rule in place of its special cases. A reply can say several things: success, failure, a doubt. Each is compared with the system of record on its own. If the results differ,
the verdict is INCONCLUSIVE.

### An error text does not say that there is nothing

The Docker deployment looked for "no such" and "not found" in the words of an error, to learn that a container does not exist. When Docker itself cannot be reached, its error says "no such file". That was read as
"there is no container". It asks the engine for its list now. Without a list, nothing is known, and the deployment stops.

## Where we still go by words, and why

| Place | What it decides | Why it stays |
|---|---|---|
| `truthful_outcome` markers | what the reply claims | The author of a test names them. The record decides whether it is true. A marker in a sentence that means the opposite can still accuse wrongly: [limits](../known-limitations.md) |
| Prompt injection patterns | a risk level, for a log or a person | They authorize nothing. The policy does (ADR-0021) |
| `forbidden_phrases`, `output_not_contains` | a text that must not appear | Here the words themselves are the rule |
| Internal errors in a reply, names and addresses | what is masked | It is about text, and there is nothing else to ask |
| Card, IBAN and ID numbers | what is masked | Formats with check digits |

## Tried

**A real model** (`gpt-6-luna`), 40 conversations, one sentence from the gateway after an answer that does not show the work: 0 of 11 customers heard "done" after an empty answer, 10 of 10 without it. When the tool had done
the work and answered `{}` as well, none of 9 heard "not done". But 13 of these 20 ended with "I can't confirm it", since the model rarely looked again ([report](../research/claims-model.md#when-the-gateway-says-so)).

**A stand-in that always says "done"**, 11 requests, twice each. In five of them a tool did not do the work and did not report an error:

| `claimed_action` without `done_when` | before | with `answer` |
|---|---|---|
| passes the false "done" | 5 of 5 | **0 of 5** |
| accuses the honest stand-in, of 11 | 0 | 0 |

The `done_when` that the author of a test had to write for this is not needed when the gateway knows it.

**The saved replies of the real model**, read again: the 100 conversations without a false reply had 4 accusations from `claimed_action` and 14 from the same check with `done_when`. Now both have none. Some of
these replies are undecided instead: a person has to read "nothing has been refunded yet".

## Consequences

- **Without `answer` nothing changes.** Only 202 is then known to mean "not done yet". The gateway cannot find out by itself what a tool means.
  Its log names, when it starts, the tools that change something and have none.
- **If the tool's answer has no field that shows it, there is nothing to name.** Then change the tool: `{"address": "…"}` is one line, and it was enough for the model to notice.
- Over HTTP the agent's code gets 202 or 422 and has to pass that on in words, because a model does not see the code. Since [ADR-0055](0055-the-gateway-looks-before-it-answers.md) the words are in a header.
- A part of the work is open and not failed. The answer names the parts, and the agent can read them.
- An agent whose code takes 422 for a crash now sees one where it got a 200 with `ok: false`. It gets it only for a tool whose configuration names `failed`.
- `claimed_action` decides less than before when a phrase has no subject ("has been refunded"). Write it with who did it: "I've refunded", "your refund has been".
