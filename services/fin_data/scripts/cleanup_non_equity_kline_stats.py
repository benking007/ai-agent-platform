#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""删除 market_kline_stats 里不属于沪深京个股的行。

连续红 K 榜读的是这张表。旧爬虫只排除了指数，ETF / 基金 / other
因此留在榜上。本脚本按 ``a_share_listed_equity_sql`` 清掉这些统计行。

默认只预览，不改库，也不会在部署时自动执行。真正删除必须同时带上：

    python3 scripts/cleanup_non_equity_kline_stats.py --apply --confirm DELETE_NON_EQUITY

不修改 core_instruments，也不回填证券名称。180402 空名称不在本脚本范围。
对不上产品档案的孤立 instrument_id 保留，避免误删无法分类的行。
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db import get_connection  # noqa: E402
from core.symbol_utils import a_share_listed_equity_sql  # noqa: E402

CONFIRM_TOKEN = "DELETE_NON_EQUITY"
SQL_PATH = os.path.join(_HERE, "cleanup_non_equity_kline_stats.sql")


def non_equity_predicate(alias: str = "i") -> str:
    """统计行对应的产品不是沪深京个股。"""
    return f"NOT ({a_share_listed_equity_sql(alias)})"


def preview_non_equity_kline_stats_sql() -> str:
    predicate = non_equity_predicate("i")
    return (
        "SELECT i.market AS market,\n"
        "       LOWER(TRIM(COALESCE(i.instrument_type, ''))) AS instrument_type,\n"
        "       COUNT(*) AS n\n"
        "  FROM `market_kline_stats` k\n"
        "  INNER JOIN `core_instruments` i ON i.id = k.instrument_id\n"
        f" WHERE {predicate}\n"
        " GROUP BY i.market, LOWER(TRIM(COALESCE(i.instrument_type, '')))\n"
        " ORDER BY n DESC, i.market, instrument_type"
    )


def delete_non_equity_kline_stats_sql() -> str:
    """按产品档案删除非沪深京个股的红 K 统计。不删孤立 instrument_id。"""
    predicate = non_equity_predicate("i")
    return (
        "DELETE FROM `market_kline_stats`\n"
        " WHERE `instrument_id` IN (\n"
        "       SELECT i.id\n"
        "         FROM `core_instruments` i\n"
        f"        WHERE {predicate}\n"
        " )"
    )


def documented_cleanup_sql() -> str:
    """给人工审阅的 SQL。内容与脚本执行的语句一致。"""
    return (
        "-- 可选清理，不会随部署自动执行。\n"
        "-- 删除 market_kline_stats 中不属于沪深京个股的行\n"
        "-- （ETF、基金、other、指数、隔离，以及误写入的非 SH/SZ/BJ）。\n"
        "-- 条件与 core.symbol_utils.a_share_listed_equity_sql 一致。\n"
        "-- 不修改 core_instruments，不回填名称。180402 空名称不在本脚本范围。\n"
        "-- 对不上产品档案的孤立 instrument_id 不删。\n"
        "--\n"
        "-- 先预览，确认行数后再执行 DELETE。\n"
        "-- 等价命令：\n"
        "--   python3 scripts/cleanup_non_equity_kline_stats.py\n"
        "--   python3 scripts/cleanup_non_equity_kline_stats.py "
        "--apply --confirm DELETE_NON_EQUITY\n"
        "\n"
        "-- preview\n"
        f"{preview_non_equity_kline_stats_sql()};\n"
        "\n"
        "-- delete（审阅预览后再执行）\n"
        f"{delete_non_equity_kline_stats_sql()};\n"
    )


def _cell(row, key: str, index: int):
    if isinstance(row, dict) or hasattr(row, "keys"):
        return row[key]
    return row[index]


def summarize_non_equity_kline_stats(conn) -> list[dict]:
    cur = conn.execute(preview_non_equity_kline_stats_sql())
    groups = []
    for row in cur.fetchall():
        groups.append(
            {
                "market": _cell(row, "market", 0),
                "instrument_type": _cell(row, "instrument_type", 1),
                "n": int(_cell(row, "n", 2) or 0),
            }
        )
    return groups


def delete_non_equity_kline_stats(conn) -> int:
    cur = conn.execute(delete_non_equity_kline_stats_sql())
    deleted = int(getattr(cur, "rowcount", 0) or 0)
    conn.commit()
    return deleted


def run_cleanup(conn, *, apply: bool) -> dict:
    """预览非个股统计行。``apply`` 为真时才删除并提交。"""
    groups = summarize_non_equity_kline_stats(conn)
    candidates = sum(item["n"] for item in groups)
    deleted = 0
    if apply:
        deleted = delete_non_equity_kline_stats(conn)
    else:
        conn.rollback()
    return {"groups": groups, "candidates": candidates, "deleted": deleted}


def _print_summary(summary: dict, *, apply: bool) -> None:
    print(f"candidates={summary['candidates']} deleted={summary['deleted']} apply={apply}")
    counts = Counter()
    for item in summary["groups"]:
        label = f"{item['market']}:{item['instrument_type'] or '(empty)'}"
        counts[label] += item["n"]
        print(f"  {label} {item['n']}")
    if not summary["groups"]:
        print("  (none)")
    if not apply:
        print(
            "dry-run：未删除。确认后执行 "
            "python3 scripts/cleanup_non_equity_kline_stats.py "
            "--apply --confirm DELETE_NON_EQUITY"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="预览或删除 market_kline_stats 中的非沪深京个股行（默认不改库）"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正删除。必须同时传入 --confirm DELETE_NON_EQUITY",
    )
    parser.add_argument(
        "--confirm",
        default="",
        help="确认口令，必须等于 DELETE_NON_EQUITY",
    )
    args = parser.parse_args(argv)
    if args.apply and args.confirm != CONFIRM_TOKEN:
        print(
            "拒绝删除：需要同时传入 --apply --confirm DELETE_NON_EQUITY",
            file=sys.stderr,
        )
        print("不加 --apply 只会预览，不会改库。", file=sys.stderr)
        return 2

    conn = get_connection()
    try:
        summary = run_cleanup(conn, apply=args.apply)
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()
    _print_summary(summary, apply=args.apply)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
