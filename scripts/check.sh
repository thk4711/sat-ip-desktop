#!/usr/bin/env bash
# Isolated source checks: never start Tvheadend or connect to a SAT-IP tuner.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
python=${PYTHON:-python3}
QT_QPA_PLATFORM=offscreen "$python" -m unittest discover -s tests -v
"$python" scripts/translations.py check
"$python" -m ruff check src tests packaging validation scripts/translations.py
"$python" -m mypy
"$python" -m build .
