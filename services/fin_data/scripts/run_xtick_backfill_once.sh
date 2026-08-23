#!/bin/bash
# XTick 1m K 补跑（per-stock 回退，幂等 upsert）
set -e
cd /root/workspace/ai-agent-platform/services/fin_data
echo "=== minute1m 1分钟K线 2026-08-21（per-stock 全市场） ==="
./.venv/bin/python3 crawl/crawl_xtick.py --task minute1m --trade-date 2026-08-21
echo "=== 行数核验 ==="
MYSQL_PWD='benking&1' mysql -h rm-bp1456x13rgh9413dio.mysql.rds.aliyuncs.com -P 3306 -u root "fin-data" -N -e "SELECT 'minute1m', COUNT(*) FROM market_minute_kline"
echo "=== DONE ==="
