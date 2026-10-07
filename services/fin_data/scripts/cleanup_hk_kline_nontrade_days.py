#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""删除港股红 K 统计里落在非交易日上的行。默认只打印，不写库。

2026-10-01（港股假期）和 2026-10-03（周六）各有一批与前一交易日完全相同的
``market_hk_kline_stats`` 行。定时任务不会跑这段删除。确认清单后加 ``--apply``。

开市日来自 ``core_trade_calendar``（market='HK'，is_trade_day=1）。没有港股行时
改用 ``tushare_trade_cal`` 里交易所为 HKEX/HK/XHKG/SEHK 的开市日。日历为空则拒绝
``--apply``，避免把交易日误删。日历标明开市的日期永远不删。

用法（在 services/fin_data 下）::

    python3 scripts/cleanup_hk_kline_nontrade_days.py
    python3 scripts/cleanup_hk_kline_nontrade_days.py --dates 2026-10-01,2026-10-03
    python3 scripts/cleanup_hk_kline_nontrade_days.py --dates 2026-10-01,2026-10-03 --apply

补 2026-10-05 不在本脚本里。日历确认为开市日后执行::

    python3 crawl/crawl_hk_kline_stats.py --date 20261005
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from crawl.crawl_hk_kline_stats import (  # noqa: E402
    _cell,
    _date_key,
    _key_to_iso,
    load_hk_open_days,
)

# 旧表按 date，新表按 trade_date。两处都要清，否则健康检查回退仍会看到脏日。
_TARGETS = (
    ("market_hk_kline_stats", "trade_date"),
    ("hk_kline_stats", "date"),
)


def _variants(key: str) -> tuple[str, str]:
    iso = _key_to_iso(key)
    return iso, key


def select_bogus_dates(
    open_days: set[str],
    present_keys: set[str],
    *,
    only: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """返回 (可删的 YYYYMMDD, 被日历保护而留下的 YYYYMMDD)。

    ``open_days`` 为空时不选任何日期。``only`` 若给出，只考虑这些日期，
    其中的开市日放进第二组，不删除。
    """
    if not open_days:
        return [], sorted(only or [])
    pool = present_keys if only is None else set(only)
    bogus = sorted(key for key in pool if key and key not in open_days)
    protected = sorted(key for key in pool if key and key in open_days and only is not None)
    return bogus, protected


def load_present_dates(conn: Any) -> dict[str, dict[str, int]]:
    """每张表里出现过的日期 → 行数。键是 YYYYMMDD。"""
    found: dict[str, dict[str, int]] = {}
    for table, column in _TARGETS:
        counts: dict[str, int] = {}
        try:
            rows = conn.execute(
                f"SELECT `{column}` AS d, COUNT(*) AS n FROM `{table}` GROUP BY `{column}`"
            ).fetchall()
        except Exception:
            _rollback(conn)
            found[table] = {}
            continue
        for row in rows:
            key = _date_key(_cell(row, "d", 0))
            if not key:
                continue
            counts[key] = counts.get(key, 0) + int(_cell(row, "n", 1) or 0)
        found[table] = counts
    return found


def _rollback(conn: Any) -> None:
    try:
        conn.rollback()
    except Exception:
        return


def delete_dates(conn: Any, keys: list[str]) -> dict[str, int]:
    """按 ISO 与 YYYYMMDD 两种写法删除。调用方负责 commit。"""
    removed: dict[str, int] = {}
    for table, column in _TARGETS:
        total = 0
        for key in keys:
            iso, compact = _variants(key)
            cur = conn.execute(
                f"DELETE FROM `{table}` WHERE `{column}` IN (%s, %s)",
                (iso, compact),
            )
            total += int(getattr(cur, "rowcount", 0) or 0)
        removed[table] = total
    return removed


def _parse_dates(raw: str) -> set[str]:
    keys = set()
    for part in raw.split(","):
        key = _date_key(part.strip())
        if len(key) != 8:
            raise argparse.ArgumentTypeError(f"非法日期: {part!r}")
        keys.add(key)
    return keys


def build_report(
    open_days: set[str],
    calendar: str,
    present: dict[str, dict[str, int]],
    *,
    only: set[str] | None,
) -> dict[str, Any]:
    present_keys: set[str] = set()
    for counts in present.values():
        present_keys.update(counts)
    bogus, protected = select_bogus_dates(open_days, present_keys, only=only)
    preview = []
    for key in bogus:
        preview.append(
            {
                "trade_date": _key_to_iso(key),
                "rows": {table: counts.get(key, 0) for table, counts in present.items()},
            }
        )
    return {
        "calendar": calendar,
        "open_day_count": len(open_days),
        "bogus": preview,
        "protected_open_days": [_key_to_iso(key) for key in protected],
        "apply_allowed": bool(open_days) and bool(bogus),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清理港股红 K 非交易日脏行（默认不删除）")
    parser.add_argument(
        "--dates",
        default="",
        help="只处理这些日期，逗号分隔。不传则处理两张表里所有非开市日",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正删除。不加这个参数只打印将要删除的日期",
    )
    args = parser.parse_args(argv)
    only = _parse_dates(args.dates) if args.dates else None

    from core.db import get_connection, init_db

    init_db()
    conn = get_connection()
    try:
        open_days, calendar = load_hk_open_days(conn)
        present = load_present_dates(conn)
        report = build_report(open_days, calendar, present, only=only)
        print(
            f"calendar={report['calendar']} open_days={report['open_day_count']} "
            f"bogus={len(report['bogus'])} apply={args.apply}"
        )
        for item in report["bogus"]:
            print(f"  {item['trade_date']} rows={item['rows']}")
        if report["protected_open_days"]:
            print("protected (open days, not deleted): " + ",".join(report["protected_open_days"]))
        if not args.apply:
            print("dry-run: 未执行 DELETE。确认后加 --apply。")
            return 0
        if not open_days:
            print("拒绝删除: 没有港股开市日日历，无法区分交易日。", file=sys.stderr)
            return 2
        keys = [_date_key(item["trade_date"]) for item in report["bogus"]]
        if not keys:
            print("没有可删除的非交易日行。")
            return 0
        removed = delete_dates(conn, keys)
        conn.commit()
        print(f"deleted {removed}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
