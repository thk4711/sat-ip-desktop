#!/usr/bin/env bash
# All system package installation happens INSIDE the build container.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
out=${1:-"$root/dist/appimage"}
mkdir -p "$out"
out=$(cd -- "$out" && pwd)
context=$(mktemp -d /tmp/opencode/satip-appimage-source-XXXXXX)
cache="$root/build/appimage-cache"
mkdir -p "$cache"
# Stage reviewed application sources only, never mount the full private checkout.
python3 "$root/packaging/stage-source.py" "$root" "$context"
docker build -t satip-desktop-builder:debian13 -f "$root/packaging/Dockerfile" "$context"
docker run --rm --network=bridge \
    -e OUTPUT_UID="$(id -u)" -e OUTPUT_GID="$(id -g)" \
    -v "$context:/source:ro" -v "$out:/output" -v "$cache:/build" \
    satip-desktop-builder:debian13 bash /source/packaging/build-in-container.sh
echo "AppImage and build inventory: $out"
echo "Staged source retained for inspection: $context"
