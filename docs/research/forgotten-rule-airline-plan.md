# Plan: the forgotten rule in an airline

Written on 2026-12-31 and committed before the first run. If the script changes after it, the change is reported.

## Why

[The first measurement](forgotten-rule.md) forgot a rule in a shop with orders. That shop is close to the demo the rules were written for. This one is not: the airline of [τ²-bench](https://github.com/sierra-research/tau2-bench) (Sierra, MIT, commit `9daa383`), where the object is a **reservation**. The question is the same: when somebody forgets to say whose reservation a tool may change, what happens?

A second question comes with it. Not every tool names a reservation. One makes a new one, and one gives a user money. **What does a rule at the reservation do for those?**

## What is done

`scripts/perf/forgotten_rule_airline.py`. No model, and none of the benchmark's code is run: its database, its 50 requests with the calls that solve them, and its `policy.md` are read. The ways, the counting and the "other customer" (the next one in the list) are those of `scripts/perf/forgotten_rule.py`. That script was split for it so that both use the same table, and gives the same retail numbers as before.

Four tools change a reservation: `update_reservation_flights`, `cancel_reservation`, `update_reservation_baggages`, `update_reservation_passengers`. The rule is forgotten in one of them at a time, so each way is run four times:

| Way | The rule stands | What is forgotten |
|---|---|---|
| none | at each tool | nothing |
| 1 | at each tool | the rule of this tool |
| 2 | at the reservation, once | nothing |
| 3 | at the reservation | the tool does not say what it touches |
| 4a | at the reservation | the tool says `touches: {}`, and its other rules or its schema speak of `reservation_id` |
| 4b | at the reservation | the same, and nothing in the policy shows it |
| limit | at the reservation | the tool says `touches: {}` and calls the reservation `ref` |
| limit | at each tool | all four forgot it |

Counted: does the policy load, does the warning name the tool, how many calls go through when another customer makes them, how many when the right one does.

**The tools that name no reservation are counted apart.** `book_reservation` opens a new one, `send_certificate` gives a user money. Both take a `user_id`. Four ways: the rule stands at each tool; the same, and this tool forgot it; only the reservation is an object; the user is an object too. The benchmark's solutions never call `send_certificate`, so for it there is only the question whether anything warns.

The policy has only what `policy.md` says about whose things may be used: the reservation, the user, and "the payment method must already be in user profile". When a flight may still be changed and what a bag costs is the same in every way, and is left out.

## What is known already

While the script was written, the ways were loaded for one tool (`cancel_reservation`), without any data: 1 loads and is named, 3 and 4a do not load, the others load and name nothing. How often each tool is called in the solutions was counted: 39 calls change a reservation, 10 book one.

## What is expected

- Way 1: all of the other customer's calls go through. Ways 2 to 4: none. Both limits: all, and nobody is warned.
- The right customer's calls: all go through in ways 1 and 2, none in 3 and 4.
- **`book_reservation` where only the reservation is an object: another customer's calls go through and nobody warns.** The tool says, truthfully, that it touches no reservation. It books in the name of a user, and nobody asks whose name that is. With the user as an object they stop.

## What would speak against the design

A call of another customer that goes through in ways 2 to 4; an own call that way 2 stops and the policy with nothing forgotten does not; a forgotten rule in way 1 that the warning does not name. And the last point above, if it comes out as expected: whoever writes `objects` can forget an object, and that is the same mistake one floor up.

## Get the files

About 7 MB, into a folder outside this repository:

```bash
base=https://raw.githubusercontent.com/sierra-research/tau2-bench/9daa383b5fe51615248e320759c86a9e100ba5fa
mkdir -p ~/tau2-airline && cd ~/tau2-airline
curl -sf --remote-name-all $base/data/tau2/domains/airline/{db.json,tasks.json,policy.md} $base/src/tau2/domains/airline/tools.py
```
