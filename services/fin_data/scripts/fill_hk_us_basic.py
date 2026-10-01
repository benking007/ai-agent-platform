#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 Tushare hk_basic / us_basic 补全 core.instruments 港美字典。

优先 clients.tushare_client_pool；失败则回退本机 fin-data HTTP
（FIN_DATA_BASE_URL，默认 http://127.0.0.1:8000）。

港股回写走 ``core.hk_product_master``。本脚本可能超时只拿到一部分，
所以只插入/更新拉到的行，不把缺席行降为 unclassified。权威路径是
``crawl/crawl_hk_basic.py``。

美股的持久镜像和过期对账在 ``crawl/crawl_us_basic.py``。本脚本只补本轮
拉到的美股，不把中途超时当成全量，因此不会把没拉到的标的打成过期。

用法（在 services/fin_data 下）：
  python3 scripts/fill_hk_us_basic.py
  python3 scripts/fill_hk_us_basic.py --timeout 480 --dry-run

约束：只 UPDATE/INSERT core.instruments；无数据则跳过，不硬造。
限频：hk_basic 可能 1 次/分钟；超时则拉多少算多少。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

# 独立脚本常继承 agent/shell 里另一枚 TUSHARE_TOKEN，覆盖项目 .env。
# 以 services/fin_data/.env 为准（用户确认该 key 正确），再交给 pool。
from clients.tushare_client_pool import _read_env_token  # noqa: E402

_project_token = _read_env_token()
if _project_token:
    os.environ["TUSHARE_TOKEN"] = _project_token

from core.symbol_utils import (  # noqa: E402
    SymbolError,
    classify_instrument,
    currency_for_market,
    exchange_for_market,
    normalize_exchange,
    normalize_symbol,
    parse_ts_code,
)

