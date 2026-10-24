#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 1：把老表数据幂等迁入 core/market 新表。

用法（在 services/fin_data 下）：
  python3 scripts/migrate_phase1.py --precheck
  python3 scripts/migrate_phase1.py --tables instruments,calendar
  python3 scripts/migrate_phase1.py --tables all
  python3 scripts/migrate_phase1.py --verify-only
  python3 scripts/migrate_phase1.py --tables instruments,calendar --skip-backup

默认 --tables=instruments,calendar，避免误跑 daily_kline 等大表。
约束：只 INSERT 新表 + 老表备份；禁止 DROP/ALTER 老表、禁止删老表数据。
source_priority：新表列为 INT，tushare 来源写 1（语义=tushare）。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date, datetime
from typing import Any, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.schema_guard import guard_market_shell_ddl  # noqa: E402
from core.db_config import (  # noqa: E402
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PASSWORD,
    DB_PORT,
    DB_USER,
)
from core.symbol_utils import (  # noqa: E402
    SymbolError,
    classify_instrument,
    currency_for_market,
    exchange_for_market,
    normalize_exchange,
    normalize_symbol,
    parse_ts_code,
)

BAK_SUFFIX = datetime.now().strftime("%Y%m%d")
PAGE_SIZE_DEFAULT = 5000

EXCHANGE_SEED = [
    ("SH", "上海证券交易所", "CN", "Asia/Shanghai", "CNY"),
    ("SZ", "深圳证券交易所", "CN", "Asia/Shanghai", "CNY"),
    ("BJ", "北京证券交易所", "CN", "Asia/Shanghai", "CNY"),
    ("HKEX", "香港交易所", "HK", "Asia/Hong_Kong", "HKD"),
    ("NASDAQ", "NASDAQ", "US", "America/New_York", "USD"),
    ("NYSE", "纽约证券交易所", "US", "America/New_York", "USD"),
    ("AMEX", "美国证券交易所", "US", "America/New_York", "USD"),
]

CAL_EXCHANGE_TO_MARKET = {"SSE": "SH", "SZSE": "SZ", "BSE": "BJ", "HKEX": "HK"}

# 设计文档 3.3 要迁的老表；实际不存在则跳过
SOURCE_TABLES = [
    "tushare_a_stock_basic",
    "tushare_hk_basic",
    "tushare_us_basic",
    "hk_basic",
    "us_basic",
    "market_calendar",
    "tushare_trade_cal",
    "daily_kline",
    "mirror_hk_daily",
    "mirror_us_daily",
    "mirror_a_daily_basic",
    "mirror_adj_factor",
]

LOGICAL_TABLES = ("instruments", "calendar", "kline", "daily_basic", "adj_factor")
DEFAULT_TABLES = ("instruments", "calendar")
SOURCE_FOR_LOGICAL = {
    "instruments": (
        "tushare_a_stock_basic",
        "tushare_hk_basic",
        "tushare_us_basic",
        "hk_basic",
        "us_basic",
    ),
    "calendar": ("market_calendar", "tushare_trade_cal"),
    "kline": ("daily_kline", "mirror_hk_daily", "mirror_us_daily"),
    "daily_basic": ("mirror_a_daily_basic",),
    "adj_factor": ("mirror_adj_factor",),
}
HK_US_BASIC_CANDIDATES = ("tushare_hk_basic", "tushare_us_basic", "hk_basic", "us_basic")
SOURCE_PRIORITY_TUSHARE = 1  # 新表列为 INT；1 = tushare


def log(msg: str) -> None:
    print(msg, flush=True)


def parse_tables_arg(raw: str) -> list[str]:
    items = [x.strip().lower() for x in (raw or "").split(",") if x.strip()]
    if not items or items == ["all"]:
        return list(LOGICAL_TABLES) if items == ["all"] else list(DEFAULT_TABLES)
    unknown = [x for x in items if x not in LOGICAL_TABLES]
    if unknown:
        raise SystemExit(f"--tables 非法: {unknown}，可选: {','.join(LOGICAL_TABLES)} 或 all")
    # 去重且保序
    seen: list[str] = []
    for x in items:
        if x not in seen:
            seen.append(x)
    return seen


def sources_for_tables(tables: list[str]) -> list[str]:
    out: list[str] = []
    for t in tables:
        for src in SOURCE_FOR_LOGICAL[t]:
            if src not in out:
                out.append(src)
    return out


def describe_columns(cur, schema: str, table: str) -> list[str]:
    cur.execute(f"DESCRIBE `{schema}_{table}`" if schema != DB_NAME else f"DESCRIBE `{table}`")
    return [r["Field"] for r in cur.fetchall()]


