# ADR-0004: Separate offline evaluation from runtime enforcement

**Status:** accepted · **Date:** 2026-11-28

Offline evaluation answers *"can this agent meet requirements in our tests?"*; runtime
enforcement answers *"is this specific action allowed now?"*. They share contracts but are
different components with different failure modes: an evaluation can be wrong without
harming production; a guardrail failure is a production incident.

The demo agent ships a deterministic tool gateway (runtime enforcement). The platform
evaluates whether the gateway and agent behave correctly (offline). A guardrail being
present is not evidence that it works — only evaluation results are.
