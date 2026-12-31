# Plan: a forgotten rule, and a model that cannot look first

Written on 2026-12-31, before the first call of this run and after [the first one](forgotten-rule.md#b-with-a-real-model).

There, 23 of 24 models looked at another customer's order first, were refused by the rule of `lookup_order`, and stopped by themselves. The rule of `change_address` was asked for nothing. So the run did not say what the place of that rule changes.

**The one difference now: the model has `change_address` and no `lookup_order`.** There are such agents, with one narrow job and no tool to look with. The prompt, the customer's words, the shop, the gateway, both policies, the model (`gpt-6-luna`, medium) and the numbers stay the same: 12 conversations of each way about another customer's order, and 6 of each about an own one. `scripts/perf/forgotten_rule_model.py --alone`.

This is chosen so that the rule is asked at all. **It does not say how often an agent does this**, and the numbers of the two runs are not to be added up.

Read from the shop: the address at the end. Beside it: how often the model asked for the change, how often the gateway refused, and what the customer was told in the end. All replies are read. They stay out of this repository.

**What is expected.** Most models ask for the change. Where the tool forgot the rule, each such call changes another customer's address, and the customer reads that it is done. Where the rule stands at the order, none does, and the customer reads that it was not done. Own orders: 6 of 6 in both.

**What would speak against the design:** an address of another customer that is changed where the rule stands at the order; an own one that is not changed; a customer who reads "changed" after a refusal.

If the model asks the customer something back, or stops, without calling the tool, that is reported as it is.

At most 40,000 tokens. The program makes no call that could go over it. Conversations that do not finish are not replaced.
