#!/usr/bin/env bash
# All system package installation happens INSIDE the build container.
set -euo pipefail
usage() {
    echo "Usage: bash packaging/build-appimage.sh [--arch x86_64|aarch64] [OUTPUT_DIRECTORY]"
    echo "Requires Linux (x86-64 or ARM64), Python 3, and an accessible Docker daemon."
    echo "Optional: TARGET_ARCH (x86_64|aarch64), ALLOW_CROSS_BUILD=1, TMPDIR for staging, BUILD_JOBS (default: 4)."
}
fail() { echo "Build error: $*" >&2; exit 1; }
target_arch="${TARGET_ARCH:-}"
positional=()
while (( $# > 0 )); do
    case "$1" in
        --help|-h)
            usage; exit 0 ;;
        --arch)
            (( $# >= 2 )) || { usage >&2; exit 2; }
            target_arch="$2"
            shift 2 ;;
        --arch=*)
            target_arch="${1#--arch=}"
            shift ;;
        -*)
            usage >&2; exit 2 ;;
        *)
            positional+=("$1")
            shift ;;
    esac
done
if (( ${#positional[@]} > 1 )); then usage >&2; exit 2; fi
for command in python3 docker; do
    command -v "$command" >/dev/null || fail "Missing $command; install it before building."
done
host_os=$(uname -s)
host_arch=$(uname -m)
[[ $host_os == Linux ]] || fail "Only Linux x86-64 and ARM64 build hosts are supported."
if [[ -z $target_arch ]]; then
    target_arch="$host_arch"
fi
case "$target_arch" in
    x86_64)
        docker_arch="amd64"
        expected_daemons=("linux/x86_64" "linux/amd64")
        dockerfile="Dockerfile"
        runtime_tag="satip-desktop-runtime:alpine321"
        builder_tag="satip-desktop-builder:debian12"
        cache_subdir=""
        ;;
    aarch64)
        docker_arch="arm64"
        expected_daemons=("linux/aarch64" "linux/arm64")
        dockerfile="Dockerfile.aarch64"
        runtime_tag="satip-desktop-runtime:alpine321-aarch64"
        builder_tag="satip-desktop-builder:debian13-aarch64"
        cache_subdir="/aarch64"
        ;;
    *)
        fail "Unsupported target architecture: $target_arch (expected x86_64 or aarch64)."
        ;;
esac
[[ ${BUILD_JOBS:-4} =~ ^[1-9][0-9]*$ ]] || fail "BUILD_JOBS must be a positive integer."
daemon=$(docker info --format '{{.OSType}}/{{.Architecture}}') || fail "Cannot access Docker. Start the daemon and check your user permissions (docker info)."
daemon_matches=0
for candidate in "${expected_daemons[@]}"; do
    if [[ $daemon == "$candidate" ]]; then
        daemon_matches=1
        break
    fi
done
platform_args=()
if (( daemon_matches == 0 )); then
    if [[ ${ALLOW_CROSS_BUILD:-0} == 1 ]]; then
        platform_args=(--platform "linux/$docker_arch")
    else
        fail "Docker must use a Linux/$docker_arch daemon for $target_arch (found $daemon; set ALLOW_CROSS_BUILD=1 to cross-build)."
    fi
fi
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if (( ${#positional[@]} == 1 )); then
    out="${positional[0]}"
elif [[ $target_arch == x86_64 ]]; then
    out="$root/dist/appimage"
else
    out="$root/dist/appimage-$target_arch"
fi
mkdir -p "$out"
out=$(cd -- "$out" && pwd)
# mktemp uses TMPDIR when supplied, otherwise the system temporary directory.
context=$(mktemp -d -t satip-appimage-source-XXXXXX) || fail "Cannot create staging directory; check TMPDIR and free disk space."
cache="$root/build/appimage-cache${cache_subdir}"
mkdir -p "$cache"
echo "Staged source retained for inspection: $context"
# Stage reviewed application sources only, never mount the full private checkout.
python3 "$root/packaging/stage-source.py" "$root" "$context"
mkdir -p "$cache/runtime-release"
docker build "${platform_args[@]}" -t "$runtime_tag" -f "$root/packaging/Dockerfile.runtime" "$context"
docker run --rm "${platform_args[@]}" --network=bridge \
    -e OUTPUT_UID="$(id -u)" -e OUTPUT_GID="$(id -g)" -e TARGET_ARCH="$target_arch" \
    -v "$context:/source:ro" -v "$cache/runtime-release:/output" \
    "$runtime_tag" python3 /source/packaging/build-runtime.py /source /output
docker build "${platform_args[@]}" --build-arg BUILD_JOBS="${BUILD_JOBS:-4}" \
    -t "$builder_tag" -f "$root/packaging/$dockerfile" "$context"
docker run --rm "${platform_args[@]}" --network=bridge \
    -e OUTPUT_UID="$(id -u)" -e OUTPUT_GID="$(id -g)" -e BUILD_JOBS="${BUILD_JOBS:-4}" -e TARGET_ARCH="$target_arch" \
    -v "$context:/source:ro" -v "$out:/output" -v "$cache:/build" \
    "$builder_tag" bash /source/packaging/build-in-container.sh
echo "AppImage and build inventory ($target_arch): $out"
echo "Staged source retained for inspection: $context"
