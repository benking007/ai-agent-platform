#!/usr/bin/env bash
# P2 HK/US 日线全量入口；由父代理以前台 bgjob 包装启动。
# 本脚本与 P0/P1 并行时，共享 GlobalAdaptiveLimiter 的主机级 100/min 总闸。
set -euo pipefail

set -a
. /etc/fin-data-prod.env
set +a

SERVICE_DIR=/root/workspace/ai-agent-platform/services/fin_data
PYTHON_BIN="$SERVICE_DIR/.venv/bin/python"
RUN_ID="${FIN_DATA_DAILY_KLINE_RUN_ID:-tushare-daily-kline-full-20260902}"
REPORT_DIR="${FIN_DATA_DAILY_KLINE_REPORT_DIR:-/root/.fin-data/tushare-daily-kline-reports}"

mkdir -p "$REPORT_DIR"
cd "$SERVICE_DIR"

# HK → US，前台顺序执行；HK shard 内固定 5 个交易日并逐日提交。
"$PYTHON_BIN" -m sync.daily_kline_backfill \
  --mode full --phase hk \
  --rate-per-min 100 --micro-shard-size 100 --date-shard-size 5 \
  --start 2025-09-02 --end 2026-09-02 \
  --confirm-production-write FULL --run-id "$RUN_ID-hk" \
  --report-json "$REPORT_DIR/$RUN_ID.hk.json"

"$PYTHON_BIN" -m sync.daily_kline_backfill \
  --mode full --phase us \
  --rate-per-min 100 --micro-shard-size 100 --date-shard-size 5 \
  --start 2025-09-02 --end 2026-09-02 \
  --confirm-production-write FULL --run-id "$RUN_ID-us" \
  --report-json "$REPORT_DIR/$RUN_ID.us.json"
