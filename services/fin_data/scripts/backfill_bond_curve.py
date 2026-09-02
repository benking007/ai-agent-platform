#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回填 bond_curve_daily（美债 3 年 + 快照中债）与 bond_etf_daily（5 只 ETF）。

幂等可重跑。美债 ON DUPLICATE KEY UPDATE 只更新美债列，不碰中债列。
中债只从 bond_daily_snapshot 复制，不假装问财历史回填。
ETF 走 /api/v1/web/history（接口 days 上限 365）；单 symbol 失败跳过。

用法（在 services/fin_data 下）：
  ./.venv/bin/python3 scripts/backfill_bond_curve.py
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import httpx

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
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

BJ_TZ = timezone(timedelta(hours=8))
INTERNAL_BASE = os.getenv("FIN_DATA_INTERNAL_BASE_URL", "http://127.0.0.1:8000")
US_START = date(2023, 8, 1)
CHUNK_DAYS = 400
ETF_SYMBOLS = ("TLT", "IEF", "SHY", "HYG", "LQD")
# /web/history 上限 365 个交易日（≥300 验收）；730 会被接口 422
ETF_HISTORY_DAYS = 365
SOURCE_US = "backfill_us_tycr"
SOURCE_TIPS = "backfill_us_trycr"
SOURCE_CN = "backfill_snapshot"

US_API_TO_COL = (
    ("m1", "us_m1"),
    ("m3", "us_m3"),
    ("m6", "us_m6"),
    ("y1", "us_y1"),
    ("y2", "us_y2"),
    ("y3", "us_y3"),
    ("y5", "us_y5"),
    ("y7", "us_y7"),
    ("y10", "us_y10"),
    ("y20", "us_y20"),
    ("y30", "us_y30"),
)
US_COLS = [col for _api, col in US_API_TO_COL]
CN_COLS = ("cn_1y", "cn_2y", "cn_5y", "cn_10y", "cn_30y")


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        value = float(value)
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n:
        return None
    return n


def _iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    s = str(value).strip()
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def _today() -> date:
    return datetime.now(BJ_TZ).date()


def _date_chunks(start: date, end: date, max_days: int) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=max_days - 1), end)
        out.append((cur, chunk_end))
        cur = chunk_end + timedelta(days=1)
    return out


def _get_json(client: httpx.Client, path: str, params: dict[str, Any]) -> dict[str, Any]:
    r = client.get(path, params=params)
    r.raise_for_status()
    data = r.json()
    return data if isinstance(data, dict) else {}


def _fetch_us_tycr(client: httpx.Client) -> tuple[dict[str, dict[str, float]], list[str]]:
    by_date: dict[str, dict[str, float]] = {}
    errors: list[str] = []
    for start, end in _date_chunks(US_START, _today(), CHUNK_DAYS):
        params = {
            "start_date": start.strftime("%Y%m%d"),
            "end_date": end.strftime("%Y%m%d"),
            "limit": 500,
        }
        try:
            data = _get_json(client, "/api/v1/tushare/rate/us-tycr", params)
        except Exception as exc:
            errors.append(f"us-tycr {start}/{end}: {exc}")
            continue
        items = data.get("items") if isinstance(data.get("items"), list) else []
        for it in items:
            if not isinstance(it, dict):
                continue
            iso = _iso_date(it.get("date"))
            if not iso:
                continue
            row = by_date.setdefault(iso, {})
            for api, col in US_API_TO_COL:
                val = _num(it.get(api))
                if val is not None:
                    row[col] = val
        print(f"  us-tycr {start}~{end}: items={len(items)} dates={len(by_date)}")
    return by_date, errors


