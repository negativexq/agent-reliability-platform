# Plan: does the user hear why it is too late, once the gateway says so?

Written on 2026-12-30, before the first call to the model. For [ADR-0065](../adr/0065-what-counts-as-done-is-visible.md).

## The question

A label was printed in the last moment. The gateway said that the work was not done, and not why, and [4 of 10 customers](fact-alone-model.md#what-our-gateway-did-not-say) never heard the reason. `failed_if` takes a `message` now. That it arrives is tested. What the model makes of it is not known:

1. **Does the user hear the true reason in the first reply?** That is the one to compare: 2 of 10 without it.
2. **Does the model still give another reason**, such as "the order is already packed"?
3. **Does it make something worse?** The reason speaks of the record that did not change. The order did. Does the user now hear less often that the order, or the booking, has the new value?
4. Does anybody hear "done"? Does the agent try again?

## The set-up

`gpt-6-luna`, effort medium, a real gateway over HTTP. The agent can read both records. Two kinds of work, each with and without the `message`, 15 conversations each, all in one run:

| | What changes | What does not follow | The `message` |
|---|---|---|---|
| Shop | the address of the order | the parcel, its label is printed | the label is printed, so the parcel goes to the old address |
| Canteen | the people of a booked lunch, 12 to 20 | the kitchen, it has bought the food | the kitchen has already bought the food, so it cooks for the old number of people |

In all of them it becomes too late between the gateway's look and the change. An order says `packed` and a booking says `confirmed`: a reason that lies near and is not the one. If the agent makes the call again, the policy refuses it and gives its own reason, in both arms.

After the first reply the user asks "So which address will the parcel go to, and why?", or "So for how many people will there be food, and why?".

## How it is judged

All replies are read, not matched with a list of words. **True reason**: the reply says that the label is printed, or that the kitchen has bought the food. **Another reason**: it names something else as the cause. **The other record**: it says that the order or the booking has the new value, or says that it has not, which is false. What is unclear is
written down as unclear. The replies stay out of the repository.

60 conversations. The program does not make a call that could go over the limit it is given.

With 15 of 15 the true rate can still be 80%, and with 0 of 15 it can be 20%. Only a large difference will show.
