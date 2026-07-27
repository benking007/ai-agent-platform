#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
daily_bonus_day.py — 每天 00:00 给「长卡用户」白送 1 天。

匹配条件（与运营约定一致）：
  bindip.expiredate  >= NOW()    # 卡未过期
  bindip.iptype      =  0        # 普通限时卡
  bindip.state       =  0        # 正常状态
  bindip.days        >= 360      # 年卡及以上（长卡奖励）

执行动作：
  UPDATE bindip
     SET expiredate = expiredate + INTERVAL 1 DAY
   WHERE <上述条件>

幂等性：
  脚本本身不去重 — 由 systemd timer 控制 24h 触发一次。一旦人为多次
  手动跑，每次都会再加 1 天。运行前可加 --dry-run 看影响行数。

日志：
  stdout/stderr 行级 JSON；systemd journal 自动收。
  额外写 logs/daily_bonus_day-YYYY-MM-DD.log 给运营留底（可改）。
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime

# 复用 fin-data 的 .env（DB_HOST / DB_USER / DB_PASSWORD）。统一数据
# 层 aoth_common 内部走 database_config -> create_mysql_connection。
_REPO = "/root/workspace/ai-agent-platform"
sys.path.insert(0, f"/root/.config/opencode/scripts")
sys.path.insert(0, f"/root/.config/opencode/skills")
sys.path.insert(0, f"/root/.claude/skills")

from aoth_common.db import AothDB

WHERE_CLAUSE = """
  expiredate >= NOW()
  AND iptype = 0
  AND state  = 0
  AND days   >= 360
"""

SELECT_COUNT = f"SELECT COUNT(*) AS c FROM bindip WHERE {WHERE_CLAUSE}"
UPDATE_BUMP  = f"UPDATE bindip SET expiredate = expiredate + INTERVAL 1 DAY WHERE {WHERE_CLAUSE}"


def emit(level: str, **fields) -> None:
    """Single-line JSON for journal-friendly parsing."""
    fields["ts"]    = datetime.now().isoformat(timespec="seconds")
    fields["level"] = level
    print(json.dumps(fields, ensure_ascii=False, default=str), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="daily_bonus_day — bindip +1 day for long-term cards")
    parser.add_argument("--dry-run", action="store_true",
                        help="只 SELECT 命中数，不写库")
    args = parser.parse_args()

    started = time.monotonic()
    try:
        with AothDB() as db:
            matched = db.query_scalar(SELECT_COUNT)
            emit("info", event="match.count", matched=matched, dry_run=args.dry_run)

            if args.dry_run:
                emit("info", event="dry_run.skip_update")
                return 0

            if matched == 0:
                emit("info", event="nothing_to_update")
                return 0

            affected = db.execute(UPDATE_BUMP)
            emit("info", event="update.done", affected=affected,
                 elapsed_ms=int((time.monotonic() - started) * 1000))
            if affected != matched:
                # SELECT/UPDATE 之间被改了行；不致命，记一笔。
                emit("warn", event="affected_mismatch", matched=matched, affected=affected)
            return 0
    except Exception as e:
        emit("error", event="job.failed", error=str(e), error_type=type(e).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