def print_precheck(cur) -> None:
    log("======== 预检：老表 ========")
    log(f"{'表':<28} {'存在':<8} {'行数':>10}  关键列")
    for t in [
        "tushare_a_stock_basic",
        "market_calendar",
        "daily_kline",
        "mirror_hk_daily",
        "mirror_us_daily",
        "mirror_a_daily_basic",
        "mirror_adj_factor",
        "tushare_trade_cal",
        *HK_US_BASIC_CANDIDATES,
    ]:
        if not table_exists(cur, DB_NAME, t):
            log(f"{t:<28} {'否':<8} {'-':>10}  (不存在，跳过)")
            continue
        n = count_table(cur, f"`{t}`")
        cols = describe_columns(cur, DB_NAME, t)
        log(f"{t:<28} {'是':<8} {n:>10}  {','.join(cols)}")

    log("\n======== SHOW TABLES LIKE '%basic%' ========")
    cur.execute("SHOW TABLES LIKE %s", ("%basic%",))
    rows = cur.fetchall()
    if not rows:
        log("(none)")
    else:
        key = list(rows[0].keys())[0]
        for r in rows:
            log(f"  {r[key]}")

    log("\n======== 预检：新表 ========")
    for schema, table in (
        ("core", "instruments"),
        ("core", "exchanges"),
        ("core", "trade_calendar"),
        ("core", "industry_classification"),
        ("core", "instrument_industry_map"),
        ("market", "daily_kline"),
        ("market", "daily_basic"),
        ("market", "adj_factor"),
    ):
        if not table_exists(cur, DB_NAME, f"{schema}_{table}"):
            log(f"{schema}_{table}: ABSENT")
            continue
        n = count_table(cur, f"`{schema}_{table}`")
        log(f"{schema}_{table}: {n}")


def connect():
    import pymysql
    import pymysql.cursors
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
        read_timeout=300,
        write_timeout=300,
    )


def table_exists(cur, schema: str, table: str) -> bool:
    cur.execute(
        "SELECT 1 FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s LIMIT 1",
        (schema, table),
    )
    return cur.fetchone() is not None


def count_table(cur, qualified: str) -> int:
    cur.execute(f"SELECT COUNT(*) AS c FROM {qualified}")
    return int(cur.fetchone()["c"])


def norm_date(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    if not s:
        return None
    compact = s.replace("-", "").replace("/", "")[:8]
    if len(compact) == 8 and compact.isdigit():
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return s[:10]


def exec_schema_sql(cur, path: str) -> list[tuple[str, str, bool, str]]:
    """执行 phase1_schema.sql，返回 [(表名, 唯一键摘要, 成功, 备注)]."""
    sql = open(path, encoding="utf-8").read()
    guard_market_shell_ddl(sql, conn=cur, path=path)
    statements: list[str] = []
    buf: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(buf))
            buf = []
    if buf:
        statements.append("\n".join(buf))

    expected = [
        ("core_instruments", "UNIQUE(code,market) + UNIQUE(symbol)"),
        ("core_exchanges", "UNIQUE(code)"),
        ("core_trade_calendar", "UNIQUE(market, trade_date)"),
        ("core_industry_classification", "UNIQUE(standard, level, code)"),
        ("core_instrument_industry_map", "UNIQUE(instrument_id, standard, level, effective_date)"),
        ("market_daily_kline", "UNIQUE(instrument_id, trade_date)"),
        ("market_daily_basic", "UNIQUE(instrument_id, trade_date)"),
        ("market_adj_factor", "UNIQUE(instrument_id, trade_date)"),
    ]
    results = []
    for stmt in statements:
        try:
            cur.execute(stmt)
            snippet = stmt.strip().split("\n", 1)[0][:80]
            log(f"  DDL ok: {snippet}")
        except Exception as ex:
            log(f"  DDL FAIL: {ex}")
            raise

    for name, uk in expected:
        ok = table_exists(cur, DB_NAME, name)
        results.append((name, uk, ok, "created_or_exists" if ok else "MISSING"))
    return results


def seed_exchanges(cur) -> int:
    cur.executemany(
        "INSERT IGNORE INTO `core_exchanges` (`code`,`name`,`country`,`timezone`,`currency`) "
        "VALUES (%s,%s,%s,%s,%s)",
        EXCHANGE_SEED,
    )
    return cur.rowcount


def backup_table(cur, conn, table: str) -> dict:
    """CREATE TABLE LIKE + 若备份为空则 INSERT SELECT。不存在的老表跳过。"""
    out = {"table": table, "old_rows": None, "bak_table": None, "method": "skip", "ok": False}
    if not table_exists(cur, DB_NAME, table):
        out["method"] = "absent"
        out["ok"] = True
        log(f"  备份跳过（表不存在）: {table}")
        return out
    old_rows = count_table(cur, f"`{table}`")
    out["old_rows"] = old_rows
    bak = f"{table}_bak_{BAK_SUFFIX}"
    out["bak_table"] = bak
    cur.execute(f"CREATE TABLE IF NOT EXISTS `{bak}` LIKE `{table}`")
    bak_rows = count_table(cur, f"`{bak}`")
    if bak_rows >= old_rows and old_rows > 0:
        out["method"] = f"LIKE+already_filled({bak_rows})"
        out["ok"] = True
        log(f"  备份已存在: {bak} rows={bak_rows}")
        conn.commit()
        return out
    if old_rows == 0:
        out["method"] = "LIKE+empty_source"
        out["ok"] = True
        log(f"  备份空表结构: {bak} (源表 0 行)")
        conn.commit()
        return out
    t0 = time.time()
    cur.execute(f"INSERT IGNORE INTO `{bak}` SELECT * FROM `{table}`")
    conn.commit()
    bak_rows = count_table(cur, f"`{bak}`")
    out["method"] = f"CREATE TABLE LIKE + INSERT SELECT ({time.time()-t0:.1f}s, bak={bak_rows})"
    out["ok"] = bak_rows >= old_rows
    log(f"  备份 {table} {old_rows} → {bak} {bak_rows}  {out['method']}")
    return out


