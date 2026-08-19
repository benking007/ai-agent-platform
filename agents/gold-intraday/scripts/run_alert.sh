#!/bin/bash
# gold-intraday 事件告警：高频自检，静默除非"可入场买点达成"。cron: */30 9-14 & 21-23,0-1 * * 1-5
cd /root/workspace/ai-agent-platform/agents/gold-intraday || exit 1
set -a; source /root/.agim/env 2>/dev/null; set +a
mkdir -p data reports
/usr/bin/python3 scripts/gold_intraday.py --alert >> data/alert.log 2>&1
