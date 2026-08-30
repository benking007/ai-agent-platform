#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全量同步 security_catalog：A 股 / 港股 / 美股 / 场内 ETF。

独立运行：
  FIN_DATA_BASE_URL=http://127.0.0.1:8000 python3 scripts/sync_security_catalog.py

基金只入库场内 ETF（etf/basic，exchange=SH/SZ），场外基金不入库。
上游 404 / 无权限：该市场跳过，不中断。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.db import get_conn, init_db  # noqa: E402
from app import config  # noqa: E402

BASE = os.getenv("FIN_DATA_BASE_URL", config.FIN_DATA_BASE_URL).rstrip("/")
TIMEOUT = 60.0

CN_EXCHANGE = {
    "SH": "XSHG",
    "SSE": "XSHG",
    "SZ": "XSHE",
    "SZSE": "XSHE",
    "BJ": "BJ",
    "BSE": "BJ",
}
US_EXCHANGE = {
    "NAS": "NASDAQ",
    "NASDAQ": "NASDAQ",
    "NYS": "NYSE",
    "NYSE": "NYSE",
    "ASE": "AMEX",
    "AMEX": "AMEX",
    "ARK": "ARK",
    "OTC": "OTC",
}


def _kw(code: str, name: str) -> str:
    return f"{(code or '').lower()}{(name or '').lower()}"


