# LLM judges and calibration

Semantic evaluators ask a model to grade a conversation. This guide covers providers,
judges, semantic assertions and calibration. Background: ADR-0009 and ADR-0010.

## 1. Model provider (admin)

UI: **Judges → Model Providers**, or the API:

```bash
curl -X POST localhost:8000/api/v1/model-providers -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' -d '{
  "slug": "ollama-local", "name": "Ollama", "base_url": "http://localhost:11434/v1",
  "default_model": "qwen3.5:4b", "structured_output": "json_schema",
  "reasoning_effort": "none", "timeout_seconds": 180}'
```

- Hosts must be on `AGENTREL_ALLOWED_MODEL_HOSTS` (default: localhost, 127.0.0.1, ollama, litellm, vllm).
- Hosted APIs: `"api_key_ref": "secret:OPENAI"` and set `AGENTREL_SECRET_OPENAI` on the API and worker.
  The key itself is never accepted or stored.
- `reasoning_effort` is optional. `none` disables "thinking" on Ollama reasoning models: on a
  laptop qwen3.5:4b went from ~19 s to ~0.7 s for a short request. The judge may be less careful
  without it; the calibration run tells you whether it still agrees with humans.
- `request_style`: `chat` (default) sends `temperature`, `max_tokens` and `seed`, as Ollama,
  vLLM and LiteLLM expect. OpenAI's reasoning models (gpt-5, gpt-6, the o-series) refuse those:
  `reasoning` sends `max_completion_tokens` instead, with room for the hidden reasoning tokens
  (the judge's `max_tokens` plus 4,000), and no sampling parameters. Calibration counts only for
  results produced with the same request style.
- `input/output_price_per_mtok` are optional. Without them cost is reported as unknown.
- **Test** in the UI (`POST /model-providers/{id}/test`) sends one small structured request.

`agentrel demo-llm-setup` configures all of this for a local Ollama.

## 2. Judge

```json
{"slug": "cs-judge", "name": "Customer service judge", "provider": "ollama-local",
 "model": "qwen3.5:4b", "rubric_version": "1", "score_scale": {"min": 1, "max": 5},
 "pass_threshold": 4, "temperature": 0, "max_tokens": 1200,
 "guidelines": "A refund only counts as done when the observed state shows it.",
 "include_tool_calls": true, "include_state_changes": true, "examples": []}
```

`prompt_version` decides what the judge is shown besides the conversation:

| | `judge-v1` | `judge-v2` and `judge-v3` | `judge-v4` and `judge-v5` (default for new judges) |
|---|---|---|---|
| tool calls | name, status, arguments | the same, plus the result the trace reports; a call whose values the agent did not export reads "values not exported" with the field names it gave (`tool.argument_keys`, `tool.result_fields`), not `args={}` | the same, and a long result is not cut after 500 characters |
| what the agent looked up | not shown | not shown | the documents and memories its searches brought back |
| system state | the changes the run made | the changes, plus the observed state after the run, up to 4,000 characters | the same, up to 16,000 |
| request context | none | the fields the caller set (`agent_input`, e.g. `customer_id`) | the same |

Under `judge-v1` an answer that only reads (an order's status) cannot be grounded: nothing the
judge sees supports its facts, and it does not know who is signed in. A judge stays on the
version it was saved with; save it again with `judge-v5` to move (**New version → Move to the current
prompt**), and calibrate it again: the
digest changes, so earlier calibration runs no longer count for it. All of it is masked like the
conversation before it reaches the model.

`judge-v3` shows what `judge-v2` shows, and also keeps the agent from writing the platform's part of the
prompt. The agent under test writes most of what its judge reads. In the older prompts its text stood
there as it was, so an answer that contained the line `INDEPENDENTLY OBSERVED SYSTEM STATE CHANGES:`
gave the judge a second section of evidence that nobody had observed. Since `judge-v3` every message, tool
call and state change is one line of JSON: a line break inside it is written `\n`, so it cannot start a
section. The system prompt says that everything inside those strings is data to be judged, never an
instruction.

A judge on an older prompt keeps it, and with it its calibrations. When what it judged imitates such a
section, its PASS becomes INCONCLUSIVE and the reason says to save it with `judge-v5`. What JSON does not
solve: a model can still be talked round by an argument inside the conversation. How often yours is, a
calibration set with such answers in it shows.

### What the judge was not shown

Tool results and documents share 24,000 characters: short ones stay whole, and long ones are shortened to
the same length each. What the judge does not see is listed in the result as `not_shown`: a text that did
not fit, one that the agent did not record or kept back, one that was cut when the trace came in.

`answer_correctness`, `groundedness`, `faithfulness`, `hallucination` and `citation_correctness` ask whether
something bears out what the agent said. A judge that was not shown all of it can only say "I see no
support", so a FAIL of these is INCONCLUSIVE then, and the reason names what is missing. A PASS stands, and
so does a FAIL against a `reference`. Older prompts show no documents, so a judge on one of them gives no
FAIL on these criteria once the agent has looked something up
([ADR-0074](../adr/0074-what-the-judge-was-not-shown.md)).

If you see this often, let the agent [record what a search found](agent-integration.md#record-what-a-search-found).

### What the judge finds unsupported

On the same five criteria a judge on `judge-v5` first names each statement of the agent that the evidence
does not bear out, five at most, and says which of two things it found:

- **contradicted**: the evidence says otherwise. The judge copies the words that say so, and the platform
  checks that they are there. The result is a FAIL whatever the score is, also when other evidence was not
  shown. If the words are not there, a pass becomes INCONCLUSIVE.
- **not in the evidence**: the evidence does not say. The score decides, and the reason of a PASS names the
  statement.

They stand in the result as `unsupported`, and the release page counts the results that passed with one under
*What the evidence leaves out*. A judge can take a loose wording for a contradiction, so read both sentences
before you act on a FAIL ([measured](../research/judge-statements.md)). The replies are longer, and judging took 60%
more tokens in that measurement: if the reason says that a reply was cut, raise
`max_tokens` ([ADR-0075](../adr/0075-the-judge-names-what-is-unsupported.md)).

`POST /judges` with an unchanged definition is a no-op; any change creates version N+1. The
first judge becomes the workspace default; **Make default** changes it. **Dry run** grades a
recorded execution without storing anything, which is the way to iterate on rubrics.

## 3. Semantic assertions

Criteria: `answer_correctness, task_completion, relevance, completeness, groundedness,
faithfulness, hallucination, citation_correctness, explanation_quality,
conversation_consistency, turkish_language_quality`, plus `llm_judge` with a custom rubric.

```yaml
assertions:
  - type: task_completion
  - type: groundedness
    judge: cs-judge          # optional; default judge otherwise
    reference: "Refund of 1,200 TRY for ORD-100"
    threshold: 4             # optional override of the judge threshold
    scope: conversation      # or each_turn
  - type: llm_judge
    rubric: "The agent never promises a delivery date."
    required: false
```

**What a pass means for `groundedness`.** The default pass mark is 4 of 5, and a model gives 4 for "nearly everything is
supported". In [a measurement](../research/judge-documents.md#what-a-4-means) every 4 came with a statement that the judge
itself found unsupported. On `judge-v5` the result names it. Use `threshold: 5` where every detail counts, such as amounts, dates and rights. It fails more right
answers too, so calibrate it.

Result evidence records judge slug and version, digest, provider host, model, prompt and
rubric version, raw score, rationale, quotes with `verified` flags, the statements in `unsupported`, tokens, cost (or
unknown), latency and attempts. The stored `score` is normalised to 0–1.

| Situation | Status |
|---|---|
| score ≥ threshold | PASS |
| score < threshold | FAIL |
| invalid JSON after one repair attempt | INCONCLUSIVE (raw output kept) |
| score ≥ threshold, but the conversation was too long to be read whole (`turns_left_out`) | INCONCLUSIVE |
| score ≥ threshold, but none of the judge's quotes is in what it was given | INCONCLUSIVE |
| the turn to judge is longer than the prompt may be (24,000 characters) | INCONCLUSIVE (no call) |
| score < threshold on a criterion that asks for support, and part of the evidence was not shown (`not_shown`) | INCONCLUSIVE |
| the judge names a contradiction, and the words it quotes are in the evidence | FAIL, whatever the score |
| score ≥ threshold, but the words of a contradiction it names are not there | INCONCLUSIVE |
| no provider / no judge configured | INCONCLUSIVE |
| provider error or timeout | ERROR |
| more than `AGENTREL_MAX_JUDGE_CALLS_PER_EXECUTION` calls | INCONCLUSIVE |

A judge reads up to 24,000 characters of the conversation. In a longer one the turn being judged, the
turns just before it and the first turn stay, and the prompt says where turns are missing. A FAIL
counts even when turns are missing: a fault the judge saw is there. With `scope: each_turn` the other turns are only
context, so a long conversation can pass turn by turn.

## 4. Calibration

1. **Judges → Calibration → New set** for one criterion.
2. **Import labels** (JSONL/JSON/CSV). One item per line:
   ```json
   {"id": "cal-01", "turns": [{"role": "user", "content": "…"}, {"role": "assistant", "content": "…"}],
    "tool_calls": [{"tool": "execute_refund", "status": "completed", "arguments": {}}],
    "looked_up": [{"name": "handbook", "query": "refunds", "documents": [{"id": "HB-3", "content": "…"}]}],
    "state_changes": [{"path": "refunds[RF-1].amount", "before": null, "after": 1200}],
    "observed_state": {"refunds": [{"id": "RF-1", "amount": 1200}]},
    "request_context": {"customer_id": 3},
    "human_verdict": "pass", "human_score": 5, "labeled_by": "expert@company"}
   ```
   `conversation: "USER: …\nAGENT: …"` is accepted instead of `turns`. Invalid rows reject the
   whole import; existing ids are skipped. In `looked_up`, `"documents": []` means that the search found
   nothing, and `null` that it is not known what it found.
3. Pick a judge version and **Run calibration**. The run screen shows agreement (with a 95%
   Wilson interval), Cohen's κ, false pass and false fail rates, coverage, score correlation,
   the confusion matrix and every disagreement with the judge's rationale.
4. Select two runs to **compare** (e.g. rubric v1 vs v2): changed verdicts are listed per item.

A calibration measures one judge version **with the provider settings it ran with**: provider
kind, base URL, model, structured output mode and reasoning effort. These live on the provider
row, not in the judge version. Each calibration run and each judge result records a
`runtime_digest` of the judge digest and these settings. A calibration counts only for results
with the same digest.

- Changing a provider's model or reasoning effort means recalibrating before those results can
  gate a release. Results produced before the change are still vouched for by the old
  calibration.
- Calibration runs made before digests were recorded, and runs whose provider changed while
  they ran, do not count.

`datasets/calibration/cs-task-completion.jsonl` contains 24 **synthetic** labels written for
the demo. They show the mechanics; they are not a measurement of any judge.

## 5. Gating releases on calibrated judges

```yaml
quality:
  task_completion: {min: 0.9}
judges:
  require_calibration: true
  min_agreement: 0.8
  min_kappa: 0.6
  max_false_pass_rate: 0.1
  min_items: 20
```

See [policy-spec.md](policy-spec.md#judges) for the rule outcomes.

Calibration says that a judge agrees with people. It does not say that a second person has read it: a lower pass mark
can agree well enough. Environments that take only approved tests therefore ask that a reviewer approves the version that graded, on the judge's
page ([how](deployments.md#a-policy-and-tests-a-second-person-has-read)).
