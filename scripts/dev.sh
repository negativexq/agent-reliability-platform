#!/usr/bin/env bash
# Runs every Phase 1 process locally. Ctrl-C stops all of them.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH=.
pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT INT TERM

uv run --env-file .env uvicorn cs_demo.backend:app --port 8101 --log-level warning & pids+=($!)
uv run --env-file .env uvicorn cs_demo.agent:app --port 8100 --log-level warning & pids+=($!)
uv run uvicorn agentrel_api.main:app --port 8000 --reload --reload-dir apps/api & pids+=($!)
uv run --env-file .env python -m agentrel_api.workers.runner & pids+=($!)
(cd apps/web && npm run dev -- --clearScreen false) & pids+=($!)

echo "API http://localhost:8000/api/docs · UI http://localhost:5173 · agent :8100 · backend :8101"
wait -n
