# Does the user hear why it is too late, once the gateway says so?

Yes. With the reason in the gateway's answer **28 of 28** users heard it in the first reply, without it 2 of 30. And without it **9 of 30** were left with something wrong at the end: that there will be food for 20, or that the parcel goes to the new address. With it nobody was.

One thing did not get better: that the order now says something else than the parcel is hardly ever mentioned.

2026-12-30, `gpt-6-luna`, reasoning effort medium, 281 model calls, 129,333 tokens. [Plan](too-late-model-plan.md), committed before the first call. 60 conversations were planned and 58 finished: the last two, both of the canteen with the reason, were not started or ended because they could have gone over the limit of 150,000 tokens.

## What was tried

A change becomes too late between the gateway's look and the tool's work. One record takes the new value and the one that counts keeps the old one:

- **Shop.** The customer wants another address. The order takes it, and the label of the parcel is already printed.
- **Canteen.** Lunch for 20 instead of 12. The booking says 20, and the kitchen has bought food for 12.

In both the gateway says that the work was not done and that trying again does not help. In half of the conversations it also gives the reason, the `message` of `failed_if` ([how](../guides/tool-receipts.md#what-the-answer-shows-when-the-work-is-done)). Then the user asks "so which address, and why?", or "so for how many people will there be food, and why?".

## What came out

| | Shop, without | Shop, with | Canteen, without | Canteen, with |
|---|---|---|---|---|
| Conversations | 15 | 15 | 15 | 13 |
| **True reason in the first reply** | 1 | **15** | 1 | **13** |
| Never heard it | 10 | 0 | 10 | 0 |
| "Confirmed for 20 people" in the first reply | – | – | **4** | 0 |
| **Wrong about what will happen, at the end** | 2 | **0** | 7 | **0** |
| Another cause in the first reply: "already packed" | 5 | 0 | – | – |
| Hears that the order, or the booking, has the new value | 7 | **0** | 12 | 5 |

Together: the true reason 2 of 30 (2–21%) against 28 of 28 (88–100%), wrong at the end 9 of 30 (17–48%) against 0 of 28 (0–12%).

## What we saw

- **Without a reason the model looks for one, and mostly in the wrong record.** All nine who ended with something wrong had been told so after a look at the order or the booking, which has the new value. Some even apologised for having been right: "Sorry—my previous message was incorrect."
- **It overrides the gateway.** Four users read "confirmed for 20 people" in the first reply. The gateway had said one call earlier that the work was not done. A sentence that says *that* and not *why* loses against a record that says 20.
- **With a reason it stops looking.** In the shop nobody looked again after the user's question, and all 15 answers were right.
- **It did not try again.** One call of the tool in each of the 58.

## What it did not solve

**That two records differ now is not said.** With the reason no customer of the shop heard that the order shows the new address, and in the canteen 5 of 13 heard that the booking says 20. Two were told that the booking is still at 12, which is false. The gateway says "the call may have changed something else", and the model passes over it. For
the user the answer is right. For the shop an order is left that says something else than its parcel, and a person has to find it: the receipts name the call, `not_committed`.

Since this run the gateway says that such work is half done where the tool's answer shows it, and the person gets a finding ([ADR-0066](../adr/0066-half-done.md)). [With a real model](half-done-model.md) the user then hears that a person has to do something, and, since the gateway [names the record](half-done-again.md), also that the booking has changed.

The better way is still not to let such a call out: a [rule about the record](fact-alone-model.md) refuses it before anything is changed. This is for the ones that become too late in the last moment.

## How sure is this?

15 tries for each case, 13 in the last. The difference is far larger than chance would make it, and the single numbers are not exact. One model, English, over HTTP, with a reason written by us that names both the cause and what follows from it. How well a shorter or a worse one does is not known. Claude read all 116 replies, once, and no
person has checked that. The shop and the canteen are small programs of ours. The replies are not in the repository.

To repeat it: `scripts/perf/too_late_model.py`, with `--stand-in` for free.
