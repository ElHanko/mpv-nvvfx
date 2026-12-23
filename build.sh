#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
echo '=== Build Docker image ==='
IMAGE="$(python3 "$ROOT/docker/sources.py" image mpv-builder)"

echo
echo '=== Build mpv inside Docker ==='

docker run \
  --rm \
  --init \
  --user "$(id -u):$(id -g)" \
  -e HOME=/tmp \
  -v "$ROOT:/src" \
  -w /src \
  "$IMAGE" \
  ./docker/build-mpv.sh
