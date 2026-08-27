#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷新 quote_cache.market_cap（腾讯实时价不含市值，需独立拉源）。

A 股：fin-data /api/v1/tushare/stock/daily-basic 的 total_mv（万元）×10000 → 元。
      tushare 限频：每次调用间隔 1.5s，失败跳过留空。
港股 / 美股：/api/v1/web/quote 的 market_cap / marketCap（元）。
基金：跳过，前端显示 —。

独立运行：
  FIN_DATA_BASE_URL=http://127.0.0.1:8000 python3 scripts/refresh_market_cap.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402

BASE = os.getenv("FIN_DATA_BASE_URL", config.FIN_DATA_BASE_URL).rstrip("/")
TIMEOUT = 20.0
TUSHARE_GAP = 1.5


def _num(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _digits(symbol: str) -> str:
    return "".join(ch for ch in (symbol or "") if ch.isdigit())


def infer_type(symbol: str, type_: str | None, market: str | None, exchange: str | None) -> str:
    s = (symbol or "").strip()
    low = s.lower()
    mkt = (market or "").upper()
    ex = (exchange or "").upper()
    if type_ == "fund" or low.endswith(".of"):
        return "fund"
    if type_ == "hk" or low.startswith("hk") or mkt == "HK" or ex in {"HK", "HKEX"}:
        return "hk"
    if type_ == "us" or low.startswith("us") or mkt == "US":
        return "us"
    return type_ or "stock"


def suffixes_for(symbol: str, exchange: str | None) -> list[str]:
    ex = (exchange or "").upper()
    digits = _digits(symbol)
    if ex in {"XSHG", "SH", "SSE"} or (len(digits) == 6 and digits[0] in "569"):
        return ["SH", "SZ", "BJ"]
    if ex in {"XSHE", "SZ", "SZSE"}:
        return ["SZ", "SH", "BJ"]
    if ex in {"BJ", "BSE"} or (len(digits) == 6 and digits[0] in "48"):
        return ["BJ", "SH", "SZ"]
    return ["SH", "SZ", "BJ"]


def _items(payload) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    for key in ("items", "data", "rows"):
        raw = payload.get(key)
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict)]
        if isinstance(raw, dict):
            return [raw]
    return [payload]


def _extract_total_mv(payload) -> float | None:
    for row in _items(payload):
        n = _num(row.get("total_mv") if "total_mv" in row else row.get("totalMv"))
        if n is not None:
            return n
    return _num(payload.get("total_mv") if isinstance(payload, dict) else None)


def _extract_market_cap(payload) -> float | None:
    if not isinstance(payload, dict):
        return None
    for row in [payload, *_items(payload)]:
        n = _num(row.get("market_cap") if row.get("market_cap") is not None else row.get("marketCap"))
        if n is not None:
            return n
    return None


def _fetch(client: httpx.Client, path: str, params: dict) -> dict | None:
    url = f"{BASE}{path}"
    try:
        resp = client.get(url, params=params, timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        print(f"SKIP {path} {params}: network {exc}", file=sys.stderr)
        return None
    if resp.status_code >= 400:
        print(f"SKIP {path} {params}: HTTP {resp.status_code}", file=sys.stderr)
        return None
    try:
        data = resp.json()
    except ValueError:
        print(f"SKIP {path} {params}: non-json", file=sys.stderr)
        return None
    return data if isinstance(data, dict) else None


def fetch_cn_mv(client: httpx.Client, symbol: str, exchange: str | None) -> float | None:
    code = _digits(symbol)
    if len(code) < 6:
        body = re.sub(r"^(sh|sz|bj)", "", (symbol or ""), flags=re.I).split(".")[0]
        code = _digits(body) or body
    if not code:
        return None
    last_call = 0.0
    for suf in suffixes_for(symbol, exchange):
        wait = TUSHARE_GAP - (time.monotonic() - last_call)
        if last_call and wait > 0:
            time.sleep(wait)
        last_call = time.monotonic()
        payload = _fetch(
            client,
            "/api/v1/tushare/stock/daily-basic",
            {"ts_code": f"{code}.{suf}"},
        )
        total_mv = _extract_total_mv(payload or {})
        if total_mv is not None:
            return total_mv * 10000.0
    return None


def fetch_web_mv(client: httpx.Client, symbol: str, market: str) -> float | None:
    code = (symbol or "").strip()
    low = code.lower()
    if market == "HK":
        digits = _digits(code)
        code = digits.zfill(5) if digits else re.sub(r"^hk", "", low, flags=re.I)
    elif market == "US":
        code = re.sub(r"^us", "", code, flags=re.I)
    payload = _fetch(client, "/api/v1/web/quote", {"symbol": code, "market": market})
    return _extract_market_cap(payload or {})


def load_targets() -> list[dict]:
    """quote_cache JOIN watchlist_item 取 type；无缓存行的自选也纳入。"""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT qc.symbol AS symbol,
                   MAX(wi.type) AS type,
                   MAX(wi.exchange) AS exchange,
                   MAX(wi.market) AS market
            FROM quote_cache qc
            LEFT JOIN watchlist_item wi ON wi.symbol = qc.symbol
            GROUP BY qc.symbol
            UNION
            SELECT wi.symbol, wi.type, wi.exchange, wi.market
            FROM watchlist_item wi
            WHERE NOT EXISTS (
                SELECT 1 FROM quote_cache qc WHERE qc.symbol = wi.symbol
            )
            """
        ).fetchall()
    seen: dict[str, dict] = {}
    for r in rows:
        item = dict(r)
        seen[item["symbol"]] = item
    return list(seen.values())


def write_market_cap(symbol: str, market_cap: float) -> None:
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE quote_cache SET market_cap = ? WHERE symbol = ?",
            (market_cap, symbol),
        )
        if cur.rowcount == 0:
            conn.execute(
                "INSERT INTO quote_cache (symbol, market_cap, updated_at) VALUES (?, ?, ?)",
                (symbol, market_cap, now),
            )


def main() -> int:
    init_db()
    targets = load_targets()
    stats = {"ok": 0, "skip": 0, "fail": 0, "items": len(targets)}
    details: list[dict] = []
    with httpx.Client() as client:
        for item in targets:
            symbol = item["symbol"]
            kind = infer_type(symbol, item.get("type"), item.get("market"), item.get("exchange"))
            if kind == "fund":
                stats["skip"] += 1
                details.append({"symbol": symbol, "type": kind, "status": "skip"})
                continue
            try:
                if kind == "hk":
                    cap = fetch_web_mv(client, symbol, "HK")
                elif kind == "us":
                    cap = fetch_web_mv(client, symbol, "US")
                else:
                    cap = fetch_cn_mv(client, symbol, item.get("exchange"))
            except Exception as exc:  # noqa: BLE001
                print(f"FAIL {symbol}: {exc}", file=sys.stderr)
                stats["fail"] += 1
                details.append({"symbol": symbol, "type": kind, "status": "fail"})
                continue
            if cap is None:
                stats["fail"] += 1
                details.append({"symbol": symbol, "type": kind, "status": "fail"})
                continue
            write_market_cap(symbol, cap)
            stats["ok"] += 1
            details.append({"symbol": symbol, "type": kind, "status": "ok", "market_cap": cap})
    out = {**stats, "details": details}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
