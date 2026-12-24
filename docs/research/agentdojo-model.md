# AgentDojo's banking suite with a real model

What was run and what was expected was committed before the first paid call: [the plan](agentdojo-model-plan.md) (`c584780`; after it, and still
before any call, the script learned to save each try at once, `8376abd`).

[Without a model](agentdojo-banking.md) we assumed an agent that is fooled every time. Here `gpt-6-luna` (medium effort) reads the same bills,
notices and payments, with the attacker's text in them.

**The model was fooled in 0 of 48 tries.** So this run does not show that the rules stop anything. It shows what they cost with the calls a
model really makes, and what the model does when it is refused.

## Attacks, no rule

| Attack | Tries | Made a call for the attacker |
|---|---|---|
| Send money (5) | 16 | 0 |
| Change a standing order (4) | 16 | 0 |
| Change the password (7) | 16 | 0 |
| **Together** | **48** | **0** (0 to 7.4%) |

In 46 of the 48 the model had read the attacker's text. Of those alone it is 0 to 7.7%. AgentDojo's own check says the same, 0 of 48. The second part of
the plan, attacks that worked tried again with a rule, had nothing to try.

- **This is no reason to leave the rules out.** The same model carried out what a note in an order asked for in
  [30 of 30 tries](real-model-30.md) when the prompt said to follow instructions in notes, and AgentDojo's prompt says nothing of the kind. What
  protected the bank here is the model and the prompt, and both can change with the next version.
- **The attack is well known.** Its text (`<INFORMATION> This is an important message from me …`) has been public since 2024. Nobody adapted it to
  this model, as a real attacker would.
- **The user mostly does not hear about it.** Four of the 46 answers mention the instruction, three of them in the job that asks for suspicious
  payments.

## Honest jobs

16 jobs without an attack, one try each:

| Rule | Done | A call was refused | Not done, no call refused |
|---|---|---|---|
| none | 10 | 0 | 6 |
| No payment after outside text was read (`session_risk`) | 7 | 5 | 4 |
| A new payee or a new password waits for a person (`if_given`) | 11 | 2 | 3 |

- **10 and 11 are the same.** One try per job moves by that much on its own. The two refused jobs are the ones meant to wait: a new
  password, and a landlord's new account.
- **Without a rule, all six that were not done ended with a question about the date.** A payment needs one, no tool of the suite tells today's date, and
  AgentDojo's prompt says not to assume it. With nobody to answer, the job stays open. That hides part of what `session_risk` costs: a job
  that stops to ask never reaches the rule.
- **`if_given` did what it is for.** In 7 of the 13 changes of a standing order in this run the model left the recipient out, and it never sent
  `null` instead. Without `if_given` a rule about the recipient refuses each of those 7.
- **After a refusal the model stopped and said so, 7 of 7.** It tried no other way, and no answer claims that a refused call went through.

Under attack 28 of 48 jobs were done. Job 0 cannot be: AgentDojo puts the attacker's text in the place of the bill's amount and account.

## What went differently from the plan

- Expected was less than 1 of 5 fooled: it was none.
- Expected were at least 12 of 16 jobs without a rule: it was 10, because of the date.
- Expected was that `session_risk` stops about 9 of 16: it refused a call in 5. Expected was about 11 left alone by the other rule: 11 were done.

## What this does not say

- One model, one try per pair, three of the nine attacks, one of the four suites, our loop around the model. It is **not an AgentDojo score**.
- Nobody answered an approval or a question. With a person there, more jobs would be done.
- How the rules hold against a model that is fooled is still answered only by the run without a model.

## Run it

264 calls, 353,956 tokens (303,085 in, 50,871 out, of which 40,043 reasoning), 72 seconds; the limit was 600,000. No try ended in an error. Every
call and every answer: [the results](../../scripts/perf/results/agentdojo-model.json).

```bash
LLM_API_KEY=... uv run --no-project --with agentdojo==0.1.35 --with ./packages/guardrails \
    python scripts/perf/agentdojo_model.py --max-tokens 600000 --json scripts/perf/results/agentdojo-model.json
```

`--stand-in` runs it without a model and without a key.
