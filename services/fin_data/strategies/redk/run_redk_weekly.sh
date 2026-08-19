#!/usr/bin/env bash
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FIN_DATA_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-}"

if [ -z "${PYTHON_BIN}" ]; then
  if [ -x "${FIN_DATA_DIR}/.venv/bin/python" ]; then
    PYTHON_BIN="${FIN_DATA_DIR}/.venv/bin/python"
  else
    PYTHON_BIN="python3"
  fi
fi

cd "${FIN_DATA_DIR}"
exec "${PYTHON_BIN}" strategies/redk/weekly_pick_and_buy.py "$@"
