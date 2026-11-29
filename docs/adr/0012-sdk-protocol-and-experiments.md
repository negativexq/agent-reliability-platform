# ADR-0012: Python SDK wire protocol; experiments as pinned run pairs

**Status:** accepted · **Date:** 2026-11-28

## SDK

The SDK (`packages/sdk`, `agentrel-sdk`) wraps a Python object implementing
`AgentAdapter.invoke` (and optionally `StatefulAgentAdapter.reset/snapshot_state`) in a small
Starlette app exposing `/agentrel/v1/{health, capabilities, invoke, sessions/{id}/reset,
sessions/{id}/state}`. The platform registers it as adapter `type: sdk`, which is converted to
the existing HTTP adapter (same SSRF checks, retries, tracing). **The worker never imports or
executes agent code**: the agent runs in its own process. Capabilities come from what the
object implements (`capabilities_of`), so a stateless agent cannot claim state verification.
Tracing uses a context-local tracer (`trace.span`, `trace.tool` with explicit
complete/block/fail, `trace.event`) whose spans join the platform trace via `traceparent`.
An optional bearer token (`AGENTREL_SDK_TOKEN`) protects the endpoint.

## Experiments

An experiment is two evaluation runs (baseline, candidate) of two versions of the same agent
that pin the **same scenario versions** (`config.pinned_scenario_versions`), or two existing
runs attached after the fact. Before any comparison the platform checks comparability: both
runs completed, same dataset, same case digests, same evaluator versions, same repeats. Every
mismatch is listed and the experiment is marked incomparable.

Per scenario the change is classified as `newly_failing`, `newly_passing`, `regression`,
`improvement`, `unchanged`, `inconclusive` or `incomparable`. Rates are "within noise" when
their Wilson intervals overlap; latency differences under 10% or 5 ms are noise. The trade-off
(quality, reliability, latency, cost) is reported side by side and **no winner is declared**.
Agent cost stays `unknown` unless the adapter reports it.
