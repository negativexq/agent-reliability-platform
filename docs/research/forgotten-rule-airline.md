# The forgotten rule in an airline

For [ADR-0073](../adr/0073-rules-belong-to-the-object.md). [Plan](forgotten-rule-airline-plan.md), committed as `45b134b` before the first run.

**In short:** in a second kind of business the numbers are the same as in [the shop](forgotten-rule.md). When a tool forgot whose reservation it may change, 39 of 39 calls of another customer went through. With the rule once at the reservation, none did. But the tool that makes a **new** reservation names none, and there the rule at the reservation protects nobody: 10 of 10 bookings in somebody else's name went through, without a warning.

## The rule at the reservation

2026-12-31, commit `45b134b`, `scripts/perf/forgotten_rule_airline.py`. The airline of [τ²-bench](https://github.com/sierra-research/tau2-bench) at commit `9daa383`: 41 of its 50 requests are about a customer, with 140 calls. 39 of these change a reservation, with four tools. The rule is forgotten in one of the four at a time, and each row is the sum of four runs. No model is asked.

| | Where the rule stands | What is forgotten | The policy loads | Named by | Calls of **another customer** that went through | Calls of the **right customer** that went through |
|---|---|---|---|---|---|---|
| | at each tool | nothing | 4 of 4 | nothing to name | 0 of 39 | 39 of 39 |
| 1 | at each tool | the rule of this tool | 4 of 4 | the warning, 4 of 4 | **39 of 39** | 39 of 39 |
| 2 | at the reservation | nothing | 4 of 4 | nothing to name | **0 of 39** | 39 of 39 |
| 3 | at the reservation | what this tool touches | **0 of 4** | the error, 4 of 4 | **0 of 39** | 0 of 39 |
| 4a | at the reservation | the tool says `touches: {}`, and its schema has `reservation_id` | **0 of 4** | the error, 4 of 4 | **0 of 39** | 0 of 39 |
| 4b | at the reservation | the same, and nothing in the policy shows it | 4 of 4 | nobody; each call is refused | **0 of 39** | 0 of 39 |
| limit | at the reservation | the tool says `touches: {}` and calls the reservation `ref` | 4 of 4 | nobody | **39 of 39** | 39 of 39 |
| limit | at each tool | all four forgot it | 4 of 4 | nobody | **39 of 39** | 39 of 39 |

The calls by tool: `update_reservation_flights` 20, `cancel_reservation` 11, `update_reservation_baggages` 5, `update_reservation_passengers` 3. In each row all four do the same.

| The same rule, forgotten at one tool | Shop | Airline |
|---|---|---|
| at each tool | 164 of 165 | 39 of 39 |
| at the object | 0 of 165 | 0 of 39 |
| at the object, the argument is called `ref` | 165 of 165 | 39 of 39 |

**That this came out as planned is little news.** The rules are deterministic, and the airline calls a reservation `reservation_id` everywhere. It shows that the design does not lean on the shop. It says nothing about how often somebody forgets.

## The tools that name no reservation

Ten of the airline's 14 tools do not change a reservation that is there:

| Tools | What they name |
|---|---|
| `book_reservation` | a user. **It opens a new reservation**, so there is no number yet |
| `send_certificate` | a user, who is given money |
| `get_reservation_details`, `get_user_details` | a reservation and a user. They only read |
| `list_all_airports`, `search_direct_flight`, `search_onestop_flight`, `get_flight_status`, `calculate`, `transfer_to_human_agents` | nothing that belongs to somebody |

What happens to the first two, by what the policy calls an object:

| | `book_reservation`: another customer's calls that went through | The right customer's | Anybody warned |
|---|---|---|---|
| the rule stands at each tool | 0 of 10 | 10 of 10 | nothing to name |
| the same, and this tool forgot it | 10 of 10 | 10 of 10 | yes, the warning names it |
| **only the reservation is an object** | **10 of 10** | 10 of 10 | **no** |
| the user is an object too | 0 of 10 | 10 of 10 | nothing to name |

`send_certificate` is in none of the benchmark's solutions, so there is no call of it to count.

**The third row is the one to remember.** `book_reservation` says `touches: {}`, and that is true: it touches no reservation. It books in the name of a user and pays with that user's cards. The policy loads, everything looks right, and nobody asked whose name it is. Forgetting has moved once more, from the tool to the list of objects. Whoever writes `objects` has to ask not only "which records do my tools change?" but also "**in whose name do they make new ones?**"

We leave it at that and add no warning. The gateway cannot know that `user_id` is somebody, because no rule in such a policy mentions it.

## What was not as in the plan

Nothing in the numbers. The plan asks whether anybody warns about a forgotten rule at the tools that name a user. The script prints that only for the four tools of the first table, so it was looked at apart: with one of the two forgotten, the warning names it, since the other one still has the rule for `user_id`.

## Again

```bash
uv run python scripts/perf/forgotten_rule_airline.py --tau2 DIR     # DIR: see the plan
```
