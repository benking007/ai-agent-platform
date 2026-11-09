#!/usr/bin/env python3
"""Explicit new-product migrations, under a MySQL advisory lock. No provider calls."""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.db_config import is_mysql
from core.db_connection import get_connection
from core import open_market_products, open_announcement_catalog
from financial_products.archive import migrate as financial
from open_products import (store, tushare_macro_cache, cb_cache, supplementary_cache,
                           announcement_archive, research_archive, research_native, chain_native, tail_issue_store, etf_realtime, stock_flow_market)


def migrate(conn, mysql, *, base_schema=False):
    if mysql:
        cur = conn.cursor()
        cur.execute("SELECT GET_LOCK('financial-open-platform-schema-v5',10) AS acquired")
        if cur.fetchone()["acquired"] != 1:
            raise RuntimeError("Another schema migration is running")
    try:
        if base_schema:
            from core.open_platform_bootstrap import migrate as base
            base(conn,mysql=mysql)
        else:
            from core.open_platform_bootstrap import ensure_core_instruments_integrity
            ensure_core_instruments_integrity(conn, mysql=mysql)
        # These functions only create/upgrade their explicitly owned tables.
        financial(conn)
        open_market_products.initialize(conn)
        store.initialize(conn, mysql=mysql)
        tushare_macro_cache.initialize(conn, mysql=mysql)
        cb_cache.initialize(conn, mysql=mysql)
        supplementary_cache.initialize(conn)
        open_announcement_catalog.migrate(conn)
        announcement_archive.migrate(conn)
        research_archive.migrate(conn)
        research_native.migrate(conn)
        chain_native.migrate(conn)
        tail_issue_store.migrate(conn)
        etf_realtime.migrate(conn)
        stock_flow_market.migrate(conn)
        conn.execute("CREATE TABLE IF NOT EXISTS open_platform_schema(schema_version INTEGER PRIMARY KEY,applied_at VARCHAR(32) NOT NULL)")
        from datetime import datetime, timezone
        conn.execute("INSERT OR IGNORE INTO open_platform_schema VALUES(%s,%s)",
                     (6, datetime.now(timezone.utc).isoformat()))
        conn.commit()
    finally:
        if mysql:
            cur = conn.cursor()
            cur.execute("SELECT RELEASE_LOCK('financial-open-platform-schema-v5')")
            cur.close()


if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-schema",action="store_true",help="Explicitly create missing phase1 core/market/mirror tables, preserving existing roles")
    args=parser.parse_args()
    connection = get_connection()
    try:
        migrate(connection, is_mysql(),base_schema=args.base_schema)
        print(json.dumps({"service": "fin-data-open-data", "schemaVersion": 6, "status": "migrated"}))
    finally:
        connection.close()