def load_symbol_ids(cur) -> dict[str, int]:
    cur.execute("SELECT id, symbol FROM `core_instruments`")
    return {r["symbol"]: int(r["id"]) for r in cur.fetchall()}


def ensure_instruments(cur, conn, cache: dict[str, int], parsed_rows: list[dict], names: Optional[dict] = None) -> int:
    """parsed_rows: parse_ts_code 结果列表；缺的先 INSERT IGNORE 再回填 cache。"""
    missing = []
    seen = set()
    for p in parsed_rows:
        sym = p["symbol"]
        if sym in cache or sym in seen:
            continue
        seen.add(sym)
        missing.append(p)
    if not missing:
        return 0
    payload = []
    for p in missing:
        classified = classify_instrument(
            market=p["market"],
            symbol=p["symbol"],
            code=p["code"],
            is_index=0,
        )
        payload.append((
            p["symbol"],
            p["code"],
            p["market"],
            normalize_exchange(None, p["market"]) or exchange_for_market(p["market"]),
            (names or {}).get(p["symbol"]) or None,
            currency_for_market(p["market"]),
            0,
            2,
            classified["instrument_type"],
            classified["governance_flag"],
            classified["asset_type"],
        ))
    cur.executemany(
        "INSERT IGNORE INTO `core_instruments` "
        "(`symbol`,`code`,`market`,`exchange`,`name`,`currency`,`is_index`,`source_priority`,"
        "`instrument_type`,`governance_flag`,`asset_type`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        payload,
    )
    conn.commit()
    symbols = [p["symbol"] for p in missing]
    created = 0
    for i in range(0, len(symbols), 1000):
        chunk = symbols[i:i + 1000]
        ph = ",".join(["%s"] * len(chunk))
        cur.execute(f"SELECT id, symbol FROM `core_instruments` WHERE symbol IN ({ph})", chunk)
        for r in cur.fetchall():
            if r["symbol"] not in cache:
                created += 1
            cache[r["symbol"]] = int(r["id"])
    return created


def _pick_col(row: dict, *names: str):
    lower = {str(k).lower(): k for k in row.keys()}
    for n in names:
        k = lower.get(n.lower())
        if k is not None:
            return row.get(k)
    return None


def _insert_instruments(cur, conn, payload: list[tuple]) -> tuple[int, int]:
    """返回 (inserted_or_updated, error)。rowcount: 1=insert 2=update。"""
    if not payload:
        return 0, 0
    before = count_table(cur, "`core_instruments`")
    cur.executemany(
        "INSERT INTO `core_instruments` "
        "(`symbol`,`code`,`market`,`exchange`,`name`,`name_en`,"
        "`industry_l1`,`industry_l2`,`industry_l3`,"
        "`list_status`,`list_date`,`delist_date`,`currency`,`is_index`,`source_priority`,"
        "`instrument_type`,`governance_flag`,`asset_type`,`list_board`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON DUPLICATE KEY UPDATE "
        "`name`=COALESCE(VALUES(`name`),`name`),"
        "`industry_l1`=COALESCE(VALUES(`industry_l1`),`industry_l1`),"
        "`list_status`=COALESCE(VALUES(`list_status`),`list_status`),"
        "`list_date`=COALESCE(VALUES(`list_date`),`list_date`),"
        "`delist_date`=COALESCE(VALUES(`delist_date`),`delist_date`),"
        "`source_priority`=LEAST(`source_priority`, VALUES(`source_priority`)),"
        "`governance_flag`=IF(`instrument_type` IS NULL, VALUES(`governance_flag`), `governance_flag`),"
        "`instrument_type`=COALESCE(`instrument_type`, VALUES(`instrument_type`)),"
        "`asset_type`=COALESCE(`asset_type`, VALUES(`asset_type`)),"
        "`list_board`=COALESCE(`list_board`, VALUES(`list_board`))",
        payload,
    )
    conn.commit()
    after = count_table(cur, "`core_instruments`")
    inserted = max(0, after - before)
    skipped = max(0, len(payload) - inserted)
    return inserted, skipped


def _row_to_instrument_tuple(ts_code: str, row: dict, default_market: str | None = None):
    p = parse_ts_code(ts_code, default_market)
    # 强制走 normalize_symbol，与工具层口径一致
    symbol = normalize_symbol(ts_code, default_market)
    p["symbol"] = symbol
    name = _pick_col(row, "name", "name_cn", "stock_name")
    industry = _pick_col(row, "industry", "industry_l1")
    classified = classify_instrument(
        market=p["market"],
        symbol=symbol,
        code=p["code"],
        is_index=0,
    )
    exchange = normalize_exchange(_pick_col(row, "exchange"), p["market"]) or exchange_for_market(
        p["market"]
    )
    return (
        symbol,
        p["code"],
        p["market"],
        exchange,
        name,
        _pick_col(row, "name_en", "enname"),
        industry,
        None,
        None,
        _pick_col(row, "list_status", "liststatus"),
        norm_date(_pick_col(row, "list_date", "list_dt")),
        norm_date(_pick_col(row, "delist_date")),
        currency_for_market(p["market"]),
        0,
        SOURCE_PRIORITY_TUSHARE,
        classified["instrument_type"],
        classified["governance_flag"],
        classified["asset_type"],
        _pick_col(row, "list_board"),
    )


