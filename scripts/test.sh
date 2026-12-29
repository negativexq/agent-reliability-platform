#!/usr/bin/env bash
# Every unit, integration and e2e test, in PARTS parts at the same time (default 4), each with a database of
# its own. The parts are every n-th test, so together they are all of them and slow neighbours are spread.
set -uo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH=.
# one for all parts: a test made from a set must have the same place in each of them
export PYTHONHASHSEED=${PYTHONHASHSEED:-$RANDOM}
n=${PARTS:-4}
[ $# -gt 0 ] || set -- tests/unit tests/integration tests/e2e
url=${AGENTREL_TEST_DATABASE_URL:-postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_test}
echo "$n parts, PYTHONHASHSEED=$PYTHONHASHSEED"
logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT

# The console is built once for all parts: Vite refuses a second build of a project at the same time.
if [[ " $* " == *tests/browser* && -z ${E2E_WEB_DIST:-} ]]; then
  export E2E_WEB_DIST=$logs/web
  (cd apps/web && npx vite build --outDir "$E2E_WEB_DIST" --emptyOutDir --logLevel error) || exit 1
fi

pids=()
for i in $(seq "$n"); do
  AGENTREL_TEST_DATABASE_URL="${url}_part$i" "${UV:-uv}" run pytest -p no:cacheprovider --part "$i/$n" \
    "$@" >"$logs/$i" 2>&1 </dev/null &
  pids+=($!)
done

failed=0
for i in $(seq "$n"); do
  if wait "${pids[i - 1]}"; then
    echo "part $i/$n: $(tail -n 1 "$logs/$i")"
  else
    failed=1
    echo "part $i/$n: FAILED"
    cat "$logs/$i"
  fi
done
exit $failed
