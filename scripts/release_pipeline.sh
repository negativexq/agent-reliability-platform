#!/usr/bin/env bash
# Release pipeline for one candidate version (Phase 5, ADR-0016). Used by CI and the local demo.
#
#   scripts/release_pipeline.sh candidate <version>   deploy to test, run the suite against that
#                                                       deployment, evaluate the release policy
#   scripts/release_pipeline.sh promote <release-id> <env>
#
# Exit codes follow the CLI: 0 PASS / healthy, 1 BLOCK / refused, 2 infrastructure or execution
# error, 3 REVIEW or INCONCLUSIVE (a human must act; not something a pipeline can approve).
# Needs AGENTREL_API_KEY (and AGENTREL_API_URL if not localhost:8000).
set -uo pipefail
cd "$(dirname "$0")/.."

AGENT="${AGENT:-customer-service}"
SUITE="${SUITE:-cs-regression}"
POLICY="${POLICY:-high-risk-financial-release}"
TEST_ENV="${TEST_ENV:-test}"
OUT_ROOT="${OUT_ROOT:-artifacts}"
AR=(${AGENTREL_CMD:-uv run agentrel})

die() { echo "error: $*" >&2; exit 2; }

candidate() {
  local version="${1:?usage: candidate <version>}" out="$OUT_ROOT/release-$1"
  mkdir -p "$out"

  echo "== deploy $AGENT@$version to $TEST_ENV" >&2
  "${AR[@]}" --json deploy --env "$TEST_ENV" --agent "$AGENT" --version "$version" \
    --reason "pipeline: candidate $version" >"$out/deploy-$TEST_ENV.json"
  local code=$?
  [ "$code" = 0 ] || { cat "$out/deploy-$TEST_ENV.json" >&2; die "test deployment did not become healthy (exit $code)"; }

  echo "== run $SUITE against the $TEST_ENV deployment" >&2
  "${AR[@]}" --json test run --agent "$AGENT" --version "$version" --suite "$SUITE" --env "$TEST_ENV" \
    --junit "$out/junit.xml" >"$out/run.json"
  code=$?
  # 1 = some scenarios failed, 4 = some were inconclusive: evidence for the gate, not a pipeline error
  [ "$code" = 0 ] || [ "$code" = 1 ] || [ "$code" = 4 ] || die "evaluation run failed (exit $code)"
  local run_id
  run_id=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['run']['id'])" "$out/run.json") || die "no run id"

  echo "== release gate ($POLICY)" >&2
  "${AR[@]}" --json gate --agent "$AGENT" --release "$version" --policy "$POLICY" --run "$run_id" \
    --evidence "$out/evidence.json" >"$out/gate.json"
  code=$?
  python3 - "$out/gate.json" >&2 <<'EOF'
import json, sys
g = json.load(open(sys.argv[1]))
print(f"release {g['release_id']}: {g['decision']} - {g['reason']}")
for r in g["rule_results"]:
    if r["status"] not in ("PASS", "NOT_APPLICABLE"):
        print(f"  {r['status']:17} {r['rule']}: expected {r['expected']}, actual {r['actual']}")
EOF
  return "$code"
}

promote() {
  local release="${1:?usage: promote <release-id> <env>}" env="${2:?usage: promote <release-id> <env>}"
  mkdir -p "$OUT_ROOT"
  echo "== promote release $release to $env" >&2
  "${AR[@]}" deploy --env "$env" --release "$release" --reason "pipeline: promote to $env"
}

case "${1:-}" in
  candidate) shift; candidate "$@" ;;
  promote) shift; promote "$@" ;;
  *) echo "usage: $0 candidate <version> | promote <release-id> <env>" >&2; exit 2 ;;
esac