def migrate_hk_us_basic(cur, conn, page_size: int) -> list[dict]:
    """若存在 hk/us basic 表则迁入 instruments；不存在则跳过。"""
    results = []
    for src in HK_US_BASIC_CANDIDATES:
        if not table_exists(cur, DB_NAME, src):
            results.append({
                "source": src, "old": 0, "processed": 0, "skipped": 0, "error": 0,
                "note": "表不存在，跳过",
            })
            log(f"  {src}: 不存在，跳过")
            continue
        cols = set(describe_columns(cur, DB_NAME, src))
        code_col = "ts_code" if "ts_code" in cols else ("symbol" if "symbol" in cols else None)
        if not code_col:
            results.append({
                "source": src, "old": count_table(cur, f"`{src}`"),
                "processed": 0, "skipped": 0, "error": 0,
                "note": f"无 ts_code/symbol 列: {sorted(cols)}",
            })
            log(f"  {src}: 无代码列，跳过 cols={sorted(cols)}")
            continue
        default_mkt = "HK" if "hk" in src else ("US" if "us" in src else None)
        old = count_table(cur, f"`{src}`")
        processed = skipped = error = inserted = 0
        last_code = ""
        while True:
            cur.execute(
                f"SELECT * FROM `{src}` WHERE `{code_col}` > %s ORDER BY `{code_col}` LIMIT %s",
                (last_code, page_size),
            )
            rows = cur.fetchall()
            if not rows:
                break
            last_code = rows[-1][code_col]
            payload = []
            for r in rows:
                processed += 1
                raw = r.get(code_col)
                try:
                    payload.append(_row_to_instrument_tuple(str(raw), r, default_mkt))
                except SymbolError as ex:
                    error += 1
                    log(f"  {src} skip {raw}: {ex}")
            ins, sk = _insert_instruments(cur, conn, payload)
            inserted += ins
            skipped += sk
        results.append({
            "source": src, "old": old, "processed": processed,
            "inserted": inserted, "skipped": skipped, "error": error,
        })
        log(f"  {src}: processed={processed} inserted={inserted} skipped={skipped} error={error}")
    return results


def migrate_instruments_from_basic(cur, conn, page_size: int) -> dict:
    """tushare_a_stock_basic → core_instruments；另探测 hk/us basic。"""
    src = "tushare_a_stock_basic"
    if not table_exists(cur, DB_NAME, src):
        extra = migrate_hk_us_basic(cur, conn, page_size)
        return {
            "source": src, "old": 0, "processed": 0, "skipped": 0, "error": 0,
            "note": "表不存在", "extras": extra,
        }
    old = count_table(cur, f"`{src}`")
    processed = inserted = skipped = error = 0
    last_code = ""
    while True:
        cur.execute(
            "SELECT ts_code, symbol, name, industry, list_status, list_date, delist_date "
            f"FROM `{src}` WHERE ts_code > %s ORDER BY ts_code LIMIT %s",
            (last_code, page_size),
        )
        rows = cur.fetchall()
        if not rows:
            break
        last_code = rows[-1]["ts_code"]
        payload = []
        for r in rows:
            processed += 1
            try:
                payload.append(_row_to_instrument_tuple(r["ts_code"], r))
            except SymbolError as ex:
                error += 1
                log(f"  instruments skip {r.get('ts_code')}: {ex}")
        ins, sk = _insert_instruments(cur, conn, payload)
        inserted += ins
        skipped += sk
    extras = migrate_hk_us_basic(cur, conn, page_size)
    new_cnt = count_table(cur, "`core_instruments`")
    log(f"  instruments A股: processed={processed} inserted={inserted} skipped={skipped} error={error} new={new_cnt}")
    return {
        "source": src,
        "old": old,
        "new": new_cnt,
        "processed": processed,
        "inserted": inserted,
        "skipped": skipped,
        "error": error,
        "extras": extras,
    }


