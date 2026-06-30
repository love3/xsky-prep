#!/usr/bin/env bash
# Light-mode demo: functional + consistency tests, then a perf benchmark. No infra.
# Works on macOS (Apple Silicon) and Linux.
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
  if [ -x ".venv/bin/python" ]; then PYTHON=".venv/bin/python"
  elif [ -x "../../.venv/bin/python" ]; then PYTHON="../../.venv/bin/python"
  elif command -v python3 >/dev/null 2>&1; then PYTHON="python3"
  else PYTHON="python"; fi
fi
echo "Using interpreter: $PYTHON ($($PYTHON --version 2>&1))"

export S3T_MODE="${S3T_MODE:-light}"

echo "### 1. Functional + consistency tests"
"$PYTHON" -m pytest -q

echo
echo "### 2. Performance benchmark"
"$PYTHON" bench/run_bench.py --ops 1000 --concurrency 16 --objects 300
