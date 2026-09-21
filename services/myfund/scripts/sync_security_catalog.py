#!/usr/bin/env python3
"""全量同步 security_catalog：A 股 / 港股 / 美股 / 场内 ETF + LOF。

独立运行：
  FIN_DATA_BASE_URL=http://127.0.0.1:8000 python3 scripts/sync_security_catalog.py

基金使用 fund/basic 的 Tushare 场内 E 数据，排除摘牌基金。
股票上游 404 / 无权限：该市场跳过；基金源失败则保留目录并报错。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config
from app.db import get_conn, init_db, table_columns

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


def metal_rows():
    from app.security_master import METALS

    return [
        {
            "code": code,
            "name": names[0],
            "name_en": names[1],
            "type": "metal",
            "market": "GLOBAL",
            "exchange": "",
            "kw": f"{code}{names[0]}{names[1]}".lower(),
        }
        for code, names in METALS.items()
    ]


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
        print(
            f"SKIP {path}: HTTP {resp.status_code} {(resp.text or '')[:200]}",
            file=sys.stderr,
        )
        return None
    try:
        data = resp.json()
    except ValueError:
        print(f"SKIP {path}: non-json", file=sys.stderr)
        return None
    if (
        path == "/api/v1/tushare/fund/basic"
        and data.get("meta", {}).get("source") != "tushare"
    ):
        raise RuntimeError("fund/basic did not select Tushare; catalog left unchanged")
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
    exchange = US_EXCHANGE.get(
        raw_ex, "NASDAQ" if raw_ex.startswith("NAS") else (raw_ex or "OTC")
    )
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


def map_fund(row: dict) -> dict | None:
    if str(row.get("status") or "").upper() == "D":
        return None
    ts_code = str(row.get("ts_code") or "").strip().upper()
    code, _, exchange = ts_code.partition(".")
    if not code or exchange not in {"SH", "SZ", "BJ"}:
        return None
    name = str(row.get("name") or "")
    return {
        "code": code,
        "name": name,
        "type": "fund",
        "market": "CN",
        "exchange": exchange,
        "kw": _kw(code, name),
    }


def _fetch_listed_funds(client: httpx.Client) -> list[dict]:
    """Fetch every exchange-listed fund, continuing when a page hits the cap."""
    rows: list[dict] = []
    seen: set[str] = set()
    offset = 0
    while True:
        params = {"source": "tushare", "market": "E", "limit": 15000}
        if offset:
            params["offset"] = offset
        page = _fetch(client, "/api/v1/tushare/fund/basic", params)
        if page is None:
            raise RuntimeError("fund/basic unavailable; catalog left unchanged")
        keys = {str(row.get("ts_code") or "") for row in page}
        if offset and page and not keys.difference(seen):
            raise RuntimeError("fund/basic ignored pagination offset")
        for row in page:
            key = str(row.get("ts_code") or "")
            if key and key not in seen:
                seen.add(key)
                rows.append(row)
        if len(page) < 15000:
            return rows
        offset += len(page)


def _upsert_many(rows: list[dict], *, delisted_funds=()) -> None:
    with get_conn() as conn:
        has_name_en = "name_en" in table_columns(conn, "security_catalog")
        conn.executemany(
            "DELETE FROM security_catalog WHERE code=? AND type='fund'",
            [(code,) for code in delisted_funds],
        )
        # Keep non-fund rows (including IDs) intact during the full sync.
        existing = {
            (r["code"], r["type"])
            for r in conn.execute("SELECT code, type FROM security_catalog").fetchall()
        }
        for row in rows:
            code = row["code"]
            if has_name_en and row.get("name_en"):
                conn.execute(
                    "UPDATE security_catalog SET name_en=? WHERE code=? AND type=?",
                    (row["name_en"], code, row["type"]),
                )
            key = (code, row["type"])
            if key in existing:
                if row["type"] in {"fund", "metal"}:
                    conn.execute(
                        "UPDATE security_catalog SET name=?, market=?, exchange=?, kw=? "
                        "WHERE code=? AND type=?",
                        (
                            row["name"],
                            row["market"],
                            row["exchange"],
                            row["kw"],
                            code,
                            row["type"],
                        ),
                    )
                continue
            conn.execute(
                "INSERT INTO security_catalog "
                "(code, name, type, market, exchange, kw) VALUES (?, ?, ?, ?, ?, ?)",
                tuple(
                    row[k] for k in ("code", "name", "type", "market", "exchange", "kw")
                ),
            )
            existing.add(key)
            if has_name_en and row.get("name_en"):
                conn.execute(
                    "UPDATE security_catalog SET name_en=? WHERE code=? AND type=?",
                    (row["name_en"], code, row["type"]),
                )


def main() -> int:
    init_db()
    mapped: list[dict] = []
    stats = {"stocks": 0, "hk": 0, "us": 0, "funds": 0, "metals": 0}
    with httpx.Client() as client:
        cn = _fetch(
            client, "/api/v1/tushare/stock/basic", {"limit": 6000, "list_status": "L"}
        )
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

        funds = _fetch_listed_funds(client)
        if funds:
            seen_fund = set()
            for row in funds:
                item = map_fund(row)
                if item and item["code"] not in seen_fund:
                    seen_fund.add(item["code"])
                    mapped.append(item)
                    stats["funds"] += 1

    _upsert_many(
        mapped,
        delisted_funds=[
            str(row.get("ts_code") or "").split(".")[0]
            for row in funds
            if str(row.get("status") or "").upper() == "D"
        ],
    )
    # Older installations reject metal/GLOBAL via CHECK constraints. Preserve
    # the existing four-family sync even until their schema migration is applied.
    failed = False
    try:
        _upsert_many(metal_rows())
        stats["metals"] = 2
    except Exception as exc:  # noqa: BLE001 - isolate the new catalog family
        failed = True
        stats["metal_error"] = type(exc).__name__
        print(
            "metal catalog sync failed; check metal/GLOBAL schema migration",
            file=sys.stderr,
        )
    stats["total"] = len(mapped) + stats["metals"]
    print(json.dumps(stats, ensure_ascii=False))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
