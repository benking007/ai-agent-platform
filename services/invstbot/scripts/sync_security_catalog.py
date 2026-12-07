#!/usr/bin/env python3
"""全量同步 security_catalog：A 股 / 港股 / 美股 / 主表里的 ETF。

独立运行：
  FIN_DATA_BASE_URL=http://127.0.0.1:8000 python3 scripts/sync_security_catalog.py

主路径请求 ``GET /api/v1/instruments``，按 offset 翻页直到短页（美股单页 8000
不够）。请求带 ``FIN_DATA_TOKEN`` 或 ``~/.fin-data/token``，避免关掉本机鉴权旁路后 401。

名称以主表为准，已有行也会覆盖 name / kw / exchange。粗类写在可空列
``instrument_type`` / ``governance_flag``。``type`` 仍是 stock|hk|us|fund：
港股 ETF/指数保持 type=hk，但 ``instrument_type`` 会记下 etf/index。
沪深京 etf 映射为 type=fund。不用名称猜类型。

降级：只有主表 API 第一页就失败（网络，或 HTTP 401/403/404/408/429/5xx）才整段
改走基础列表。A 股 ``stock_basic`` 和基金 ``fund_basic`` 走开放库游标，
不在 1000 行处截断。港股、美股仍走 fin-data。主表 200 且 items 为空视为空宇宙。
场内基金在全量结果里本地保留 market=E，并排除摘牌。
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
from app.fin_data_token import fin_data_headers
from app.instrument_sync import INSTRUMENTS_PATH, PAGE_LIMIT, catalog_row
from app.open_financedb import OpenFinanceDbError
from app.open_masterdata import fetch_all_rows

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
        resp = client.get(
            url,
            params=params,
            timeout=TIMEOUT,
            headers=fin_data_headers() or None,
        )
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
        path == "/api/v1/findata/fund/basic"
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


def _fetch_listed_funds(client: httpx.Client | None = None) -> list[dict]:
    """场内基金。开放库没有 market 查询参数，拉全表后保留 market=E。"""
    _ = client
    try:
        rows = fetch_all_rows("fund_basic")
    except OpenFinanceDbError as exc:
        raise RuntimeError("fund_basic unavailable; catalog left unchanged") from exc
    listed: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if str(row.get("market") or "") != "E":
            continue
        if str(row.get("status") or "").upper() == "D":
            continue
        key = str(row.get("ts_code") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        listed.append(row)
    return listed


def _upsert_many(rows: list[dict], *, delisted_funds=()) -> None:
    with get_conn() as conn:
        columns = table_columns(conn, "security_catalog")
        has_name_en = "name_en" in columns
        has_instrument_type = "instrument_type" in columns
        has_governance_flag = "governance_flag" in columns
        conn.executemany(
            "DELETE FROM security_catalog WHERE code=? AND type='fund'",
            [(code,) for code in delisted_funds],
        )
        # 保留已有行的 id。名称与主表对齐，已有行也覆盖 name。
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
                sets = ["name=?", "market=?", "exchange=?", "kw=?"]
                params: list = [row["name"], row["market"], row["exchange"], row["kw"]]
                if has_instrument_type and "instrument_type" in row:
                    sets.append("instrument_type=?")
                    params.append(row.get("instrument_type"))
                if has_governance_flag and "governance_flag" in row:
                    sets.append("governance_flag=?")
                    params.append(row.get("governance_flag"))
                params.extend([code, row["type"]])
                conn.execute(
                    f"UPDATE security_catalog SET {', '.join(sets)} "
                    "WHERE code=? AND type=?",
                    params,
                )
                continue
            insert_cols = ["code", "name", "type", "market", "exchange", "kw"]
            insert_vals = [row[col] for col in insert_cols]
            if has_instrument_type and "instrument_type" in row:
                insert_cols.append("instrument_type")
                insert_vals.append(row.get("instrument_type"))
            if has_governance_flag and "governance_flag" in row:
                insert_cols.append("governance_flag")
                insert_vals.append(row.get("governance_flag"))
            marks = ", ".join("?" for _ in insert_cols)
            conn.execute(
                f"INSERT INTO security_catalog ({', '.join(insert_cols)}) "
                f"VALUES ({marks})",
                insert_vals,
            )
            existing.add(key)
            if has_name_en and row.get("name_en"):
                conn.execute(
                    "UPDATE security_catalog SET name_en=? WHERE code=? AND type=?",
                    (row["name_en"], code, row["type"]),
                )


def map_instrument(row: dict) -> dict | None:
    """主表行 → catalog。type 仍受 CHECK 约束，粗类在 instrument_type。"""
    return catalog_row(row)


def _load_master_rows(client: httpx.Client) -> list[dict] | None:
    """None 表示主表 API 第一页就不可用。空列表是成功的空宇宙。"""
    rows: list[dict] = []
    offset = 0
    previous = None
    while True:
        page = _fetch(
            client,
            INSTRUMENTS_PATH,
            {"limit": PAGE_LIMIT, "offset": offset},
        )
        if page is None:
            if offset == 0:
                return None
            raise RuntimeError(
                "instruments API failed after the first page; "
                "catalog was not mixed with tushare basic"
            )
        if page:
            key = (page[0].get("market"), page[0].get("code"))
            if offset and key == previous:
                raise RuntimeError("instruments API ignored pagination offset")
            previous = key
        rows.extend(page)
        if len(page) < PAGE_LIMIT:
            return rows
        offset += len(page)
        if offset > 200000:
            raise RuntimeError("instruments pagination exceeded 200000 rows")


def _load_tushare_basic(client: httpx.Client) -> tuple[list[dict], list[dict]]:
    """整段降级。返回 (mapped, raw fund rows)。"""
    mapped: list[dict] = []
    try:
        cn = [
            row
            for row in fetch_all_rows("stock_basic")
            if str(row.get("list_status") or "").upper() not in {"D", "P"}
        ]
    except OpenFinanceDbError as exc:
        raise RuntimeError("stock_basic unavailable; catalog left unchanged") from exc
    if cn:
        for row in cn:
            item = map_cn(row)
            if item:
                mapped.append(item)
    hk = _fetch(client, "/api/v1/findata/hk/basic", {"limit": 3000})
    if hk:
        for row in hk:
            item = map_hk(row)
            if item:
                mapped.append(item)
    us = _fetch(client, "/api/v1/findata/us/basic", {"limit": 8000})
    if us:
        for row in us:
            item = map_us(row)
            if item:
                mapped.append(item)
    funds = _fetch_listed_funds(client)
    seen_fund: set[str] = set()
    if funds:
        for row in funds:
            item = map_fund(row)
            if item and item["code"] not in seen_fund:
                seen_fund.add(item["code"])
                mapped.append(item)
    return mapped, funds or []


def main() -> int:
    init_db()
    mapped: list[dict] = []
    funds: list[dict] = []
    stats = {"stocks": 0, "hk": 0, "us": 0, "funds": 0, "metals": 0}
    with httpx.Client(headers=fin_data_headers() or None) as client:
        master = _load_master_rows(client)
        if master is None:
            print(
                "FALLBACK tushare */basic: instruments API unavailable "
                "(network or HTTP 401/403/404/408/429/5xx on the first page). "
                "An empty 200 does not fall back.",
                file=sys.stderr,
            )
            stats["source"] = "tushare_basic"
            mapped, funds = _load_tushare_basic(client)
            for item in mapped:
                bucket = {"stock": "stocks", "hk": "hk", "us": "us", "fund": "funds"}[
                    item["type"]
                ]
                stats[bucket] += 1
        else:
            stats["source"] = "core_instruments"
            seen: set[tuple[str, str]] = set()
            for row in master:
                item = map_instrument(row)
                if item is None:
                    continue
                key = (item["code"], item["type"])
                if key in seen:
                    continue
                seen.add(key)
                mapped.append(item)
                bucket = {"stock": "stocks", "hk": "hk", "us": "us", "fund": "funds"}[
                    item["type"]
                ]
                stats[bucket] += 1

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