def migrate_trade_calendar(cur, conn, page_size: int) -> dict:
    """优先 market_calendar；为空则降级 tushare_trade_cal（SSE→SH, SZSE→SZ）。"""
    info = {"sources": [], "old_market_calendar": 0, "old_tushare_trade_cal": 0, "new": 0}

    if table_exists(cur, DB_NAME, "market_calendar"):
        mc = count_table(cur, "`market_calendar`")
        info["old_market_calendar"] = mc
        if mc > 0:
            last_id = 0
            while True:
                cur.execute(
                    "SELECT id, market, trade_date, is_trade_day, holiday_name "
                    "FROM `market_calendar` WHERE id > %s ORDER BY id LIMIT %s",
                    (last_id, page_size),
                )
                rows = cur.fetchall()
                if not rows:
                    break
                last_id = rows[-1]["id"]
                payload = []
                for r in rows:
                    mkt = (r.get("market") or "SH").upper()
                    if mkt in CAL_EXCHANGE_TO_MARKET:
                        mkt = CAL_EXCHANGE_TO_MARKET[mkt]
                    if mkt not in ("SH", "SZ", "BJ", "HK", "US"):
                        mkt = "SH"
                    payload.append((mkt, norm_date(r["trade_date"]), int(r["is_trade_day"] or 0), r.get("holiday_name")))
                cur.executemany(
                    "INSERT IGNORE INTO `core_trade_calendar` "
                    "(`market`,`trade_date`,`is_trade_day`,`holiday_name`) VALUES (%s,%s,%s,%s)",
                    payload,
                )
                conn.commit()
            info["sources"].append("market_calendar")
        else:
            info["sources"].append("market_calendar 为空，降级")
    else:
        info["sources"].append("market_calendar 不存在")

    if table_exists(cur, DB_NAME, "tushare_trade_cal"):
        tc = count_table(cur, "`tushare_trade_cal`")
        info["old_tushare_trade_cal"] = tc
        last_ex, last_d = "", "1000-01-01"
        while True:
            cur.execute(
                "SELECT exchange, cal_date, is_open FROM `tushare_trade_cal` "
                "WHERE (exchange > %s) OR (exchange = %s AND cal_date > %s) "
                "ORDER BY exchange, cal_date LIMIT %s",
                (last_ex, last_ex, last_d, page_size),
            )
            rows = cur.fetchall()
            if not rows:
                break
            last_ex = rows[-1]["exchange"]
            last_d = rows[-1]["cal_date"]
            payload = []
            for r in rows:
                mkt = CAL_EXCHANGE_TO_MARKET.get((r.get("exchange") or "").upper())
                if not mkt:
                    continue
                payload.append((mkt, norm_date(r["cal_date"]), int(r.get("is_open") or 0), None))
            if payload:
                cur.executemany(
                    "INSERT IGNORE INTO `core_trade_calendar` "
                    "(`market`,`trade_date`,`is_trade_day`,`holiday_name`) VALUES (%s,%s,%s,%s)",
                    payload,
                )
                conn.commit()
        info["sources"].append("tushare_trade_cal")
    info["new"] = count_table(cur, "`core_trade_calendar`")
    log(f"  trade_calendar: {info}")
    return info


def _parse_or_none(ts_code: str, default_market: Optional[str] = None) -> Optional[dict]:
    try:
        return parse_ts_code(ts_code, default_market)
    except SymbolError:
        return None


