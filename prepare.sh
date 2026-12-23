#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

fail() { echo "prepare.sh: $*" >&2; exit 1; }
trap 'echo "prepare.sh: Fehler in Zeile $LINENO; Vorbereitung abgebrochen." >&2' ERR

check_git_safety() {
  [[ -z "$(git -C "$ROOT_DIR" ls-files -- local/)" ]] ||
    fail 'local/ enthält versionierte Dateien; proprietäre Runtime wird nicht vorbereitet.'
  git -C "$ROOT_DIR" check-ignore -q -- local/ ||
    fail 'local/ wird nicht von Git ignoriert; zuerst /local/ in .gitignore eintragen.'
}

check_git_safety
command -v docker >/dev/null || fail 'Docker wird benötigt; keine Host-Pakete werden installiert.'
mkdir -p "$ROOT_DIR/local"

IMAGE="$(python3 "$ROOT_DIR/docker/sources.py" image toolchain)"

echo '=== NVIDIA VFX/NVRTC: Download, SHA256 und Extraktion ==='
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$ROOT_DIR/local:/runtime" \
  -v "$ROOT_DIR/docker/prepare-runtime.py:/prepare-runtime.py:ro" \
  -v "$ROOT_DIR/sources.json:/sources.json:ro" "$IMAGE" \
  python3 /prepare-runtime.py /sources.json /runtime

check_git_safety
echo 'Runtime vorbereitet in local/nvvfx/lib; nächster Schritt: ./build.sh'
