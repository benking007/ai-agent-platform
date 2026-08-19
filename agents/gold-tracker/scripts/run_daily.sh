#!/bin/bash
# gold-tracker 长效日报：评分 + 推钉群/邮件。cron: 0 8 * * 1-5
cd /root/workspace/ai-agent-platform/agents/gold-tracker || exit 1
set -a; source /root/.agim/env 2>/dev/null; set +a
D=$(date +%F); Y=$(date +%Y%m%d)
mkdir -p data reports
/usr/bin/python3 scripts/gold_score.py >> data/gold.log 2>&1 || exit 1
/usr/bin/python3 scripts/dispatch.py --title "黄金基本面定义框架·日报 $D" \
    --md "reports/gold-daily-$Y.md" --channels email,dingtalk >> data/gold.log 2>&1