def _fetch_us_tips(client: httpx.Client) -> tuple[dict[str, float], list[str]]:
    out: dict[str, float] = {}
    errors: list[str] = []
    for start, end in _date_chunks(US_START, _today(), CHUNK_DAYS):
        params = {
            "start_date": start.strftime("%Y%m%d"),
            "end_date": end.strftime("%Y%m%d"),
            "limit": 500,
        }
        try:
            data = _get_json(client, "/api/v1/tushare/rate/us-trycr", params)
        except Exception as exc:
            errors.append(f"us-trycr {start}/{end}: {exc}")
            continue
        items = data.get("items") if isinstance(data.get("items"), list) else []
        for it in items:
            if not isinstance(it, dict):
                continue
            iso = _iso_date(it.get("date"))
            y10 = _num(it.get("y10"))
            if iso and y10 is not None:
                out[iso] = y10
        print(f"  us-trycr {start}~{end}: items={len(items)} dates={len(out)}")
    return out, errors


def _fetch_etf(client: httpx.Client, symbol: str) -> tuple[list[dict[str, Any]], str | None]:
    try:
        data = _get_json(
            client,
            "/api/v1/web/history",
            {"symbol": symbol, "market": "US", "days": ETF_HISTORY_DAYS},
        )
    except Exception as exc:
        return [], f"{symbol}: {exc}"
    if not isinstance(data, dict) or data.get("success") is False:
        err = (data or {}).get("error") if isinstance(data, dict) else "invalid"
        return [], f"{symbol}: {err}"
    points = data.get("points") if isinstance(data.get("points"), list) else []
    bars: list[tuple[str, float]] = []
    for row in points:
        if not isinstance(row, dict):
            continue
        iso = _iso_date(row.get("date"))
        close = _num(row.get("close"))
        if iso and close is not None:
            bars.append((iso, close))
    bars.sort(key=lambda x: x[0])
    out: list[dict[str, Any]] = []
    prev: float | None = None
    for iso, close in bars:
        chg = None
        if prev not in (None, 0):
            chg = round((close - prev) / prev * 100.0, 4)
        out.append({"trade_date": iso, "symbol": symbol, "close": close, "change_pct": chg})
        prev = close
    return out, None


def _upsert_us(cur, by_date: dict[str, dict[str, float]], tips: dict[str, float], now: datetime) -> int:
    dates = sorted(set(by_date) | set(tips))
    cols = ["trade_date", *US_COLS, "us_tips_10y", "collected_at", "source"]
    col_sql = ", ".join(f"`{c}`" for c in cols)
    placeholders = ", ".join(["%s"] * len(cols))
    update_sql = ", ".join(
        f"`{c}` = COALESCE(VALUES(`{c}`), `{c}`)" for c in [*US_COLS, "us_tips_10y"]
    )
    sql = (
        f"INSERT INTO bond_curve_daily ({col_sql}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {update_sql}, `collected_at` = VALUES(`collected_at`)"
    )
    n = 0
    for iso in dates:
        us = by_date.get(iso) or {}
        row = {c: us.get(c) for c in US_COLS}
        row["us_tips_10y"] = tips.get(iso)
        if all(v is None for v in row.values()):
            continue
        params = [iso, *[row[c] for c in US_COLS], row["us_tips_10y"], now, SOURCE_US]
        if iso in tips and iso not in by_date:
            params[-1] = SOURCE_TIPS
        cur.execute(sql, params)
        n += 1
    return n


def _copy_cn_from_snapshot(cur, now: datetime) -> int:
    cur.execute(
        "SELECT trade_date, cn_1y, cn_2y, cn_5y, cn_10y, cn_30y "
        "FROM bond_daily_snapshot WHERE "
        "cn_1y IS NOT NULL OR cn_2y IS NOT NULL OR cn_5y IS NOT NULL "
        "OR cn_10y IS NOT NULL OR cn_30y IS NOT NULL"
    )
    rows = cur.fetchall() or []
    cols = ["trade_date", *CN_COLS, "collected_at", "source"]
    col_sql = ", ".join(f"`{c}`" for c in cols)
    placeholders = ", ".join(["%s"] * len(cols))
    update_sql = ", ".join(f"`{c}` = COALESCE(VALUES(`{c}`), `{c}`)" for c in CN_COLS)
    sql = (
        f"INSERT INTO bond_curve_daily ({col_sql}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {update_sql}"
    )
    n = 0
    for raw in rows:
        data = dict(raw)
        iso = _iso_date(data.get("trade_date"))
        if not iso:
            continue
        vals = [_num(data.get(c)) for c in CN_COLS]
        if all(v is None for v in vals):
            continue
        cur.execute(sql, [iso, *vals, now, SOURCE_CN])
        n += 1
    return n


