#!/usr/bin/env bash
set -euo pipefail

set -a
. /etc/fin-data-prod.env
set +a

SERVICE_DIR=/root/workspace/ai-agent-platform/services/fin_data
PYTHON_BIN="$SERVICE_DIR/.venv/bin/python"
RUN_ID="${FIN_DATA_ADJ_FACTOR_RUN_ID:-tushare-adj-factor-full-20260902}"
REPORT_DIR="${FIN_DATA_ADJ_FACTOR_REPORT_DIR:-/root/.fin-data/tushare-adj-factor-reports}"

if pgrep -f '[s]ync.tushare_financial_backfill' >/dev/null; then
  echo "refusing to start: tushare financial backfill is still running" >&2
  exit 1
fi

mkdir -p "$REPORT_DIR"
cd "$SERVICE_DIR"

# Run only after the P0 financial bgjob has ended.  These foreground phases are
# intentionally sequential and share the host-wide adaptive Tushare limiter.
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
