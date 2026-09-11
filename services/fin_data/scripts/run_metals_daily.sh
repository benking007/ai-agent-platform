#!/bin/bash
set -euo pipefail
cd /root/workspace/ai-agent-platform/services/fin_data
set -a
source .env
source /etc/fin-data-prod.env
set +a
export TZ=Asia/Shanghai
exec .venv/bin/python scripts/collect_metals.py --end "$(date +%F)" --max-seconds 600 --only futures,etf,flow,spread
