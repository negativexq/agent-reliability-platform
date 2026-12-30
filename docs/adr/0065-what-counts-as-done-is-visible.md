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
