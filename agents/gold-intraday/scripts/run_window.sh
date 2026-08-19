#!/bin/bash
# gold-intraday 短线时段播报：$1=afternoon|evening|premarket。cron: 30 14/20/8 * * 1-5
cd /root/workspace/ai-agent-platform/agents/gold-intraday || exit 1
set -a; source /root/.agim/env 2>/dev/null; set +a
W="${1:-afternoon}"; D=$(date +%F); Y=$(date +%Y%m%d)
WN=$W
case "$W" in afternoon) WN="下午场";; evening) WN="夜盘场";; premarket) WN="盘前场";; esac
mkdir -p data reports
/usr/bin/python3 scripts/gold_intraday.py --window "$W" >> data/intraday.log 2>&1 || exit 1
/usr/bin/python3 scripts/dispatch.py --title "黄金积存金短线·$WN $D" \
    --md "reports/gold-intraday-$Y-$W.md" --channels email,dingtalk >> data/intraday.log 2>&1
