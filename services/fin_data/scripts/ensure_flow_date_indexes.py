#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""幂等补 flow.dragon_tiger(trade_date) / flow.popularity(date) 索引。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

INDEXES = (
    ("flow", "dragon_tiger", "idx_dragon_tiger_trade_date", "trade_date"),
    ("flow", "popularity", "idx_popularity_date", "date"),
)


def _index_exists(conn, schema: str, table: str, index_name: str) -> bool:
    cur = conn.execute(
        """
        SELECT 1 AS ok
          FROM information_schema.STATISTICS
         WHERE TABLE_SCHEMA = ?
           AND TABLE_NAME = ?
           AND INDEX_NAME = ?
         LIMIT 1
        """,
        (schema, table, index_name),
    )
    return cur.fetchone() is not None


def ensure_indexes(conn) -> list[tuple[str, str]]:
    """返回 [(index_name, created|exists), ...]。"""
    results: list[tuple[str, str]] = []
    for schema, table, index_name, column in INDEXES:
        if _index_exists(conn, schema, table, index_name):
            results.append((index_name, "exists"))
            continue
        conn.execute(
            f"CREATE INDEX `{index_name}` ON `{schema}`.`{table}` (`{column}`)"
        )
        results.append((index_name, "created"))
    conn.commit()
    return results


def main() -> int:
    from core.db_connection import get_connection

    conn = get_connection()
    try:
        for name, status in ensure_indexes(conn):
            print(f"{name}: {status}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
