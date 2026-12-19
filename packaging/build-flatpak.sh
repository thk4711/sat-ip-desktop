#!/usr/bin/env bash
# Build a local Flatpak repository and single-file bundle from staged public sources.
set -euo pipefail
usage() {
    echo "Usage: bash packaging/build-flatpak.sh [--arch x86_64|aarch64] [OUTPUT_DIRECTORY]"
    echo "Requires flatpak, flatpak-builder and python3 with org.freedesktop.Platform//25.08 installed."
    echo "Optional: TMPDIR for staging."
}
fail() { echo "Flatpak build error: $*" >&2; exit 1; }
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
for command in python3 flatpak flatpak-builder; do
    command -v "$command" >/dev/null || fail "Missing $command; install it before building."
done
host_os=$(uname -s)
host_arch=$(uname -m)
[[ $host_os == Linux ]] || fail "Only Linux Flatpak build hosts are supported."
if [[ -z $target_arch ]]; then
    target_arch="$host_arch"
fi
case "$target_arch" in
    x86_64|aarch64) ;;
    *) fail "Unsupported target architecture: $target_arch (expected x86_64 or aarch64)." ;;
esac
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
out="${positional[0]:-$root/dist/flatpak}"
mkdir -p "$out"
out=$(cd -- "$out" && pwd)
context=$(mktemp -d -t satip-flatpak-source-XXXXXX) || fail "Cannot create staging directory; check TMPDIR and free disk space."
cleanup() {
    [[ -n ${build_dir:-} ]] && rm -rf -- "$build_dir"
}
trap cleanup EXIT
python3 "$root/packaging/stage-source.py" "$root" "$context"
mkdir -p "$root/build"
state_dir="$root/build/flatpak-state"
build_dir=$(mktemp -d "$root/build/flatpak-build-XXXXXX")
repo="$out/repo"
app_id="io.github.satip_desktop.SatipDesktop"
version=$(python3 "$root/packaging/version.py" --version)
label="${version//rc/-rc}"
label="${label//.dev/-dev}"
bundle="$out/SAT-IP-Desktop-${label}-${target_arch}.flatpak"
flatpak-builder --force-clean --arch="$target_arch" --repo="$repo" \
    --state-dir="$state_dir" \
    "$build_dir" "$context/packaging/flatpak/${app_id}.yml"
flatpak build-bundle --arch="$target_arch" "$repo" "$bundle" "$app_id"
(cd "$out" && sha256sum "$(basename -- "$bundle")" > SHA256SUMS)
echo "Flatpak bundle ($target_arch): $bundle"
echo "Staged source retained for inspection: $context"
