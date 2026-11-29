# ADR-0009: LLM providers and versioned judges

**Status:** accepted · **Date:** 2026-11-28

## Context

Semantic criteria (task completion, groundedness, hallucination, …) cannot be checked
deterministically. Model-graded evaluation is useful but noisy, and the spec forbids letting a
judge's opinion silently become release evidence.

## Decision

- **One wire protocol.** Every provider is "OpenAI-compatible" (`POST {base_url}/chat/completions`).
  That covers Ollama (`/v1`), LiteLLM, vLLM and OpenAI with one client, no vendor SDKs.
  Structured output is requested as `json_schema`, `json_object` or prompt-only, per provider.
  An optional `reasoning_effort` (e.g. `none` to disable thinking on local models) is sent
  only when configured.
- **Provider security.** Base URLs pass a separate allowlist (`AGENTREL_ALLOWED_MODEL_HOSTS`),
  credentials are `secret:NAME` references resolved from `AGENTREL_SECRET_NAME`, providers are
  admin-only and audited. Unknown pricing makes cost unknown, never zero.
- **Judges are versioned.** A judge definition (provider, model, prompt version, rubric version,
  scale, threshold, temperature, examples) is stored as an immutable `judge_version` identified
  by digest. Runs pin the judge versions they use in `run.config.llm`.
- **Structured, checkable output.** The judge returns `{score, rationale, evidence:[{turn, quote}]}`.
  The verdict is computed by the platform (`score ≥ threshold`), not by the model. Quotes are
  verified verbatim against the cited turn; unverifiable quotes are flagged.
- **Failure semantics.** Invalid output after one repair attempt → `INCONCLUSIVE`; provider
  failure → `ERROR`; no judge configured → `INCONCLUSIVE`. None of these can pass.
- **Evidence hierarchy in the prompt.** Agent statements are claims; agent-reported tool calls
  are self-reported; platform-observed state changes are the strongest evidence (§14.3: the
  agent's own claims are not trusted evidence of its success).
- **Budget.** At most `AGENTREL_MAX_JUDGE_CALLS_PER_EXECUTION` judge calls per execution.

## Consequences

Any OpenAI-compatible endpoint works, including fully local ones. Judge results stay
reproducible to the extent the model is (temperature 0, fixed seed where supported), and
every result records exactly which configuration produced it. The provider row's mutable
settings (URL, `reasoning_effort`) are not part of the judge digest; results record them in
their evidence instead.