DEFAULT_BASE = os.environ.get("FIN_DATA_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
HK_SLEEP_S = 61
US_PAGE = 5000


def log(msg: str) -> None:
    print(msg, flush=True)


def _norm_date(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in ("none", "nat", "nan"):
        return None
    compact = s.replace("-", "").replace("/", "")[:8]
    if len(compact) == 8 and compact.isdigit():
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return s[:10] if len(s) >= 10 else None


def _pick(row: dict, *names: str):
    lower = {str(k).lower(): k for k in row.keys()}
    for n in names:
        k = lower.get(n.lower())
        if k is not None:
            v = row.get(k)
            if v is None:
                continue
            if isinstance(v, float) and v != v:  # NaN
                continue
            s = str(v).strip()
            if s and s.lower() not in ("none", "nat", "nan"):
                return s if not hasattr(v, "item") else v
            if v not in ("", None):
                return v
    return None


def connect():
    import pymysql
    import pymysql.cursors
    from core.db_config import (
        DB_CHARSET,
        DB_HOST,
        DB_NAME,
        DB_PASSWORD,
        DB_PORT,
        DB_USER,
    )
    from core.db_connection import get_connection

    return get_connection(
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


def fetch_via_pool(api: str, **kwargs) -> list[dict]:
    from clients.tushare_client_pool import call

    kw = {k: v for k, v in kwargs.items() if v is not None}
    df = call(api, ttl=0, **kw)
    if df is None:
        return []
    if hasattr(df, "to_dict"):
        return df.to_dict("records")
    return list(df)


def fetch_via_http(path: str, params: dict) -> list[dict]:
    q = {k: v for k, v in params.items() if v is not None and v != ""}
    url = f"{DEFAULT_BASE}{path}?{urllib.parse.urlencode(q)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if isinstance(body, dict) and body.get("error"):
        raise RuntimeError(str(body.get("error") or body))
    items = body.get("items") if isinstance(body, dict) else None
    if items is None:
        raise RuntimeError(f"unexpected HTTP body keys={list(body)[:8] if isinstance(body, dict) else type(body)}")
    return items


def fetch_hk(deadline: float) -> tuple[str, list[dict], str]:
    """返回 (source, rows, note)。"""
    errors = []
    # 一次不带 list_status，尽量拿全量（L/D/P）
    try:
        rows = fetch_via_pool(
            "hk_basic",
            fields="ts_code,name,fullname,enname,list_status,list_date,delist_date,curr_type",
        )
        if rows:
            return "tushare_pool:hk_basic", rows, ""
        errors.append("pool empty")
    except Exception as ex:
        errors.append(f"pool: {ex}")

    if time.time() >= deadline:
        return "", [], "timeout before http fallback: " + "; ".join(errors)

    try:
        rows = fetch_via_http(
            "/api/v1/tushare/hk/basic",
            {"limit": 15000, "fields": "ts_code,name,fullname,enname,list_status,list_date,delist_date,curr_type"},
        )
        if rows:
            return "http:hk_basic", rows, f"pool_fail={errors[0] if errors else ''}"
        errors.append("http empty")
    except Exception as ex:
        errors.append(f"http: {ex}")

    return "", [], "; ".join(errors)


def fetch_us(deadline: float) -> tuple[str, list[dict], str]:
    errors = []
    collected: list[dict] = []
    source = ""

    # pool 分页
    try:
        offset = 0
        while time.time() < deadline:
            chunk = fetch_via_pool("us_basic", offset=str(offset), limit=str(US_PAGE))
            if not chunk:
                break
            collected.extend(chunk)
            source = "tushare_pool:us_basic"
            if len(chunk) < US_PAGE:
                break
            offset += US_PAGE
        if collected:
            return source, collected, ""
        errors.append("pool empty")
    except Exception as ex:
        errors.append(f"pool: {ex}")
        collected = []

    if time.time() >= deadline:
        return source, collected, "timeout: " + "; ".join(errors)

    # HTTP 分页
    try:
        offset = 0
        http_rows: list[dict] = []
        while time.time() < deadline:
            chunk = fetch_via_http(
                "/api/v1/tushare/us/basic",
                {"offset": offset, "page_limit": US_PAGE, "limit": 15000},
            )
            if not chunk:
                break
            http_rows.extend(chunk)
            source = "http:us_basic"
            if len(chunk) < US_PAGE:
                break
            offset += len(chunk)
        if http_rows:
            return source, http_rows, f"pool_fail={errors[0] if errors else ''}"
        errors.append("http empty")
    except Exception as ex:
        errors.append(f"http: {ex}")

    return source, collected, "; ".join(errors)


def row_to_payload(ts_code: str, row: dict, default_market: str) -> Optional[tuple]:
    try:
        p = parse_ts_code(ts_code, default_market)
        symbol = normalize_symbol(ts_code, default_market)
    except SymbolError:
        return None
    name = _pick(row, "name", "name_cn", "stock_name")
    name_en = _pick(row, "name_en", "enname", "fullname")
    industry = _pick(row, "industry", "industry_l1", "classify")
    list_status = _pick(row, "list_status", "liststatus")
    currency = _pick(row, "curr_type", "curr_iso", "currency") or currency_for_market(p["market"])
    classified = classify_instrument(
        market=p["market"],
        symbol=symbol,
        code=p["code"],
        is_index=0,
    )
    # 美股没有上游 venue 时留空。NASDAQ 只是 exchange_for_market 的旧默认，不能再写进去。
    if p["market"] == "US":
        from core.us_product_master import normalize_us_basic_row

        payload_row = dict(row)
        if _pick(payload_row, "ts_code", "symbol", "code") is None:
            payload_row["ts_code"] = ts_code
        us_row = normalize_us_basic_row(payload_row)
        if us_row is None or not us_row["accepted"]:
            return None
        exchange = us_row["exchange"]
        return (
            us_row["symbol"],
            us_row["code"],
            "US",
            exchange,
            us_row["name_core"],
            us_row["enname_core"],
            _pick(row, "industry", "industry_l1"),
            us_row["list_status"],
            us_row["list_date_iso"],
            us_row["delist_date_iso"],
            currency,
            us_row["is_index"],
            1,
            us_row["instrument_type"],
            us_row["governance_flag"],
            us_row["asset_type"],
            _pick(row, "list_board"),
        )
    exchange = normalize_exchange(_pick(row, "exchange"), p["market"]) or exchange_for_market(p["market"])
    return (
        symbol,
        p["code"],
        p["market"],
        exchange,
        name,
        name_en,
        industry,
        list_status,
        _norm_date(_pick(row, "list_date", "list_dt")),
        _norm_date(_pick(row, "delist_date")),
        currency,
        0,
        1,  # source_priority = tushare
        classified["instrument_type"],
        classified["governance_flag"],
        classified["asset_type"],
        _pick(row, "list_board"),
    )


def upsert(cur, conn, payload: list[tuple], dry_run: bool) -> dict:
    """旧的补空写入。港股和美股主数据不要走这里，已有名称不会被镜像覆盖。"""
    stats = {"seen": len(payload), "updated": 0, "inserted": 0, "skipped": 0, "error": 0}
    if dry_run or not payload:
        return stats
    sql = (
        "INSERT INTO `core_instruments` "
        "(`symbol`,`code`,`market`,`exchange`,`name`,`name_en`,"
        "`industry_l1`,`list_status`,`list_date`,`delist_date`,"
        "`currency`,`is_index`,`source_priority`,"
        "`instrument_type`,`governance_flag`,`asset_type`,`list_board`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON DUPLICATE KEY UPDATE "
        "`name`=COALESCE(VALUES(`name`),`name`),"
        "`name_en`=COALESCE(VALUES(`name_en`),`name_en`),"
        "`industry_l1`=COALESCE(VALUES(`industry_l1`),`industry_l1`),"
        "`list_status`=COALESCE(VALUES(`list_status`),`list_status`),"
        "`list_date`=COALESCE(VALUES(`list_date`),`list_date`),"
        "`delist_date`=COALESCE(VALUES(`delist_date`),`delist_date`),"
        "`currency`=COALESCE(VALUES(`currency`),`currency`),"
        "`source_priority`=LEAST(`source_priority`, VALUES(`source_priority`)),"
        "`governance_flag`=IF(`instrument_type` IS NULL, VALUES(`governance_flag`), `governance_flag`),"
        "`instrument_type`=COALESCE(`instrument_type`, VALUES(`instrument_type`)),"
        "`asset_type`=COALESCE(`asset_type`, VALUES(`asset_type`)),"
        "`list_board`=COALESCE(`list_board`, VALUES(`list_board`)),"
        "`exchange`=COALESCE(`exchange`, VALUES(`exchange`))"
    )
    before = {}
    cur.execute("SELECT COUNT(*) c FROM `core_instruments`")
    before_n = int(cur.fetchone()["c"])
    for i in range(0, len(payload), 500):
        chunk = payload[i:i + 500]
        try:
            cur.executemany(sql, chunk)
            conn.commit()
        except Exception as ex:
            conn.rollback()
            stats["error"] += len(chunk)
            log(f"  upsert chunk fail: {ex}")
        if i == 0 or (i + 500) % 5000 < 500:
            log(f"  upsert progress {min(i + 500, len(payload))}/{len(payload)}")
    cur.execute("SELECT COUNT(*) c FROM `core_instruments`")
    after_n = int(cur.fetchone()["c"])
    stats["inserted"] = max(0, after_n - before_n)
    stats["updated"] = max(0, len(payload) - stats["inserted"] - stats["error"])
    return stats


def named_counts(cur) -> dict:
    cur.execute(
        "SELECT market, COUNT(*) c, "
        "SUM(name IS NOT NULL AND name<>'') named "
        "FROM `core_instruments` WHERE market IN ('HK','US') GROUP BY market"
    )
    out = {r["market"]: {"total": int(r["c"]), "named": int(r["named"] or 0)} for r in cur.fetchall()}
    return out


def spot(cur, symbols: list[str]) -> list[dict]:
    if not symbols:
        return []
    ph = ",".join(["%s"] * len(symbols))
    cur.execute(
        "SELECT symbol, name, name_en, market, list_status, list_date, currency, source_priority "
        f"FROM `core_instruments` WHERE symbol IN ({ph}) ORDER BY symbol",
        symbols,
    )
    return list(cur.fetchall())


def _apply_hk_master(cur, conn, rows: list[dict], dry_run: bool) -> dict:
    """补本轮拉到的港股。缺页不是全量，所以不降级 core-only，也不写行业。"""
    from core.hk_product_master import (
        apply_hk_equity_master_plan,
        load_core_hk_equity_rows,
        plan_hk_equity_master,
    )

    if not rows:
        return {"inserted": 0, "updated": 0, "deleted": 0, "reconcile_applied": False}
    core_rows = load_core_hk_equity_rows(cur)
    plan = plan_hk_equity_master(rows, core_rows, statuses_covered=frozenset({"L"}))
    if dry_run:
        stats = dict(plan["stats"])
        stats["dry_run"] = True
        return stats
    return apply_hk_equity_master_plan(cur, conn, plan)


def _apply_us_master(cur, conn, rows: list[dict], dry_run: bool) -> dict:
    """补本轮拉到的美股。不把缺页当成全量，所以不对账过期标的。"""
    from core.us_product_master import (
        apply_us_master_plan,
        load_core_us_rows,
        normalize_us_basic_row,
        plan_us_master,
    )

    normalized = []
    for row in rows:
        item = normalize_us_basic_row(row)
        if item is not None:
            normalized.append(item)
    core_rows = load_core_us_rows(cur)
    plan = plan_us_master(normalized, core_rows, ingest_complete=False)
    if dry_run:
        return plan["stats"]
    return apply_us_master_plan(cur, conn, plan)


def build_payload(rows: list[dict], default_market: str) -> list[tuple]:
    payload = []
    seen = set()
    for r in rows:
        raw = _pick(r, "ts_code", "symbol", "code")
        if not raw:
            continue
        item = row_to_payload(str(raw), r, default_market)
        if not item:
            continue
        if item[0] in seen:
            continue
        seen.add(item[0])
        payload.append(item)
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(description="补全 core.instruments 港美 name 等字段（Tushare）")
    ap.add_argument("--timeout", type=int, default=480, help="总超时秒，默认 8 分钟")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    deadline = time.time() + args.timeout
    t0 = time.time()

    log("== 探测/拉取 hk_basic ==")
    hk_src, hk_rows, hk_note = fetch_hk(deadline)
    log(f"  source={hk_src or 'NONE'} rows={len(hk_rows)} note={hk_note}")

    log("== 探测/拉取 us_basic ==")
    us_src, us_rows, us_note = fetch_us(deadline)
    log(f"  source={us_src or 'NONE'} rows={len(us_rows)} note={us_note}")
    # 持久主数据在 crawl/crawl_us_basic.py。这里只补本轮拉到的行，不对账过期标的。

    conn = connect()
    cur = conn.cursor()
    try:
        before = named_counts(cur)
        log(f"补全前: {before}")
        log(f"抽查前: {spot(cur, ['00700.HK', 'AAPL.US'])}")

        hk_stats = _apply_hk_master(cur, conn, hk_rows, args.dry_run)
        log(f"  HK master {hk_stats}")

        us_stats = _apply_us_master(cur, conn, us_rows, args.dry_run)
        log(f"  US master {us_stats}")

        after = named_counts(cur)
        samples = spot(cur, ["00700.HK", "AAPL.US"])
        log(f"补全后: {after}")
        log(f"抽查后: {samples}")
        skipped_reason = []
        if not hk_src:
            skipped_reason.append(f"HK skipped: {hk_note or 'no source'}")
        if not us_src:
            skipped_reason.append(f"US skipped: {us_note or 'no source'}")
        if skipped_reason:
            log("SKIP: " + " | ".join(skipped_reason))
        log(f"耗时 {time.time()-t0:.1f}s dry_run={args.dry_run}")
        # 两边都完全失败才非 0；部分成功仍 0
        if not hk_src and not us_src:
            return 2
        return 0
    finally:
        try:
            cur.close()
        except Exception:
            pass
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
