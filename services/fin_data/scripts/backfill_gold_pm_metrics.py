#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回填 gold_pm_daily_snapshot 的 gsr/xau_usd/xag_usd/tips_10y（+ 缺 dxy 的历史行）。

一次性、幂等、可重跑。只写 CUTOFF 及以前；当日及以后留给 crawl。
已有行只更新 4 列（不覆盖已有 dxy）；无行则插入 trade_date + 4 列 + 可选 dxy。

用法（在 services/fin_data 下）：
  ./.venv/bin/python3 scripts/backfill_gold_pm_metrics.py
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core._timeutil import BJ_TZ  # noqa: E402
from core.db_config import (  # noqa: E402
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PORT,
    DB_USER,
    is_mysql,
)
from core.gold_pm_db import to_iso_date  # noqa: E402

CUTOFF = "2026-08-20"
SOURCE = "backfill_fxcm_trycr"
INTERNAL_BASE = os.getenv("FIN_DATA_INTERNAL_BASE_URL", "http://127.0.0.1:8000")
BATCH = 200

DXY_BASE = 50.14348112
DXY_PAIRS = [
    ("EURUSD.FXCM", -0.576),
    ("USDJPY.FXCM", 0.136),
    ("GBPUSD.FXCM", -0.119),
    ("USDCAD.FXCM", 0.091),
    ("USDSEK.FXCM", 0.042),
    ("USDCHF.FXCM", 0.036),
]


def _num(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (int, float)):
        if value != value:
            return None
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _get_json(client: httpx.Client, path: str, params: dict[str, Any]) -> dict[str, Any]:
    r = client.get(path, params=params)
    r.raise_for_status()
    data = r.json()
    return data if isinstance(data, dict) else {}


def _fx_closes(client: httpx.Client, ts_code: str) -> dict[str, float]:
    data = _get_json(
        client,
        "/api/v1/tushare/fx/daily",
        {"ts_code": ts_code, "limit": 1000},
    )
    out: dict[str, float] = {}
    for it in data.get("items") or []:
        date = to_iso_date(it.get("trade_date"))
        close = _num(it.get("bid_close"))
        if date and close is not None and close > 0:
            out[date] = close
    return out


def _tips_y10(client: httpx.Client) -> dict[str, float]:
    data = _get_json(
        client,
        "/api/v1/tushare/rate/us-trycr",
        {"start_date": "20230101", "end_date": CUTOFF.replace("-", ""), "limit": 1500},
    )
    out: dict[str, float] = {}
    for it in data.get("items") or []:
        date = to_iso_date(it.get("date"))
        y10 = _num(it.get("y10"))
        if date and y10 is not None:
            out[date] = y10
    return out


def _dxy_series(client: httpx.Client) -> dict[str, float]:
    by_code: dict[str, dict[str, float]] = {}
    for code, _w in DXY_PAIRS:
        by_code[code] = _fx_closes(client, code)
        print(f"  dxy pair {code}: {len(by_code[code])} days")
    common: set[str] | None = None
    for code, _w in DXY_PAIRS:
        keys = set(by_code[code].keys())
        common = keys if common is None else common & keys
    out: dict[str, float] = {}
    for date in common or []:
        try:
            v = DXY_BASE
            for code, w in DXY_PAIRS:
                v *= by_code[code][date] ** w
            out[date] = round(v, 3)
        except Exception:
            continue
    return out


def _existing_dxy(cur) -> set[str]:
    cur.execute(
        "SELECT trade_date FROM gold_pm_daily_snapshot WHERE dxy IS NOT NULL"
    )
    out: set[str] = set()
    for row in cur.fetchall():
        iso = to_iso_date(row["trade_date"])
        if iso:
            out.add(iso)
    return out


