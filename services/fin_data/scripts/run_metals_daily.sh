#!/bin/bash
set -euo pipefail
cd /root/workspace/ai-agent-platform/services/fin_data
set -a
source .env
source /etc/fin-data-prod.env
set +a
export TZ=Asia/Shanghai
# silver-factors 读时现算 global_metal_etp_flow（SLV shares_nav_proxy）+ holdings 覆盖说明，
# 本批次 etf+flow 写入后即可读，无需另建计算步骤或落表。
exec .venv/bin/python scripts/collect_metals.py --end "$(date +%F)" --max-seconds 600 --only futures,etf,flow,spread
