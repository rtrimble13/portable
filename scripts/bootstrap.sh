#!/usr/bin/env bash
# Create a reproducible development environment for `portable`.
#
#   scripts/bootstrap.sh
#
# Idempotent: safe to re-run. Linux only (ADR 0055).
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$PWD"
VENV="${VENV:-$ROOT/.venv}"

for arg in "$@"; do
  case "$arg" in
    -h|--help)
      sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "error: $PY not found. portable needs Python 3.12 or newer." >&2
  exit 1
fi

"$PY" - <<'PYCHECK'
import sys
if sys.version_info < (3, 12):
    sys.exit(f"error: Python 3.12+ required, found {sys.version.split()[0]}")
PYCHECK

echo "==> virtualenv at $VENV"
[ -d "$VENV" ] || "$PY" -m venv "$VENV"
BIN="$VENV/bin"

echo "==> dependencies (pinned by constraints.txt)"
"$BIN/python" -m pip install --quiet --upgrade pip
"$BIN/pip" install --quiet -r requirements-dev.txt -c constraints.txt

echo "==> installing portable (editable)"
"$BIN/pip" install --quiet -e . --no-build-isolation --no-deps

echo "==> verifying"
"$BIN/python" - <<'PYVERIFY'
from portable_core import __version__
print(f"    portable_core {__version__}")
PYVERIFY
"$BIN/python" -m portable_core.lint all >/dev/null && echo "    lint rules: clean"

cat <<MSG

Ready. Activate with:

    source $VENV/bin/activate

Then:

    pt --help                  the portfolio tool
    make check                 everything CI runs
    make test-fast             the fast unit subset

A worked example is in examples/walkthrough.md.
MSG
