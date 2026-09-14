#!/bin/bash
# 窗口因子日预热 runner。日期由参数传入；无 --date 时才用当天（仅 runner，Python 脚本不写死今天）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
set -a
if [[ -f .env ]]; then
  # shellcheck disable=SC1091
  source .env
fi
if [[ -f /etc/fin-data-prod.env ]]; then
  # shellcheck disable=SC1091
  source /etc/fin-data-prod.env
fi
set +a
export TZ=Asia/Shanghai
export PYTHONPATH="${ROOT}${PYTHONPATH:+:$PYTHONPATH}"

has_date=0
has_backfill=0
for arg in "$@"; do
  if [[ "$arg" == "--date" || "$arg" == --date=* ]]; then
    has_date=1
  fi
  if [[ "$arg" == "--backfill-from" || "$arg" == --backfill-from=* || "$arg" == "--backfill-to" || "$arg" == --backfill-to=* ]]; then
    has_backfill=1
  fi
done

extra=()
if [[ "$has_date" -eq 0 && "$has_backfill" -eq 0 ]]; then
  extra=(--date "$(date +%Y%m%d)")
fi

exec "${ROOT}/.venv/bin/python" "${ROOT}/scripts/warm_window_factors.py" "${extra[@]}" "$@"
