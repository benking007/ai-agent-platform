#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Create the yahoo_cdn table used by yahoo_finance_client DB cache."""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.db_connection import _schema_uses_mysql, get_db_type, get_yahoo_cache_sqlite_path  # noqa: E402
from clients.yahoo_finance_client import _ensure_yahoo_cdn_table, _get_cache_db  # noqa: E402


def main() -> int:
    conn = _get_cache_db()
    try:
        try:
            _ensure_yahoo_cdn_table(conn)
            row = conn.execute("SELECT COUNT(*) AS cnt FROM yahoo_cdn").fetchone()
        except Exception as exc:  # noqa: BLE001
            print(f"failed to initialize yahoo_cdn on db_type={get_db_type()}: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        count = row["cnt"] if isinstance(row, dict) else row[0]
        cache_backend = "mysql" if _schema_uses_mysql(conn) else f"sqlite:{get_yahoo_cache_sqlite_path()}"
        print(f"db_type={get_db_type()} cache_backend={cache_backend} yahoo_cdn rows={count}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
