#!/bin/sh
# Runs all checks of this repository. Give it the program lobster:
#
#   sh scripts/check.sh ../LobsterDB/target/release/lobster
#
# The variable PYTHON can name another Python. The script installs nothing and downloads nothing. A
# tool that is missing is a failure, and the other checks still run.
set -u

if [ $# -ne 1 ] || [ ! -x "$1" ]; then
  echo "Use: sh scripts/check.sh <the program lobster>" >&2
  exit 2
fi
LOBSTER_BIN=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
export LOBSTER_BIN PYTHONDONTWRITEBYTECODE=1
PYTHON=${PYTHON:-python3}
cd "$(dirname "$0")/.." || exit 2
failed=""

echo "== tests, with the form of the files, secrets, examples and the contract"
PYTHONPATH=src:tests "$PYTHON" -W error::ResourceWarning -m unittest discover -s tests ||
  failed="$failed tests"

echo "== types"
if "$PYTHON" -c "import mypy" 2>/dev/null; then
  "$PYTHON" -m mypy --strict --cache-dir /dev/null src examples || failed="$failed types"
else
  echo "MISSING: mypy. Install it as requirements-dev.txt says." >&2
  failed="$failed types(no-mypy)"
fi

echo "== package"
if "$PYTHON" -c "import flit_core" 2>/dev/null; then
  folder=$(mktemp -d) || exit 2
  "$PYTHON" tests/build.py "$folder" || failed="$failed package"
  rm -r "$folder"
else
  echo "MISSING: flit_core. Install it as requirements-build.txt says." >&2
  failed="$failed package(no-flit_core)"
fi

if [ -n "$failed" ]; then
  echo "FAILED:$failed" >&2
  exit 1
fi
echo "All checks passed."
