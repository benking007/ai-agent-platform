#!/bin/bash
# 2026-09-01 本地化回刷：ETF 1 年 + 港股 basic 全量（bgjob 后台）
set -a
. /etc/fin-data-prod.env
set +a
cd /root/workspace/ai-agent-platform/services/fin_data || exit 1
echo "[$(date '+%F %T')] === ETF backfill 1y ==="
.venv/bin/python3 crawl/crawl_etf.py --backfill
echo "etf exit=$?"
echo "[$(date '+%F %T')] === HK basic backfill full ==="
.venv/bin/python3 crawl/crawl_hk_basic.py --backfill
echo "hk exit=$?"
echo "[$(date '+%F %T')] === DONE ==="
