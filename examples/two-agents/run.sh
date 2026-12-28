#!/usr/bin/env bash
# Registers the example and runs its gateway and programs. Ctrl-C stops all of them. Needs `make dev`.
#   ./run.sh           every version of the support agent
#   ./run.sh 1.0.0     only this one
set -euo pipefail
cd "$(dirname "$0")/../.."
uv run python examples/two-agents/register.py
pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT INT TERM
uv run --env-file .env --env-file examples/two-agents/.env agentrel-gateway serve \
  --config examples/two-agents/gateway.yaml --port 8310 & pids+=($!)
uv run --project examples/two-agents --env-file examples/two-agents/.env python -m two_agents "$@" & pids+=($!)
wait