def migrate_daily_kline(cur, conn, cache: dict[str, int], page_size: int) -> dict:
    """daily_kline + mirror_hk_daily + mirror_us_daily → market_daily_kline。"""
    stats = {}

    def flush_kline(rows_payload: list[tuple]) -> int:
        if not rows_payload:
            return 0
        cur.executemany(
            "INSERT IGNORE INTO `market_daily_kline` "
            "(`instrument_id`,`trade_date`,`open`,`high`,`low`,`close`,"
            "`pre_close`,`change`,`pct_chg`,`vol`,`amount`,`vwap`,`cached_at`) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            rows_payload,
        )
        conn.commit()
        return cur.rowcount

    # --- A 股 daily_kline ---
    src = "daily_kline"
    old_a = count_table(cur, f"`{src}`") if table_exists(cur, DB_NAME, src) else 0
    selected_a = 0
    if old_a:
        last_id = 0
        while True:
            cur.execute(
                "SELECT id, trade_date, ts_code, name, `open`, high, low, `close`, "
                "pct_chg, vol, amount, created_at "
                f"FROM `{src}` WHERE id > %s ORDER BY id LIMIT %s",
                (last_id, page_size),
            )
            rows = cur.fetchall()
            if not rows:
                break
            last_id = rows[-1]["id"]
            parsed = []
            names = {}
            for r in rows:
                p = _parse_or_none(r["ts_code"])
                if not p:
                    continue
                parsed.append(p)
                if r.get("name"):
                    names[p["symbol"]] = r["name"]
            ensure_instruments(cur, conn, cache, parsed, names)
            payload = []
            for r in rows:
                p = _parse_or_none(r["ts_code"])
                if not p:
                    continue
                iid = cache.get(p["symbol"])
                if not iid:
                    continue
                selected_a += 1
                payload.append((
                    iid, norm_date(r["trade_date"]),
                    r.get("open"), r.get("high"), r.get("low"), r.get("close"),
                    None, None, r.get("pct_chg"), r.get("vol"), r.get("amount"),
                    None, r.get("created_at"),
                ))
            flush_kline(payload)
            if selected_a % 50000 < page_size:
                log(f"    daily_kline A股进度 selected={selected_a}")
    stats["daily_kline"] = {"old": old_a, "selected": selected_a}

    # --- HK ---
    src = "mirror_hk_daily"
    old_hk = count_table(cur, f"`{src}`") if table_exists(cur, DB_NAME, src) else 0
    selected_hk = 0
    if old_hk:
        last_code, last_date = "", "00000000"
        while True:
            cur.execute(
                "SELECT ts_code, trade_date, `open`, high, low, `close`, pre_close, "
                "`change`, pct_chg, vol, amount, cached_at "
                f"FROM `{src}` WHERE (ts_code > %s) OR (ts_code = %s AND trade_date > %s) "
                "ORDER BY ts_code, trade_date LIMIT %s",
                (last_code, last_code, last_date, page_size),
            )
            rows = cur.fetchall()
            if not rows:
                break
            last_code = rows[-1]["ts_code"]
            last_date = rows[-1]["trade_date"]
            parsed = [_parse_or_none(r["ts_code"], "HK") for r in rows]
            parsed = [p for p in parsed if p]
            ensure_instruments(cur, conn, cache, parsed)
            payload = []
            for r in rows:
                p = _parse_or_none(r["ts_code"], "HK")
                if not p:
                    continue
                iid = cache.get(p["symbol"])
                if not iid:
                    continue
                selected_hk += 1
                payload.append((
                    iid, norm_date(r["trade_date"]),
                    r.get("open"), r.get("high"), r.get("low"), r.get("close"),
                    r.get("pre_close"), r.get("change"), r.get("pct_chg"),
                    r.get("vol"), r.get("amount"), None, r.get("cached_at"),
                ))
            flush_kline(payload)
        log(f"    mirror_hk_daily selected={selected_hk}")
    stats["mirror_hk_daily"] = {"old": old_hk, "selected": selected_hk}

    # --- US ---
    src = "mirror_us_daily"
    old_us = count_table(cur, f"`{src}`") if table_exists(cur, DB_NAME, src) else 0
    selected_us = 0
    if old_us:
        last_code, last_date = "", "00000000"
        while True:
            cur.execute(
                "SELECT ts_code, trade_date, `open`, high, low, `close`, pre_close, "
                "pct_change, vol, amount, vwap, cached_at "
                f"FROM `{src}` WHERE (ts_code > %s) OR (ts_code = %s AND trade_date > %s) "
                "ORDER BY ts_code, trade_date LIMIT %s",
                (last_code, last_code, last_date, page_size),
            )
            rows = cur.fetchall()
            if not rows:
                break
            last_code = rows[-1]["ts_code"]
            last_date = rows[-1]["trade_date"]
            parsed = [_parse_or_none(r["ts_code"], "US") for r in rows]
            parsed = [p for p in parsed if p]
            ensure_instruments(cur, conn, cache, parsed)
            payload = []
            for r in rows:
                p = _parse_or_none(r["ts_code"], "US")
                if not p:
                    continue
                iid = cache.get(p["symbol"])
                if not iid:
                    continue
                selected_us += 1
                chg = None
                if r.get("close") is not None and r.get("pre_close") is not None:
                    try:
                        chg = float(r["close"]) - float(r["pre_close"])
                    except (TypeError, ValueError):
                        chg = None
                payload.append((
                    iid, norm_date(r["trade_date"]),
                    r.get("open"), r.get("high"), r.get("low"), r.get("close"),
                    r.get("pre_close"), chg, r.get("pct_change"),
                    r.get("vol"), r.get("amount"), r.get("vwap"), r.get("cached_at"),
                ))
            flush_kline(payload)
        log(f"    mirror_us_daily selected={selected_us}")
    stats["mirror_us_daily"] = {"old": old_us, "selected": selected_us}

    new_cnt = count_table(cur, "`market_daily_kline`")
    old_sum = old_a + old_hk + old_us
    stats["new"] = new_cnt
    stats["old_sum"] = old_sum
    log(f"  daily_kline 合计 old={old_sum} → new={new_cnt}")
    return stats


def migrate_daily_basic(cur, conn, cache: dict[str, int], page_size: int) -> dict:
    src = "mirror_a_daily_basic"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "selected": 0, "note": "表不存在"}
    old = count_table(cur, f"`{src}`")
    selected = 0
    last_code, last_date = "", "00000000"
    while True:
        cur.execute(
            "SELECT ts_code, trade_date, pe, pe_ttm, pb, ps, dv_ratio, "
            "total_mv, circ_mv, turnover_rate, volume_ratio "
            f"FROM `{src}` WHERE (ts_code > %s) OR (ts_code = %s AND trade_date > %s) "
            "ORDER BY ts_code, trade_date LIMIT %s",
            (last_code, last_code, last_date, page_size),
        )
        rows = cur.fetchall()
        if not rows:
            break
        last_code = rows[-1]["ts_code"]
        last_date = rows[-1]["trade_date"]
        parsed = [_parse_or_none(r["ts_code"]) for r in rows]
        parsed = [p for p in parsed if p]
        ensure_instruments(cur, conn, cache, parsed)
        payload = []
        for r in rows:
            p = _parse_or_none(r["ts_code"])
            if not p:
                continue
            iid = cache.get(p["symbol"])
            if not iid:
                continue
            selected += 1
            payload.append((
                iid, norm_date(r["trade_date"]),
                r.get("pe"), r.get("pe_ttm"), r.get("pb"), r.get("ps"), r.get("dv_ratio"),
                r.get("total_mv"), r.get("circ_mv"), r.get("turnover_rate"), r.get("volume_ratio"),
            ))
        if payload:
            cur.executemany(
                "INSERT IGNORE INTO `market_daily_basic` "
                "(`instrument_id`,`trade_date`,`pe`,`pe_ttm`,`pb`,`ps`,`dv_ratio`,"
                "`total_mv`,`circ_mv`,`turnover_rate`,`volume_ratio`) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                payload,
            )
            conn.commit()
        if selected % 50000 < page_size:
            log(f"    daily_basic 进度 selected={selected}")
    new_cnt = count_table(cur, "`market_daily_basic`")
    log(f"  daily_basic old={old} selected={selected} → new={new_cnt}")
    return {"source": src, "old": old, "selected": selected, "new": new_cnt}


