#!/bin/bash
# XTick 基本面全市场回填：股东数/十大股东/十大流通股东/股本表（近 12 个月）
set -e
cd /root/workspace/ai-agent-platform/services/fin_data
for t in shareholdercount topholder topflowholder sharecapital; do
  echo "=== $t 全市场（近365天） $(date '+%H:%M:%S') ==="
  ./.venv/bin/python3 crawl/crawl_xtick.py --task "$t" --trade-date 2026-08-21 || echo "[$t] 返回非零，继续下一个"
done
echo "=== 行数核验 ==="
MYSQL_PWD='benking&1' mysql -h rm-bp1456x13rgh9413dio.mysql.rds.aliyuncs.com -P 3306 -u root "fin-data" -N -e "
SELECT '股东数', COUNT(*) FROM fundamental_shareholder_count
UNION ALL SELECT '十大股东', COUNT(*) FROM fundamental_top_holder
UNION ALL SELECT '十大流通', COUNT(*) FROM fundamental_top_flow_holder
UNION ALL SELECT '股本表', COUNT(*) FROM fundamental_share_capital;"
echo "=== DONE ==="