def _upsert_etf(cur, rows: list[dict[str, Any]]) -> int:
    sql = (
        "INSERT INTO bond_etf_daily (`trade_date`, `symbol`, `close`, `change_pct`) "
        "VALUES (%s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE "
        "`close` = COALESCE(VALUES(`close`), `close`), "
        "`change_pct` = COALESCE(VALUES(`change_pct`), `change_pct`)"
    )
    n = 0
    for row in rows:
        cur.execute(
            sql,
            (row["trade_date"], row["symbol"], row["close"], row["change_pct"]),
        )
        n += 1
    return n


def main() -> int:
    if not is_mysql():
        print(f"DB_TYPE is not mysql, abort. host={DB_HOST} db={DB_NAME}")
        return 1
    import pymysql
    import pymysql.cursors
    from core.db_config import DB_PASSWORD
    from core.db_connection import get_connection

    now = datetime.now(BJ_TZ).replace(tzinfo=None)
    errors: list[str] = []
    print(f"backfill via {INTERNAL_BASE} start={US_START} end={_today()}")

    with httpx.Client(base_url=INTERNAL_BASE, timeout=90.0) as client:
        us_by_date, us_err = _fetch_us_tycr(client)
        errors.extend(us_err)
        tips, tips_err = _fetch_us_tips(client)
        errors.extend(tips_err)
        etf_by_symbol: dict[str, list[dict[str, Any]]] = {}
        for symbol in ETF_SYMBOLS:
            rows, err = _fetch_etf(client, symbol)
            if err:
                errors.append(err)
                print(f"  etf {symbol}: SKIP {err}")
                continue
            etf_by_symbol[symbol] = rows
            print(f"  etf {symbol}: {len(rows)} bars")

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
        us_n = _upsert_us(cur, us_by_date, tips, now)
        cn_n = _copy_cn_from_snapshot(cur, now)
        etf_n = 0
        etf_counts: dict[str, int] = {}
        for symbol, rows in etf_by_symbol.items():
            wrote = _upsert_etf(cur, rows)
            etf_counts[symbol] = wrote
            etf_n += wrote
        conn.commit()
        cur.execute(
            "SELECT COUNT(*) AS n, "
            "SUM(us_y10 IS NOT NULL) AS us_n, "
            "SUM(cn_10y IS NOT NULL) AS cn_n "
            "FROM bond_curve_daily"
        )
        curve_stat = cur.fetchone() or {}
        cur.execute(
            "SELECT symbol, COUNT(*) AS n FROM bond_etf_daily GROUP BY symbol ORDER BY symbol"
        )
        etf_stat = {r["symbol"]: int(r["n"]) for r in (cur.fetchall() or [])}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    summary = {
        "ok": True,
        "us_upsert_dates": us_n,
        "cn_copied": cn_n,
        "etf_upsert_rows": etf_n,
        "etf_by_symbol": etf_counts,
        "curve_rows": int(curve_stat.get("n") or 0),
        "curve_us_y10": int(curve_stat.get("us_n") or 0),
        "curve_cn_10y": int(curve_stat.get("cn_n") or 0),
        "etf_table": etf_stat,
        "errors": errors,
        "note": "中债仅从 snapshot 复制，未假装问财历史回填；ETF days 受 /web/history 上限 365",
    }
    print(json.dumps(summary, ensure_ascii=False, default=str))
    us_ok = int(curve_stat.get("us_n") or 0) >= 700
    return 0 if us_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
