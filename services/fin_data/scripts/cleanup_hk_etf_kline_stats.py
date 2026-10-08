#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""删除 market_hk_kline_stats 里 instrument_type=etf 的行。

港股红 K 排行只保留 listed equity。ETF 日线可以留在行情表，但不应留在
``market_hk_kline_stats``。本脚本按 ``core_instruments.instrument_type``
判断，只删这张统计表里的 ETF 行。

不删 ``core_instruments``，不删旧表 ``hk_kline_stats``，不删 equity / index /
other，也对不上档案的孤立 instrument_id 保留。

默认只打印，不写库。确认清单后加 ``--apply``。

主机::

    cd /root/workspace/ai-agent-platform/services/fin_data
    set -a; . ./.env; . /etc/fin-data-prod.env; set +a
    python3 scripts/cleanup_hk_etf_kline_stats.py
    python3 scripts/cleanup_hk_etf_kline_stats.py --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from core.db import get_connection  # noqa: E402


def _etf_type_sql(alias: str = "i") -> str:
    prefix = f"{alias}." if alias else ""
    return f"LOWER(TRIM(COALESCE({prefix}instrument_type, ''))) = 'etf'"


def preview_hk_etf_kline_stats_sql() -> str:
    return (
        "SELECT COUNT(*) AS row_count,\n"
        "       COUNT(DISTINCT k.instrument_id) AS instruments\n"
        "  FROM `market_hk_kline_stats` k\n"
        "  INNER JOIN `core_instruments` i ON i.id = k.instrument_id\n"
        f" WHERE {_etf_type_sql('i')}"
    )


def delete_hk_etf_kline_stats_sql() -> str:
    """只删统计行。子查询读 core_instruments，不修改产品档案。"""
    return (
        "DELETE FROM `market_hk_kline_stats`\n"
        " WHERE `instrument_id` IN (\n"
        "       SELECT i.id\n"
        "         FROM `core_instruments` i\n"
        f"        WHERE {_etf_type_sql('i')}\n"
        " )"
    )


def _cell(row, key: str, index: int):
    if isinstance(row, dict) or hasattr(row, "keys"):
        return row[key]
    return row[index]


def summarize_hk_etf_kline_stats(conn) -> dict:
    cur = conn.execute(preview_hk_etf_kline_stats_sql())
    row = cur.fetchone()
    rows = int(_cell(row, "row_count", 0) or 0) if row else 0
    instruments = int(_cell(row, "instruments", 1) or 0) if row else 0
    return {"rows": rows, "instruments": instruments}


def delete_hk_etf_kline_stats(conn) -> int:
    cur = conn.execute(delete_hk_etf_kline_stats_sql())
    deleted = int(getattr(cur, "rowcount", 0) or 0)
    conn.commit()
    return deleted


def run_cleanup(conn, *, apply: bool) -> dict:
    """预览 ETF 统计行。``apply`` 为真时才删除并提交。"""
    summary = summarize_hk_etf_kline_stats(conn)
    deleted = 0
    if apply:
        deleted = delete_hk_etf_kline_stats(conn)
    else:
        try:
            conn.rollback()
        except Exception:
            pass
    return {
        "rows": summary["rows"],
        "instruments": summary["instruments"],
        "deleted": deleted,
    }


def _print_summary(summary: dict, *, apply: bool) -> None:
    print(
        f"candidates={summary['rows']} instruments={summary['instruments']} "
        f"deleted={summary['deleted']} apply={apply}"
    )
    if not apply:
        print("dry-run：未删除。确认后执行 python3 scripts/cleanup_hk_etf_kline_stats.py --apply")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="预览或删除 market_hk_kline_stats 中的 ETF 行（默认不改库）"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正删除 instrument_type=etf 的统计行。不加这个参数只打印",
    )
    args = parser.parse_args(argv)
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
