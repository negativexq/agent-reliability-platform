# ADR-0065: What counts as done is visible

**Status:** accepted, built 2026-12-30 · **Date:** 2026-12-30 · **Extends:** ADR-0040, ADR-0054, ADR-0063

## Context

[ADR-0063](0063-the-record-the-next-step-reads.md) lets the record that the next step reads say whether a call is done. Three things were left open. All three were seen without a model, with `scripts/perf/label_check.py`:

1. **The right record is configured, and nobody reads it.** With an `answer` and a `reconcile`, but without `decides`, the record is not read once the answer shows the work. The label is printed, the order takes the new address, the parcel does not: a wrong "done" in 20 of 20. Nothing says so.
2. **A tool without `answer` and `decides` is done with every good answer, also `{}`.** Only one line in the gateway's log says so. Who reads the console or decides about a release does not see it.
3. **A rule needs an argument.** "Only while the label is not printed" is about the order and not about anything in the call. It could be written only with an observer that makes a list with the order in it.

None of the three is a wrong decision of the gateway. In each, a person has set something up and is not told what it means.

## Decision

**1. The gateway says at its start which records it will not read.** For a tool that changes something:

| It has | The log says |
|---|---|
| `answer` and a `reconcile` that could decide, `decides` not written | once the answer shows the work, the record is not read |
| neither `answer` nor `decides` | any good answer counts as done; and if there is a `reconcile`, it is not read then |
| `decides`, `true` or `false` | nothing about the record: somebody has thought of it |

A tool is in one line at most. Nothing about the calls changes. It is a line and not an error, because an answer can be enough: a tool that returns the row it wrote, and the next step reads that row. The same goes for `refresh: never` with facts.
A GET route is in neither line: it has no work to do, and `answer` and `decides` are refused for it.

**2. The platform is told which tools have no proof.** Every checkpoint carries `work_not_shown` with two lists: `tools`, which change something and have neither `answer` nor a record that decides, and `not_labelled`, MCP tools without a proof of which the policy does not say whether they change something.

- **An empty list is sent too.** "There is none" and "nobody said" are different answers, and only the first is good news. On the platform the column is `NULL` for the second.
- **The last checkpoint counts.** If an older gateway comes back, what the newer one said is no longer known.
- **It is no finding.** Nothing happened; it is how the gateway is set up. The page shows it, and the rule below can stop a release with it.
- **A release policy can ask for it:** `evidence.require_work_shown`, off by default. A tool in the first list fails the rule. No gateway, a gateway or a running copy that did not say it, or a tool in the second list is missing evidence. A copy that never sent a checkpoint has answered no agent and is left out.

An older platform refuses a checkpoint with a field it does not know. Until now such fields were sent only by who used them; this one is in every checkpoint. **So the platform has to be updated before the gateways.** Tried with the model of commit d1d570f: refused as `invalid_payload`, while a checkpoint of an older gateway is taken by the new platform.

**3. A condition can be about a fact alone.** `fact`, `op` and `value` without `arg`:

```yaml
constraints:
  - {fact: "shipments.{order_id}.label_printed", op: eq, value: false, message: the label is printed}
```

- **Not known is never a yes.** A fact that was not observed, that is `null`, or that is of another kind than the value cannot be told, and the call is blocked. The kind matters most for `ne`: a record that writes `"true"` would otherwise differ from `true`, and the call would go.
- **The reason keeps "no" and "not known" apart.** The policy's `message` is shown when the record says no; otherwise the reason is `cannot verify`. What the fact is instead is not told: the gateway may have read a record that the agent has not.
- **What has no meaning is an error when the policy is loaded:** `if_given`, `every`, `some` and `total` without `arg`, `value: null`, an empty list, an order between things that are no numbers.
- **An approval has to bind the arguments that say which record it is.** `bind` needs `folder_id` when the condition looks at `folders.{folder_id}.visibility`. Otherwise a yes for one folder would do for another.
- **It is read like every other fact.** `refresh: before_change`, the warning about old facts, the note that an earlier answer no longer fits, and reading only what a call needs all see it.
- **Every place that went by `arg` was gone through:** the engine, approvals, the Cedar export, the agent contract with its cases, mutants and coverage, and the gateway's notes. Platform, console and scenario mutations show or pass the policy on and needed no change.

