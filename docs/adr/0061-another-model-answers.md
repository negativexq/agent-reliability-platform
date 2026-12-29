# ADR-0061: Another model answers under the same version

**Status:** accepted, built 2026-12-29 · **Date:** 2026-12-29 · **Extends:** ADR-0018, ADR-0020, ADR-0050

## Context

A version of an agent is tested, approved and released with the model that answered then. The version cannot be changed afterwards. What answers can:

- **The provider lets a name point to a newer model.** The page of [GPT-4o](https://developers.openai.com/api/docs/models/gpt-4o) lists the dated model behind the short name; who asks for the short name gets the next one on the day it moves.
- **A router** in between takes a cheaper model, or another one while the first is down.
- **Somebody changes a setting on the host**, and registers no version for it.

It makes a difference. [Chen, Zaharia and Zou](https://arxiv.org/abs/2307.09009) asked GPT-4 the same questions about prime numbers in March and in June 2023: 84% right, then 51%, under the same name.

The platform had the answer in its hands and said nothing. OpenTelemetry has [two names](https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/) for this, the model that was asked for and the one that answered. Traces carried both, and the version's page showed what somebody had typed in when it was registered.

## Decision

**What answers in production is compared with what answered in the version's own tests.** No list of models to keep, and nothing to configure: the tests are where it was settled which models are meant.

- **Pairs.** From each model call: which model was asked for, and which one answered. The traces of the evaluation runs give the tested pairs, those of production the others.
- **Two things are new,** and they have different causes:
  - *The agent asks for a model it never asked for in its tests.* The change is at the agent: a setting, or a stand-in that nobody tried.
  - *The same name is answered by another model.* The change is behind the agent, and nobody there may know of it. It is judged for each name, so a small model that answers in the place of the big one is found although both were tested.
- **Without tests** nobody has said which models are meant. Then only the second is told, against what answered before.
- **A finding** (`model_changed`) for the version, high when it was tested and medium when not. It names the model, the one that was there before, which of the two causes it is and the first trace. More models join it while it is open. Each pair is told once, so a resolved finding stays resolved.
- **Tests again, and it is known.** They are answered by the new model too. The finding is no judgement on the model: it says that the results on file are about another one.
- **A model call belongs to the agent it names.** Two agents can write to one trace (ADR-0050) or come in one batch from a Collector, and neither gets the other's model.
- **A trace may turn out to be a test's.** An agent that exports its own spans opens the trace before the execution takes it over. While an execution runs that began before the trace, the look waits.
- **The console** shows the models of a version on the agent's page: who answered, whether in its tests, and since when in production.
- **At most 100 pairs for a version.** Whoever may send traces can also make names up.

## What it does not say

- **It believes the trace.** The names are what the agent's library reports. A provider that answers with the same name and other weights is not seen. OpenAI's `system_fingerprint` also changes when only the setup of its servers does, so it would raise alarms about nothing.
- **Not whether the new model is worse.** The tests say that.
- **A library that reports one name** (OpenInference: the model that was used) shows a change, and cannot say on which side it was.
- **A name written in two ways is two names**, for example with and without the provider in front. If tests and production use different libraries, that can open one finding too many, once.
- **A trace that names no registered version** is not looked at, because there is nothing to compare it with.
- **Tests that come later judge nothing afterwards.** What production did before is on the version's page, without a finding.
- **It stops nothing.** The version runs on with the new model until somebody decides.

## Tried

**With an agent that really runs** ([the agent and the provider](../../scripts/perf/desk_agent.py), [the trial](../../tests/browser/test_another_model.py)): the help desk of an office building, built with PydanticAI, which writes its own OpenTelemetry spans and asks over
HTTP. The provider is a small server of ours, because no real one moves a name on request, and its models are scripted: the older one calls the person on duty when water runs, the newer one only writes a ticket. So the last column but one shows that the tests are asked again, not how
good any real model is.

| What happened | What the platform said |
|---|---|
| Three tests with the old model | 3 of 3 passed, no finding |
| Production with the old model | nothing |
| The provider lets the name point to the newer model, the agent is not touched | high: *desk-model-2026-11-20 answers under version 1.0.0, not desk-model-2026-05-01* |
| The first model is down, and the agent asks its stand-in | the same finding, now with the stand-in: a model it was not tested with |
| The same three tests of the same version | 2 of 3: "Water runs from the ceiling" no longer calls anybody |
| A version without tests, and the name moves | medium, against what answered before |

**What the first design got wrong.** It gave all model calls of a batch to the agent that was named first. With two agents in one trace, the caller would have been accused of the other's model. Now each call is looked at on its own.
It also queued one look a minute for a pair. When a test and a real conversation came in the same minute, the real one could be lost.

**26 faults planted** in the code, one at a time. The first tests missed six. Five of them got tests and are caught now: among them agents with the same name in two workspaces, and spans that come without the agent's name. The sixth changes nothing one can see, because the
database statement checks the same thing again.

**Cost.** 0.9 ms more for each trace of ten steps with four model calls (22.3 ms instead of 21.3, 700 of each in turn). Reading the models of 5,000 test executions takes 0.11 s, once for each new pair and when somebody opens the agent's page (0.16 s).

## Alternatives

- **Compare with the model that was typed in at the version.** It is free text, often the short name, and often empty.
- **A list of allowed models.** Exact, and one more thing to keep. The tests are that list already.
- **Block the call.** The model proxy could. It only sees what is asked for before the answer, and an agent without a model does not help a customer.
- **Compare the answers instead of the names.** That finds other weights under the same name too. It needs the same questions asked regularly, at a cost; scheduled evaluation runs do that, and [steadiness](0057-the-same-request-in-other-words.md) says how much is chance.
