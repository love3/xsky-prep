#!/usr/bin/env bash
# Light-mode demo: KVCache functional tests + serving-workload benchmark. No infra.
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

export KVC_MODE="${KVC_MODE:-light}"

echo "### 1. KVCache sizing math"
"$PYTHON" run_sim.py --sizing

echo
echo "### 2. Functional tests (reuse, eviction, promotion, prefetch, write-amp, integrity)"
"$PYTHON" -m pytest -q

echo
echo "### 3. Serving-workload benchmark (all scenarios)"
"$PYTHON" run_sim.py --scenario all --concurrency 16
