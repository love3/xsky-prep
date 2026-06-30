#!/usr/bin/env bash
# Light-mode demo: reliability scenario tests + a chaos soak with a linearizability gate.
# Works on macOS (Apple Silicon) and Linux. No infra required.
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

export CHAOS_MODE="${CHAOS_MODE:-light}"

echo "### 1. Reliability + consistency tests (failover, partition, corruption, linearizability)"
"$PYTHON" -m pytest -q

echo
echo "### 2. Chaos campaign + soak (linearizability + integrity gate)"
"$PYTHON" run_chaos.py
