#!/usr/bin/env python3
"""一次性：回填 bond_etf_daily（yfinance 限频窗口重试）。幂等。"""
import logging
import sys
import time

sys.path.insert(0, "/root/workspace/ai-agent-platform/services/fin_data")
logging.disable(logging.WARNING)

import httpx
import pymysql
import pymysql.cursors
from core.db_config import DB_CHARSET, DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER
from core.db_connection import get_connection
from scripts.backfill_bond_curve import ETF_SYMBOLS, _fetch_etf, _upsert_etf

t0 = time.time()
rows_by = {}
with httpx.Client(base_url="http://127.0.0.1:8000", timeout=90.0) as client:
    for sym in ETF_SYMBOLS:
        rows, err = _fetch_etf(client, sym)
        if err:
            print(f"{sym}: SKIP {err}")
        else:
            rows_by[sym] = rows
            print(f"{sym}: {len(rows)} bars", flush=True)

conn = get_connection(
    host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
    database=DB_NAME, charset=DB_CHARSET,
    cursorclass=pymysql.cursors.DictCursor, autocommit=False,
    connect_timeout=15, read_timeout=120, write_timeout=120,
)
try:
    cur = conn.cursor()
    for sym, rows in rows_by.items():
        wrote = _upsert_etf(cur, rows)
        print(f"wrote {sym}: {wrote}", flush=True)
    conn.commit()
    cur.execute("SELECT symbol, COUNT(*) n FROM bond_etf_daily GROUP BY symbol ORDER BY symbol")
    print("stat:", [(r["symbol"], int(r["n"])) for r in cur.fetchall()])
finally:
    conn.close()

print(f"DONE in {time.time()-t0:.0f}s")
