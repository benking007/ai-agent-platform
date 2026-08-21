#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""债券快照新鲜度巡检：MAX(trade_date) 落后最近 3 个交易日则钉钉告警。

调度：APScheduler cron_tasks（Asia/Shanghai，0=周一）工作日 09:30
  cron_expr = 30 9 * * 0-4

正常静默退出 0；过期则复用 redk dispatch 推送后退出 1。

用法:
    python3 crawl/crawl_bond_freshness.py
    python3 crawl/crawl_bond_freshness.py --dry-run
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any

import _repo_root  # noqa: F401

from strategies.redk.common import DISPATCH_PATH, dispatch_markdown

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("bond_freshness")

BJ_TZ = timezone(timedelta(hours=8))
STALE_TRADE_DAYS = 3


def _today() -> date:
    return datetime.now(BJ_TZ).date()


def _as_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) < 8:
        return None
    try:
        return datetime.strptime(digits[:8], "%Y%m%d").date()
    except ValueError:
        return None


def _weekday_fallback(today: date, n: int) -> list[date]:
    out: list[date] = []
    cur = today
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur)
        cur -= timedelta(days=1)
        if (today - cur).days > 21:
            break
    return out


def _recent_trade_days(n: int = STALE_TRADE_DAYS) -> list[date]:
    today = _today()
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT trade_date FROM `core_trade_calendar` "
                "WHERE market IN ('SH','SZ') AND is_trade_day = 1 "
                "AND trade_date <= %s "
                "ORDER BY trade_date DESC LIMIT %s",
                (today.isoformat(), n),
            ).fetchall()
            days: list[date] = []
            seen: set[date] = set()
            for row in rows or []:
                d = _as_date(row["trade_date"] if isinstance(row, dict) else row[0])
                if d and d not in seen:
                    seen.add(d)
                    days.append(d)
            if len(days) >= n:
                return days[:n]
            rows = conn.execute(
                "SELECT cal_date FROM tushare_trade_cal "
                "WHERE is_open = 1 AND cal_date <= %s "
                "ORDER BY cal_date DESC LIMIT %s",
                (today.strftime("%Y%m%d"), n * 2),
            ).fetchall()
            days = []
            seen = set()
            for row in rows or []:
                d = _as_date(row["cal_date"] if isinstance(row, dict) else row[0])
                if d and d not in seen:
                    seen.add(d)
                    days.append(d)
                if len(days) >= n:
                    break
            if days:
                return days[:n]
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("交易日历查询失败，回退工作日近似: %s", exc)
    return _weekday_fallback(today, n)


def _max_table_date(table: str) -> date | None:
    from core.db import get_connection

    conn = get_connection()
    try:
        row = conn.execute(
            f"SELECT MAX(trade_date) AS mx FROM `{table}`"
        ).fetchone()
        if not row:
            return None
        return _as_date(row["mx"] if isinstance(row, dict) else row[0])
    finally:
        conn.close()


def _max_snapshot_date() -> date | None:
    return _max_table_date("bond_daily_snapshot")


def main() -> int:
    parser = argparse.ArgumentParser(description="债券快照新鲜度巡检")
    parser.add_argument("--dry-run", action="store_true", help="只判断不过钉钉")
    args = parser.parse_args()

    recent = _recent_trade_days(STALE_TRADE_DAYS)
    expected = recent[0] if recent else _today()
    threshold = recent[-1] if recent else _today() - timedelta(days=5)
    latest = _max_snapshot_date()
    curve_latest = _max_table_date("bond_curve_daily")
    latest_s = latest.isoformat() if latest else "N/A"
    curve_s = curve_latest.isoformat() if curve_latest else "N/A"
    expected_s = expected.isoformat()

    snap_ok = latest is not None and latest >= threshold
    curve_ok = curve_latest is not None and curve_latest >= threshold
    if snap_ok and curve_ok:
        if args.dry_run:
            print(
                f"债券新鲜度正常：快照 {latest_s}，曲线 {curve_s}，期望 {expected_s}"
            )
        return 0

    text = (
        f"债券数据过期：快照最新 {latest_s}，曲线最新 {curve_s}，期望 {expected_s}"
    )
    logger.warning(text)
    if args.dry_run:
        print(text)
        return 1
    if not DISPATCH_PATH.is_file():
        logger.error("dispatch 不存在: %s", DISPATCH_PATH)
        print(text)
        return 1
    event_key = f"bond_freshness_{_today().isoformat()}"
    result = dispatch_markdown(
        "债券快照过期",
        text,
        event_key=event_key,
        report_name=f"{event_key}.md",
    )
    if not result.get("ok"):
        logger.error("钉钉推送失败: %s", result)
    print(text)
    return 1


if __name__ == "__main__":
    sys.exit(main())
