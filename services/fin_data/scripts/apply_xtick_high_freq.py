#!/usr/bin/env python3
"""历史 XTick 表结构迁移工具（幂等，不采集数据）。

XTick 采集已于 2026-09-04 停用；此脚本仅为既有部署的 schema 审计保留，
不得把执行迁移理解为恢复采集或启用任何 cron。
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
_SQL = os.path.join(_FINDATA_ROOT, "migrations", "20260823_xtick_high_freq.sql")
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_config import (
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PORT,
    DB_USER,
    is_mysql,
)

EXPECTED = (
    "market_minute_kline",
    "market_auction_detail",
    "market_limit_board_daily",
    "market_auction_emotion_daily",
    "text_news_multi_source",
)


def _split_sql(path: str) -> list[str]:
    statements: list[str] = []
    buf: list[str] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            buf.append(line)
            if stripped.endswith(";"):
                statements.append("\n".join(buf).strip())
                buf = []
    if buf:
        statements.append("\n".join(buf).strip())
    return statements


def main() -> int:
    if not is_mysql():
        print(f"DB_TYPE is not mysql, abort. host={DB_HOST} db={DB_NAME}")
        return 1
    if not os.path.isfile(_SQL):
        print(f"missing {_SQL}")
        return 1
    import pymysql
    import pymysql.cursors
    from core.db_config import DB_PASSWORD
    from core.db_connection import get_connection

    conn = get_connection(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=15,
        read_timeout=60,
        write_timeout=60,
    )
    try:
        cur = conn.cursor()
        for stmt in _split_sql(_SQL):
            cur.execute(stmt)
        conn.commit()
        print(f"applied {_SQL} on {DB_HOST}/{DB_NAME} as {DB_USER}")
        cur.execute(
            "SELECT TABLE_NAME FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME IN ("
            + ",".join(["%s"] * len(EXPECTED))
            + ") ORDER BY TABLE_NAME",
            (DB_NAME, *EXPECTED),
        )
        found = {r["TABLE_NAME"] for r in cur.fetchall()}
        missing = [n for n in EXPECTED if n not in found]
        print(f"tables ok={sorted(found)} missing={missing}")
        return 1 if missing else 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
