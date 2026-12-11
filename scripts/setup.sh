#!/usr/bin/env bash
# Create a desktop-only environment. Never install packages with sudo.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
python=${PYTHON:-python3}
"$python" -c 'import sys; assert sys.version_info >= (3, 13), "Python 3.13+ required"'
if [[ ! -e "$root/.venv" ]]; then
    "$python" -m venv "$root/.venv"
fi
"$root/.venv/bin/python" -m pip install -e "$root"
echo "Ready: $root/.venv/bin/satip-desktop"
