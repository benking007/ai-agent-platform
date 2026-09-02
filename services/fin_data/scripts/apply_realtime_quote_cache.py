#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""执行 migrations/20260822_realtime_quote_cache.sql（幂等）。

用法（在 services/fin_data 下）：
  ./.venv/bin/python3 scripts/apply_realtime_quote_cache.py
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
_SQL = os.path.join(_FINDATA_ROOT, "migrations", "20260822_realtime_quote_cache.sql")
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_config import (  # noqa: E402
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PORT,
    DB_USER,
    is_mysql,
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
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
            (DB_NAME, "realtime_quote_cache"),
        )
        if not cur.fetchone():
            print("MISSING TABLE realtime_quote_cache")
            return 2
        cur.execute("SHOW FULL COLUMNS FROM `realtime_quote_cache`")
        cols = cur.fetchall()
        print("\n=== realtime_quote_cache ===")
        expected = {
            "symbol",
            "price",
            "change_pct",
            "currency",
            "source",
            "fetched_at",
            "note",
        }
        got = {r["Field"] for r in cols}
        for r in cols:
            print(f"  {r['Field']:16} {r['Type']:16} {r.get('Comment') or ''}")
        missing = expected - got
        if missing:
            print("MISSING COLUMNS:", sorted(missing))
            return 2
        print("columns ok")
        return 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