def _items(payload) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    raw = payload.get("items")
    return [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []


def _fetch(client: httpx.Client, path: str, params: dict) -> list[dict] | None:
    url = f"{BASE}{path}"
    try:
        resp = client.get(url, params=params, timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        print(f"SKIP {path}: network {exc}", file=sys.stderr)
        return None
    if resp.status_code in (404, 401, 403):
        print(f"SKIP {path}: HTTP {resp.status_code}", file=sys.stderr)
        return None
    if resp.status_code >= 400:
        print(f"SKIP {path}: HTTP {resp.status_code} {(resp.text or '')[:200]}", file=sys.stderr)
        return None
    try:
        data = resp.json()
    except ValueError:
        print(f"SKIP {path}: non-json", file=sys.stderr)
        return None
    return _items(data)


def _code_from_ts(ts_code: str, symbol: str) -> str:
    if symbol:
        return str(symbol).strip()
    ts = (ts_code or "").strip()
    return ts.split(".")[0] if ts else ""


def map_cn(row: dict) -> dict | None:
    ts_code = str(row.get("ts_code") or "")
    code = _code_from_ts(ts_code, str(row.get("symbol") or ""))
    if not code:
        return None
    suffix = ts_code.split(".")[-1].upper() if "." in ts_code else ""
    raw_ex = str(row.get("exchange") or suffix or "").upper()
    exchange = CN_EXCHANGE.get(raw_ex, CN_EXCHANGE.get(suffix, "XSHE"))
    name = str(row.get("name") or "")
    return {
        "code": code,
        "name": name,
        "type": "stock",
        "market": "CN",
        "exchange": exchange,
        "kw": _kw(code, name),
    }


def map_hk(row: dict) -> dict | None:
    ts_code = str(row.get("ts_code") or "")
    code = _code_from_ts(ts_code, str(row.get("symbol") or ""))
    if not code:
        return None
    if code.isdigit():
        code = code.zfill(5)
    name = str(row.get("name") or row.get("fullname") or "")
    return {
        "code": code,
        "name": name,
        "type": "hk",
        "market": "HK",
        "exchange": "HKEX",
        "kw": _kw(code, name),
    }


def map_us(row: dict) -> dict | None:
    ts_code = str(row.get("ts_code") or row.get("symbol") or "")
    code = ts_code.split(".")[0].strip() if ts_code else ""
    if not code:
        return None
    raw_ex = str(row.get("exchange") or "").upper()
    exchange = US_EXCHANGE.get(raw_ex, "NASDAQ" if raw_ex.startswith("NAS") else (raw_ex or "OTC"))
    if exchange not in {"NASDAQ", "NYSE", "ARK", "AMEX", "OTC"}:
        exchange = "OTC"
    name = str(row.get("name") or code)
    return {
        "code": code,
        "name": name,
        "type": "us",
        "market": "US",
        "exchange": exchange,
        "kw": _kw(code, name),
    }


def map_etf(row: dict) -> dict | None:
    ts_code = str(row.get("ts_code") or "")
    code = _code_from_ts(ts_code, str(row.get("symbol") or ""))
    if not code:
        return None
    suffix = ts_code.split(".")[-1].upper() if "." in ts_code else ""
    raw_ex = str(row.get("exchange") or suffix or "").upper()
    if raw_ex in {"SSE", "XSHG"}:
        raw_ex = "SH"
    elif raw_ex in {"SZSE", "XSHE"}:
        raw_ex = "SZ"
    if raw_ex not in {"SH", "SZ"}:
        raw_ex = suffix if suffix in {"SH", "SZ"} else "SH"
    name = str(row.get("csname") or row.get("extname") or row.get("name") or "")
    return {
        "code": code,
        "name": name,
        "type": "fund",
        "market": "CN",
        "exchange": raw_ex,
        "kw": _kw(code, name),
    }


def _fetch_listed_etfs(client: httpx.Client) -> list[dict]:
    """SH / SZ 各拉一页 list_status=L；单页触顶 5000 时按 ts_code 前缀补拉。"""
    rows: list[dict] = []
    prefixes = {
        "SH": ("50", "51", "52", "56", "58"),
        "SZ": ("15", "16"),
    }
    for exchange in ("SH", "SZ"):
        page = _fetch(
            client,
            "/api/v1/tushare/etf/basic",
            {"exchange": exchange, "list_status": "L", "limit": 5000},
        )
        if not page:
            continue
        if len(page) < 5000:
            rows.extend(page)
            continue
        print(
            f"WARN etf/basic exchange={exchange}: hit limit 5000, retry by ts_code prefix",
            file=sys.stderr,
        )
        seen = {str(r.get("ts_code") or "") for r in page}
        rows.extend(page)
        for prefix in prefixes[exchange]:
            extra = _fetch(
                client,
                "/api/v1/tushare/etf/basic",
                {
                    "exchange": exchange,
                    "list_status": "L",
                    "limit": 5000,
                    "ts_code": prefix,
                },
            )
            if not extra:
                continue
            for row in extra:
                key = str(row.get("ts_code") or "")
                if key and key not in seen:
                    seen.add(key)
                    rows.append(row)
    return rows


def _upsert_many(rows: list[dict]) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM security_catalog")
        conn.executemany(
            "INSERT OR REPLACE INTO security_catalog "
            "(code, name, type, market, exchange, kw) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (r["code"], r["name"], r["type"], r["market"], r["exchange"], r["kw"])
                for r in rows
            ],
        )


def main() -> int:
    init_db()
    mapped: list[dict] = []
    stats = {"stocks": 0, "hk": 0, "us": 0, "funds": 0}
    with httpx.Client() as client:
        cn = _fetch(client, "/api/v1/tushare/stock/basic", {"limit": 6000, "list_status": "L"})
        if cn:
            for row in cn:
                item = map_cn(row)
                if item:
                    mapped.append(item)
                    stats["stocks"] += 1

        hk = _fetch(client, "/api/v1/tushare/hk/basic", {"limit": 3000})
        if hk:
            for row in hk:
                item = map_hk(row)
                if item:
                    mapped.append(item)
                    stats["hk"] += 1

        us = _fetch(client, "/api/v1/tushare/us/basic", {"limit": 8000})
        if us:
            for row in us:
                item = map_us(row)
                if item:
                    mapped.append(item)
                    stats["us"] += 1

        funds = _fetch_listed_etfs(client)
        if funds:
            seen_fund = set()
            for row in funds:
                item = map_etf(row)
                if item and item["code"] not in seen_fund:
                    seen_fund.add(item["code"])
                    mapped.append(item)
                    stats["funds"] += 1

    _upsert_many(mapped)
    stats["total"] = len(mapped)
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
