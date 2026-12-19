#!/usr/bin/env bash
# All system package installation happens INSIDE the build container.
set -euo pipefail
usage() {
    echo "Usage: bash packaging/build-appimage.sh [OUTPUT_DIRECTORY]"
    echo "Requires Linux x86-64, Python 3, and an accessible Linux/amd64 Docker daemon."
    echo "Optional: TMPDIR for staging; BUILD_JOBS for compiler parallelism (default: 4)."
}
fail() { echo "Build error: $*" >&2; exit 1; }
if [[ ${1:-} == --help || ${1:-} == -h ]]; then usage; exit 0; fi
if (( $# > 1 )); then usage >&2; exit 2; fi
for command in python3 docker; do
    command -v "$command" >/dev/null || fail "Missing $command; install it before building."
done
[[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || fail "Only Linux x86-64 build hosts are supported."
[[ ${BUILD_JOBS:-4} =~ ^[1-9][0-9]*$ ]] || fail "BUILD_JOBS must be a positive integer."
daemon=$(docker info --format '{{.OSType}}/{{.Architecture}}') || fail "Cannot access Docker. Start the daemon and check your user permissions (docker info)."
[[ $daemon == linux/x86_64 || $daemon == linux/amd64 ]] || fail "Docker must use a Linux/amd64 daemon; found $daemon."
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
out=${1:-"$root/dist/appimage"}
mkdir -p "$out"
out=$(cd -- "$out" && pwd)
# mktemp uses TMPDIR when supplied, otherwise the system temporary directory.
context=$(mktemp -d -t satip-appimage-source-XXXXXX) || fail "Cannot create staging directory; check TMPDIR and free disk space."
cache="$root/build/appimage-cache"
mkdir -p "$cache"
echo "Staged source retained for inspection: $context"
# Stage reviewed application sources only, never mount the full private checkout.
python3 "$root/packaging/stage-source.py" "$root" "$context"
mkdir -p "$cache/runtime-release"
docker build -t satip-desktop-runtime:alpine321 -f "$root/packaging/Dockerfile.runtime" "$context"
docker run --rm --network=bridge \
    -e OUTPUT_UID="$(id -u)" -e OUTPUT_GID="$(id -g)" \
    -v "$context:/source:ro" -v "$cache/runtime-release:/output" \
    satip-desktop-runtime:alpine321 python3 /source/packaging/build-runtime.py /source /output
docker build --build-arg BUILD_JOBS="${BUILD_JOBS:-4}" \
    -t satip-desktop-builder:debian12 -f "$root/packaging/Dockerfile" "$context"
docker run --rm --network=bridge \
    -e OUTPUT_UID="$(id -u)" -e OUTPUT_GID="$(id -g)" -e BUILD_JOBS="${BUILD_JOBS:-4}" \
    -v "$context:/source:ro" -v "$out:/output" -v "$cache:/build" \
    satip-desktop-builder:debian12 bash /source/packaging/build-in-container.sh
echo "AppImage and build inventory: $out"
echo "Staged source retained for inspection: $context"
