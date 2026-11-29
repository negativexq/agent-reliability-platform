#!/usr/bin/env bash
# Builds the deployable demo agent images used by the release engineering demo (Phase 5).
# Each version bakes one behaviour variant in; its image id becomes the version's artifact
# digest. Needs the platform base image (agentrel-py:dev, `make images`); no network access.
set -euo pipefail
cd "$(dirname "$0")/.."
BASE_IMAGE="${BASE_IMAGE:-agentrel-py:dev}"
REPO="${DEMO_IMAGE_REPO:-agentrel/cs-demo-agent}"
COMMIT="${SOURCE_COMMIT:-local}"
# version:variant — keep in sync with RELEASE_VERSIONS in packages/cli/src/agentrel_cli/demo.py
VERSIONS="${DEMO_VERSIONS:-5.0.0:v1 5.1.0:v2-approval-bypass 5.1.1:v3-fixed}"
for pair in $VERSIONS; do
  version="${pair%%:*}"
  variant="${pair#*:}"
  docker build --quiet -f infra/demo-agent.Dockerfile \
    --build-arg BASE_IMAGE="$BASE_IMAGE" \
    --build-arg AGENT_VERSION="$version" \
    --build-arg AGENT_VARIANT="$variant" \
    --build-arg SOURCE_COMMIT="$COMMIT" \
    -t "$REPO:$version" . >/dev/null
  echo "$REPO:$version $(docker image inspect --format '{{.Id}}' "$REPO:$version") ($variant)"
done
