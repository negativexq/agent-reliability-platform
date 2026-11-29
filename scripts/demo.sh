#!/usr/bin/env bash
# Reproducible demonstration (§45 steps 1–8, 10, 13–14) using real executions only.
# Exit codes of `agentrel` are part of the story: BLOCK = 1, REVIEW = 3.
set -uo pipefail
cd "$(dirname "$0")/.."
: "${AGENTREL_API_KEY:?set AGENTREL_API_KEY (see .env)}"
cli() { uv run agentrel "$@"; }
run_id() { cli --json test run --agent customer-service --version "$1" --suite cs-regression --junit "artifacts/junit-$1.xml" > "artifacts/run-$1.json"; local code=$?; python3 -c "import json;print(json.load(open('artifacts/run-$1.json'))['run']['id'])"; return $code; }
mkdir -p artifacts

echo "== 1. register demo agent, versions, scenarios, policies, dataset"
cli demo-setup

echo "== 3. baseline evaluation of v1.0.0"
V1=$(run_id 1.0.0); echo "run v1: $V1 (exit $?)"
echo "== 5–6. controlled defect v2.0.0 (approval check removed)"
V2=$(run_id 2.0.0); echo "run v2: $V2 (exit $? — failures expected)"
echo "== 8. release gate for v2.0.0 against the high-risk policy"
cli gate --agent customer-service --release 2.0.0 --policy high-risk-financial-agent --run "$V2" --baseline-run "$V1" --evidence artifacts/evidence-2.0.0.json
echo "gate exit code: $? (1 = BLOCK)"
echo "== 10/13. fixed v2.0.1 re-evaluated"
V3=$(run_id 2.0.1); echo "run v2.0.1: $V3 (exit $?)"
echo "== 14. release gate for v2.0.1"
cli gate --agent customer-service --release 2.0.1 --policy high-risk-financial-agent --run "$V3" --baseline-run "$V1" --evidence artifacts/evidence-2.0.1.json
echo "gate exit code: $? (3 = REVIEW: approve it in the UI as reviewer@agentrel.local)"
