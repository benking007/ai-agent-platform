#!/bin/bash
# 黄金六因子日更（cron: 30 20 * * 1-5，北京时间）
# 链条：拉基础数据 → 拉宏观 → 计算六因子落表。全部幂等，可手动复跑。
set -uo pipefail

FIN_DATA_DIR=/root/workspace/ai-agent-platform/services/fin_data
LOG_DIR="$FIN_DATA_DIR/logs"
LOG="$LOG_DIR/gold_factors_daily.log"
mkdir -p "$LOG_DIR"

{
  echo "===== $(date -Is) start ====="
  cd "$FIN_DATA_DIR" || { echo "cd failed"; exit 1; }
  set -a
  . /etc/fin-data-prod.env
  set +a
  export PYTHONPATH="$FIN_DATA_DIR"

  ./.venv/bin/python -B gold_factors/scripts/fetch_data.py \
    && ./.venv/bin/python -B gold_factors/scripts/fetch_macro.py \
    && ./.venv/bin/python -B gold_factors/scripts/build_clean.py \
    && FIN_DATA_APPLY_PROD=1 ./.venv/bin/python -B gold_factors/scripts/update_factors.py
  rc=$?

  echo "===== $(date -Is) done rc=$rc ====="
  exit "$rc"
} >> "$LOG" 2>&1