def migrate_adj_factor(cur, conn, cache: dict[str, int], page_size: int) -> dict:
    src = "mirror_adj_factor"
    if not table_exists(cur, DB_NAME, src):
        return {"source": src, "old": 0, "new": 0, "selected": 0, "note": "表不存在"}
    old = count_table(cur, f"`{src}`")
    selected = 0
    last_code, last_date = "", "00000000"
    while True:
        cur.execute(
            "SELECT ts_code, trade_date, adj_factor "
            f"FROM `{src}` WHERE (ts_code > %s) OR (ts_code = %s AND trade_date > %s) "
            "ORDER BY ts_code, trade_date LIMIT %s",
            (last_code, last_code, last_date, page_size),
        )
        rows = cur.fetchall()
        if not rows:
            break
        last_code = rows[-1]["ts_code"]
        last_date = rows[-1]["trade_date"]
        parsed = [_parse_or_none(r["ts_code"]) for r in rows]
        parsed = [p for p in parsed if p]
        ensure_instruments(cur, conn, cache, parsed)
        payload = []
        for r in rows:
            p = _parse_or_none(r["ts_code"])
            if not p:
                continue
            iid = cache.get(p["symbol"])
            if not iid:
                continue
            selected += 1
            payload.append((iid, norm_date(r["trade_date"]), r.get("adj_factor")))
        if payload:
            cur.executemany(
                "INSERT IGNORE INTO `market_adj_factor` "
                "(`instrument_id`,`trade_date`,`adj_factor`) VALUES (%s,%s,%s)",
                payload,
            )
            conn.commit()
        if selected % 50000 < page_size:
            log(f"    adj_factor 进度 selected={selected}")
    new_cnt = count_table(cur, "`market_adj_factor`")
    log(f"  adj_factor old={old} selected={selected} → new={new_cnt}")
    return {"source": src, "old": old, "selected": selected, "new": new_cnt}


def verify(cur) -> dict:
    out: dict[str, Any] = {"counts": [], "symbols": [], "joins": []}

    pairs = [
        ("tushare_a_stock_basic", "core_instruments (含港美 stub)", None),
        ("market_calendar", "core_trade_calendar", None),
        ("tushare_trade_cal", "core_trade_calendar", None),
        ("daily_kline", "market_daily_kline (三地合计)", None),
        ("mirror_hk_daily", "market_daily_kline (三地合计)", None),
        ("mirror_us_daily", "market_daily_kline (三地合计)", None),
        ("mirror_a_daily_basic", "market_daily_basic", "market_daily_basic"),
        ("mirror_adj_factor", "market_adj_factor", "market_adj_factor"),
    ]
    new_counts = {
        "core_instruments": count_table(cur, "`core_instruments`") if table_exists(cur, DB_NAME, "core_instruments") else 0,
        "core_exchanges": count_table(cur, "`core_exchanges`") if table_exists(cur, DB_NAME, "core_exchanges") else 0,
        "core_trade_calendar": count_table(cur, "`core_trade_calendar`") if table_exists(cur, DB_NAME, "core_trade_calendar") else 0,
        "core_industry_classification": count_table(cur, "`core_industry_classification`") if table_exists(cur, DB_NAME, "core_industry_classification") else 0,
        "core_instrument_industry_map": count_table(cur, "`core_instrument_industry_map`") if table_exists(cur, DB_NAME, "core_instrument_industry_map") else 0,
        "market_daily_kline": count_table(cur, "`market_daily_kline`") if table_exists(cur, DB_NAME, "market_daily_kline") else 0,
        "market_daily_basic": count_table(cur, "`market_daily_basic`") if table_exists(cur, DB_NAME, "market_daily_basic") else 0,
        "market_adj_factor": count_table(cur, "`market_adj_factor`") if table_exists(cur, DB_NAME, "market_adj_factor") else 0,
    }
    for old, new_label, new_qual in pairs:
        old_n = count_table(cur, f"`{old}`") if table_exists(cur, DB_NAME, old) else None
        out["counts"].append({"old_table": old, "old_rows": old_n, "new": new_label})
    out["new_counts"] = new_counts

    cur.execute(
        "SELECT symbol, code, market FROM `core_instruments` "
        "WHERE symbol IN ('600000.SH','000001.SZ','00700.HK','AAPL.US') ORDER BY symbol"
    )
    out["symbols"] = list(cur.fetchall())

    cur.execute(
        "SELECT symbol, COUNT(*) c FROM `core_instruments` "
        "WHERE symbol NOT REGEXP '^[A-Z0-9]+\\.(SH|SZ|BJ|HK|US)$' GROUP BY symbol LIMIT 10"
    )
    out["bad_symbols"] = list(cur.fetchall())

    for sym in ("600000.SH", "00700.HK", "AAPL.US"):
        cur.execute(
            "SELECT i.symbol, k.trade_date, k.`close`, k.vol "
            "FROM `market_daily_kline` k "
            "JOIN `core_instruments` i ON i.id = k.instrument_id "
            "WHERE i.symbol=%s ORDER BY k.trade_date DESC LIMIT 2",
            (sym,),
        )
        out["joins"].append({"symbol": sym, "rows": list(cur.fetchall())})
    return out


