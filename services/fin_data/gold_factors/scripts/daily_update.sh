#!/bin/bash
# 黄金六因子日更（cron: 30 20 * * 1-5，北京时间）
# 链条：先判断交易日 → 拉基础数据 → 拉宏观 → 计算六因子落表。全部幂等，可手动复跑。
# 非交易日退出码 0。运行结果写入 ops_sync_runs / ops_jobs。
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
  PY="./.venv/bin/python"

  guard_rc=0
  run_id=""
  run_id=$("$PY" -B -m factors.run_record guard --job gold_factors) || guard_rc=$?
  if [[ "$guard_rc" -eq 10 ]]; then
    echo "not a trading day, exit 0"
    echo "===== $(date -Is) done rc=0 ====="
    exit 0
  fi
  if [[ "$guard_rc" -ne 0 ]]; then
    echo "trading-day guard failed rc=$guard_rc"
    echo "===== $(date -Is) done rc=$guard_rc ====="
    exit "$guard_rc"
  fi

  factor_out=""
  set +e
  "$PY" -B gold_factors/scripts/fetch_data.py \
    && "$PY" -B gold_factors/scripts/fetch_macro.py \
    && "$PY" -B gold_factors/scripts/build_clean.py \
    && factor_out=$(FIN_DATA_APPLY_PROD=1 "$PY" -B gold_factors/scripts/update_factors.py)
  rc=$?
  set -e
  if [[ -n "$factor_out" ]]; then
    printf '%s\n' "$factor_out"
  fi
  row_count=""
  if [[ "$factor_out" =~ rows_upserted=([0-9]+) ]]; then
    row_count="${BASH_REMATCH[1]}"
  fi

  status="success"
  err=""
  if [[ "$rc" -ne 0 ]]; then
    status="failed"
    err="gold factor pipeline rc=$rc"
  fi
  "$PY" -B -m factors.run_record finish \
    --run-id "$run_id" \
    --status "$status" \
    --row-count "$row_count" \
    --error "$err" || echo "run record finish failed"
  echo "===== $(date -Is) done rc=$rc ====="
  exit "$rc"
} >> "$LOG" 2>&1
