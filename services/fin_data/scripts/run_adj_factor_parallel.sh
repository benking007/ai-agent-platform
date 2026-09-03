#!/usr/bin/env bash
# P1 复权因子全量（并行版，2026-09-02 用户决策与 P0 财务 bgjob 并行启动）
# 并行安全前提：sync.adj_factor_backfill 与 sync.tushare_financial_backfill
# 均走 jobs.tushare_global_limiter.GlobalAdaptiveLimiter 主机级共享总闸（100/min），
# 并行只是分摊配额，不会突破 Tushare 频限。
set -euo pipefail

set -a
. /etc/fin-data-prod.env
set +a

SERVICE_DIR=/root/workspace/ai-agent-platform/services/fin_data
PYTHON_BIN="$SERVICE_DIR/.venv/bin/python"
RUN_ID="${FIN_DATA_ADJ_FACTOR_RUN_ID:-tushare-adj-factor-full-20260902}"
REPORT_DIR="${FIN_DATA_ADJ_FACTOR_REPORT_DIR:-/root/.fin-data/tushare-adj-factor-reports}"

mkdir -p "$REPORT_DIR"
cd "$SERVICE_DIR"

# A 股 → HK → US，前台顺序执行；共享主机级自适应 Tushare limiter。
"$PYTHON_BIN" -m sync.adj_factor_backfill \
  --mode full --phase a_share --markets SZ,SH,BJ \
  --rate-per-min 100 --micro-shard-size 100 \
  --start 2025-09-02 --end 2026-09-02 \
  --confirm-production-write FULL --run-id "$RUN_ID-a-share" \
  --report-json "$REPORT_DIR/$RUN_ID.a-share.json"

"$PYTHON_BIN" -m sync.adj_factor_backfill \
  --mode full --phase hk --markets HK \
  --rate-per-min 100 --micro-shard-size 100 \
  --start 2025-09-02 --end 2026-09-02 \
  --confirm-production-write FULL --run-id "$RUN_ID-hk" \
  --report-json "$REPORT_DIR/$RUN_ID.hk.json"

"$PYTHON_BIN" -m sync.adj_factor_backfill \
  --mode full --phase us --markets US \
  --rate-per-min 100 --micro-shard-size 100 \
  --start 2025-09-02 --end 2026-09-02 \
  --confirm-production-write FULL --run-id "$RUN_ID-us" \
  --report-json "$REPORT_DIR/$RUN_ID.us.json"