def run_migrate(cur, conn, page_size: int, tables: list[str]) -> dict:
    out: dict[str, Any] = {}
    cache: dict[str, int] | None = None

    def get_cache() -> dict[str, int]:
        nonlocal cache
        if cache is None:
            cache = load_symbol_ids(cur)
            log(f"  instruments cache size={len(cache)}")
        return cache

    if "instruments" in tables:
        log("== 迁移 instruments ==")
        out["instruments"] = migrate_instruments_from_basic(cur, conn, page_size)
        cache = load_symbol_ids(cur)
        log(f"  instruments cache size={len(cache)}")

    if "calendar" in tables:
        log("== 迁移 trade_calendar ==")
        out["calendar"] = migrate_trade_calendar(cur, conn, page_size)

    if "kline" in tables:
        log("== 迁移 daily_kline（三地）==")
        out["kline"] = migrate_daily_kline(cur, conn, get_cache(), page_size)

    if "daily_basic" in tables:
        log("== 迁移 daily_basic ==")
        out["daily_basic"] = migrate_daily_basic(cur, conn, get_cache(), page_size)

    if "adj_factor" in tables:
        log("== 迁移 adj_factor ==")
        out["adj_factor"] = migrate_adj_factor(cur, conn, get_cache(), page_size)

    return out


def print_verify(v: dict) -> None:
    log("\n======== 行数对比 ========")
    log(f"{'老表':<28} {'老表行数':>12}   新表")
    for row in v["counts"]:
        old = "ABSENT" if row["old_rows"] is None else str(row["old_rows"])
        log(f"{row['old_table']:<28} {old:>12}   {row['new']}")
    log("\n新表行数:")
    for k, n in v["new_counts"].items():
        log(f"  {k}: {n}")
    log("\n======== symbol 抽查 ========")
    for r in v["symbols"]:
        log(f"  {r}")
    if v["bad_symbols"]:
        log(f"  格式异常: {v['bad_symbols']}")
    else:
        log("  全表抽样：无不符合 ^[A-Z0-9]+.(SH|SZ|BJ|HK|US)$ 的 symbol")
    log("\n======== daily_kline JOIN 抽查 ========")
    for j in v["joins"]:
        log(f"  {j['symbol']}: {j['rows']}")


def main() -> int:
    ap = argparse.ArgumentParser(description="fin-data Phase 1 迁移（幂等，默认同小表）")
    ap.add_argument("--page-size", type=int, default=PAGE_SIZE_DEFAULT)
    ap.add_argument(
        "--tables",
        default="instruments,calendar",
        help="逗号分隔: instruments,calendar,kline,daily_basic,adj_factor 或 all",
    )
    ap.add_argument("--skip-backup", action="store_true")
    ap.add_argument("--skip-schema", action="store_true", help="跳过 CREATE SCHEMA/TABLE IF NOT EXISTS")
    ap.add_argument("--skip-idempotent", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--precheck", action="store_true")
    args = ap.parse_args()
    tables = parse_tables_arg(args.tables)

    schema_path = os.path.join(_HERE, "phase1_schema.sql")
    t0 = time.time()
    conn = connect()
    cur = conn.cursor()
    try:
        if args.precheck:
            print_precheck(cur)
            return 0
        if args.verify_only:
            print_verify(verify(cur))
            return 0

        log(f"本轮 tables={tables}")
        ddl = []
        if not args.skip_schema:
            log("== 0) 建 schema / 表（IF NOT EXISTS）==")
            ddl = exec_schema_sql(cur, schema_path)
            seed_exchanges(cur)
            conn.commit()
            for name, uk, ok, note in ddl:
                log(f"  {name}: uk={uk} ok={ok} ({note})")

        backups = []
        if not args.skip_backup:
            log("== 0b) 备份本轮相关老表（已存在则跳过填充）==")
            for t in sources_for_tables(tables):
                backups.append(backup_table(cur, conn, t))

        log("== 迁移开始 ==")
        migrate_stats = run_migrate(cur, conn, args.page_size, tables)
        counts_after = verify(cur)["new_counts"]

        idempotent = None
        if not args.skip_idempotent:
            log("== 幂等重跑（仅本轮 tables）==")
            t1 = time.time()
            run_migrate(cur, conn, args.page_size, tables)
            counts_rerun = verify(cur)["new_counts"]
            idempotent = {
                "before": counts_after,
                "after": counts_rerun,
                "unchanged": counts_after == counts_rerun,
                "seconds": round(time.time() - t1, 1),
            }
            log(f"  行数不变: {idempotent['unchanged']}  before={counts_after} after={counts_rerun}")

        v = verify(cur)
        print_verify(v)
        log(f"\n备份摘要: {[{k: b[k] for k in ('table','old_rows','bak_table','method','ok')} for b in backups]}")
        log(f"迁移统计: {migrate_stats}")
        log(f"幂等: {idempotent}")
        log(f"总耗时 {time.time()-t0:.1f}s")
        if ddl:
            return 0 if all(ok for _, _, ok, _ in ddl) else 1
        return 0
    finally:
        try:
            cur.close()
        except Exception:
            pass
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
