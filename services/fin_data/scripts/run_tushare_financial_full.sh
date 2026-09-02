#!/usr/bin/env bash
set -euo pipefail

set -a
. /etc/fin-data-prod.env
set +a

SERVICE_DIR=/root/workspace/ai-agent-platform/services/fin_data
PYTHON_BIN="$SERVICE_DIR/.venv/bin/python"
RUN_ID="${FIN_DATA_BACKFILL_RUN_ID:-${BGJOB_ID:-tushare-financial-full-20260902}}"
MANIFEST_DIR="${FIN_DATA_BACKFILL_MANIFEST_DIR:-/root/.fin-data/tushare-financial-manifests}"
REPORT_DIR="${FIN_DATA_BACKFILL_REPORT_DIR:-/root/.fin-data/tushare-financial-reports}"

mkdir -p "$MANIFEST_DIR" "$REPORT_DIR"
cd "$SERVICE_DIR"

"$PYTHON_BIN" -m sync.tushare_financial_backfill \
  --mode full --phase hk_indicator --markets HK \
  --rate-per-min 100 --micro-shard-size 100 \
  --start 2025-09-02 --end 2026-09-02 \
  --confirm-production-write FULL --run-id "$RUN_ID" \
  --manifest-dir "$MANIFEST_DIR" \
  --report-json "$REPORT_DIR/$RUN_ID.hk_indicator.json"

"$PYTHON_BIN" -m sync.tushare_financial_backfill \
  --mode full --phase hk_statements --markets HK \
  --rate-per-min 100 --micro-shard-size 100 \
  --start 2025-09-02 --end 2026-09-02 \
  --confirm-production-write FULL --run-id "$RUN_ID" \
  --manifest-dir "$MANIFEST_DIR" \
  --report-json "$REPORT_DIR/$RUN_ID.hk_statements.json"

"$PYTHON_BIN" -m sync.tushare_financial_backfill \
  --mode full --phase us_indicator --markets US \
  --rate-per-min 100 --micro-shard-size 100 \
  --start 2025-09-02 --end 2026-09-02 \
  --confirm-production-write FULL --run-id "$RUN_ID" \
  --manifest-dir "$MANIFEST_DIR" \
  --report-json "$REPORT_DIR/$RUN_ID.us_indicator.json"

"$PYTHON_BIN" -m sync.tushare_financial_backfill \
  --mode full --phase us_statements --markets US \
  --rate-per-min 100 --micro-shard-size 100 \
  --start 2025-09-02 --end 2026-09-02 \
  --confirm-production-write FULL --run-id "$RUN_ID" \
  --manifest-dir "$MANIFEST_DIR" \
  --report-json "$REPORT_DIR/$RUN_ID.us_statements.json"
