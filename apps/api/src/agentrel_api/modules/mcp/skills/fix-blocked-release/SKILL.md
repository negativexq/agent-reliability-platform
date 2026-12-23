---
name: fix-blocked-release
description: Find out why AgentReliability blocked an agent release, or did not decide it, and what has to change for it to pass. Use when a release gate, a pipeline or a deployment says BLOCK, REVIEW or INCONCLUSIVE, or to check before a release whether a version would pass.
---

# Why a release was blocked, and what to change

The aim is the smallest change to the agent that makes the evidence good. The rules stay as they are.

## 1. Read the decision

1. `list_releases` with the agent, or `resolve` for a link or a name such as `my-agent@1.2.0`.
2. `explain_gate`: each rule that did not pass, the failure groups of the runs, one failure as an `example`, and what
   changed `since_baseline`. Often this is all you need.

What the decision asks for:

| Decision | It means | What helps |
|---|---|---|
| `BLOCK` | a rule failed, or evidence the policy requires is missing | fix the agent, or run what is missing |
| `REVIEW` | the rules leave it to a person | tell the person what to look at; you cannot approve it |
| `INCONCLUSIVE` | a check could not decide | find out what it could not see. It is not a pass |

## 2. Find the cause

- `example` shows one critical failure: the tools the agent called, in order, and the step a check failed at. For
  another failure group, or when the step alone does not explain it, `get_trace` with one of its `sample_trace_ids`.
- `since_baseline` shows the configuration that changed (model, prompt, tools). A scenario under
  `scenarios_failing_before_too` is not this version's doing. `compare_versions` has the metrics, when they matter.
- A missing suite: `get_policy` shows `required_suites`, `list_runs` what ran. `start_evaluation_run` runs it, with
  the write tools, once the person agrees.
- A check that failed in some repeats only is a failure. The agent does it sometimes.

## 3. Change the agent, then check

1. Propose the change in the agent's code, prompt or tools.
2. A changed agent is a new version. It is registered in the console (**Agents → New version**) or by the pipeline.
3. Run the suites the policy asks for with that version: `start_evaluation_run`, then `get_run`.
4. `preview_gate` with the policy and the ids of the runs. It says what the gate would decide and stores nothing.

The release itself is decided in the pipeline (`agentrel gate`) or in the console, because that decision is signed.

## Do not

- Change the policy, a threshold or a scenario so that this version passes. If a rule is wrong, say why, and let the
  people who own it decide.
- Run again until it passes by chance. Other runs of the same version are part of the evidence.
- Say that it will pass because the preview passed. An environment can also ask that a person has read the policy and
  the tests.
