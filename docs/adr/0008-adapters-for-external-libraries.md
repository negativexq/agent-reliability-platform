# ADR-0008: Optional integrations through adapters

**Status:** accepted · **Date:** 2026-11-28

Every optional integration (LLM providers, DeepEval/Ragas/Promptfoo, Presidio, Toxiproxy,
Phoenix) lives behind an adapter interface and is imported lazily. The core platform,
tests and demo run with none of them installed. Each adapter declares capabilities so the
UI and gate know what was actually verified.