def main() -> int:
    if not is_mysql():
        print(f"DB_TYPE is not mysql, abort. host={DB_HOST} db={DB_NAME}")
        return 1
    import pymysql
    import pymysql.cursors
    from core.db_config import DB_PASSWORD
    from core.db_connection import get_connection

    print(f"fetching FXCM / TIPS / DXY via {INTERNAL_BASE} …")
    with httpx.Client(base_url=INTERNAL_BASE, timeout=90.0) as client:
        xau = _fx_closes(client, "XAUUSD.FXCM")
        print(f"  XAUUSD: {len(xau)} days")
        xag = _fx_closes(client, "XAGUSD.FXCM")
        print(f"  XAGUSD: {len(xag)} days")
        tips = _tips_y10(client)
        print(f"  TIPS y10: {len(tips)} days")
        dxy = _dxy_series(client)
        print(f"  DXY computed: {len(dxy)} days")

    dates = sorted(
        {d for d in (set(xau) | set(xag) | set(tips) | set(dxy)) if d <= CUTOFF}
    )
    if not dates:
        print("no dates to write")
        return 2

    rows: list[tuple] = []
    now = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00")
    for date in dates:
        xau_v = xau.get(date)
        xag_v = xag.get(date)
        gsr = round(xau_v / xag_v, 2) if (xau_v and xag_v and xag_v > 0) else None
        xau_r = round(xau_v, 2) if xau_v is not None else None
        xag_r = round(xag_v, 3) if xag_v is not None else None
        tips_v = round(tips[date], 3) if date in tips else None
        dxy_v = dxy.get(date)
        if gsr is None and xau_r is None and xag_r is None and tips_v is None and dxy_v is None:
            continue
        rows.append((date, gsr, xau_r, xag_r, tips_v, dxy_v, now, SOURCE))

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
        read_timeout=120,
        write_timeout=120,
    )
    try:
        cur = conn.cursor()
        have_dxy = _existing_dxy(cur)
        payload: list[tuple] = []
        dxy_skipped = 0
        for date, gsr, xau_r, xag_r, tips_v, dxy_v, collected_at, source in rows:
            if date in have_dxy:
                dxy_v = None
                dxy_skipped += 1
            payload.append((date, gsr, xau_r, xag_r, tips_v, dxy_v, collected_at, source))

        sql = """
            INSERT INTO gold_pm_daily_snapshot (
                trade_date, gsr, xau_usd, xag_usd, tips_10y, dxy, collected_at, `source`
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s
            )
            ON DUPLICATE KEY UPDATE
                gsr = COALESCE(VALUES(gsr), gsr),
                xau_usd = COALESCE(VALUES(xau_usd), xau_usd),
                xag_usd = COALESCE(VALUES(xag_usd), xag_usd),
                tips_10y = COALESCE(VALUES(tips_10y), tips_10y),
                dxy = COALESCE(dxy, VALUES(dxy))
        """
        affected = 0
        for i in range(0, len(payload), BATCH):
            chunk = payload[i : i + BATCH]
            cur.executemany(sql, chunk)
            affected += int(cur.rowcount or 0)
        conn.commit()

        cur.execute(
            "SELECT COUNT(*) AS n, MIN(trade_date) AS mn, MAX(trade_date) AS mx "
            "FROM gold_pm_daily_snapshot WHERE gsr IS NOT NULL AND trade_date <= %s",
            (CUTOFF,),
        )
        stat = cur.fetchone() or {}
        n_gsr = int(stat.get("n") or 0)
        mn = to_iso_date(stat.get("mn"))
        mx = to_iso_date(stat.get("mx"))

        def _miss(col: str) -> float:
            cur.execute(
                f"SELECT SUM({col} IS NULL) AS m, COUNT(*) AS n "
                "FROM gold_pm_daily_snapshot WHERE trade_date BETWEEN %s AND %s",
                (mn or dates[0], mx or CUTOFF),
            )
            row = cur.fetchone() or {}
            total = int(row.get("n") or 0)
            miss = int(row.get("m") or 0)
            return round(miss / total * 100, 2) if total else 100.0

        print(
            {
                "ok": True,
                "attempted": len(payload),
                "affected": affected,
                "gsr_rows": n_gsr,
                "date_min": mn,
                "date_max": mx,
                "dxy_existing_skipped": dxy_skipped,
                "missing_pct": {
                    "gsr": _miss("gsr"),
                    "xau_usd": _miss("xau_usd"),
                    "xag_usd": _miss("xag_usd"),
                    "tips_10y": _miss("tips_10y"),
                    "dxy": _miss("dxy"),
                },
                "source_span": {
                    "xau": (min(xau) if xau else None, max(xau) if xau else None),
                    "xag": (min(xag) if xag else None, max(xag) if xag else None),
                    "tips": (min(tips) if tips else None, max(tips) if tips else None),
                    "dxy": (min(dxy) if dxy else None, max(dxy) if dxy else None),
                },
            }
        )
        return 0 if n_gsr >= 700 else 3
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