The digest of a policy without such a condition stays what it was, so approvals, receipts and releases that name one still fit.

## What else could have been done

- **Reading the record always, without `decides`.** It would close the first gap for everybody, for one more read per call, and turn answers that are enough into "not shown yet" where the record lags. Who sets it up knows which of the two it is.
- **A finding for each tool without a proof.** A finding is about something that happened. This would open one for every setup and be closed unread.
- **`exists` and `is_false` as operators of their own.** A second language for what `eq` and `value` already say.
- **A small expression language**, `label_printed == false and weight < 30`. Two conditions already say that, and an expression could not be exported or given a case.

## Tried

Without a model first. The shop of ADR-0063 again, with the new condition in place of the observer's list (`scripts/perf/label_check.py`, setting 5), 20 tries for each of the tool's two answers:

| Label | The agent hears | Order and parcel differ |
|---|---|---|
| none | 40 of 40 "done", signed `committed` | 0 |
| printed before | 40 of 40 refused, and the order is untouched | 0 |
| printed between the check and the change | 0 of 40 "done": all 40 "not done", signed `not_committed` | 40 |

Median per call: 9 ms with the look before and after, 4 ms for a refusal.

**111 new tests**, the gateway's over HTTP and MCP. For the condition: the label is `true`, `false`, `null`, missing, `"false"` or `0`; the record answers 503, 404, a list or HTML, or not in time; the label is printed between two calls; and an account under a legal hold is not removed, which has no order and no
amount. The Cedar export decides as the engine does for every operator with every kind of value on both sides. **41 faults planted in the code of all three parts, one at a time.** 32 were caught at once. Of the other nine, five got a test, three were in code that was not needed and is gone, and one changes nothing.

**With a real model** ([report](../research/fact-alone-model.md), 80 conversations): with a printed label and no rule all 10 customers were left to believe that the parcel follows, with the rule none of 10. When the record could not be read, 20 of 20 heard that it cannot be verified, and none a reason that nobody had given. When the label was printed in between, nobody
heard "done", but 4 of 10 never heard why. The gateway knew which field it was and did not say so. Since then `failed_if` takes a `message`, as a constraint does, and the agent gets it after the gateway's own sentence. It is written by whoever sets the gateway up, because a field's name is not a reason. The receipt stays as it was. 8 faults planted in that code are all
caught, one of them after a test was added.

**The same model with that `message`** ([report](../research/too-late-model.md), 58 conversations, a shop and a canteen): 28 of 28 users heard the reason in the first reply, 2 of 30 without it. 9 of 30 ended with something wrong without it, and none with it.

Not tried: with a real shipping system, and with a policy that somebody else wrote.

## What it does not do

- **It compares a fact with a fixed value.** Not two facts with each other, and no dates: a date is a text. The observer can write a number or a yes or no.
- **The observer is still needed.** The gateway does not know where in an answer a fact is. It is two lines now and decides nothing.
- **A label printed between the look and the writing gets through.** Only the shop itself can close that. With `decides` nobody is told "done".
- **That two records differ now is hardly ever passed on.** The order has the new address and the parcel the old one. The gateway says that something else may have changed, and 5 of 28 users heard of it. Since [ADR-0066](0066-half-done.md) it says so for certain where the tool's `answer` shows it, and a person gets a finding. [Measured](../research/half-done-again.md): since it also names the record it has read, 25 of 25 hear of the change at once.
- **The reason for "too late" is only as good as the one who writes it.** Without a `message` the agent hears that the record rules the work out, and not why. The gateway's log does not name such a rule. An older gateway does not start with a `message` in its configuration.
- **The log and the page name what is set up, not whether it is right.** A record that decides and is the wrong one is in neither list.
- An older gateway, platform or CLI does not load a policy with such a condition: `arg` is missing for it. Update them first.
