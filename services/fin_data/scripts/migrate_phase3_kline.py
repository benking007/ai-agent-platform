#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 3 补充：建 market.kline_stats / market.hk_kline_stats，幂等迁入老表。

用法（在 services/fin_data 下）：
  python3 scripts/migrate_phase3_kline.py --precheck
  python3 scripts/migrate_phase3_kline.py
  python3 scripts/migrate_phase3_kline.py --verify-only
  python3 scripts/migrate_phase3_kline.py --tables kline_stats
  python3 scripts/migrate_phase3_kline.py --tables hk_kline_stats

约束：只 CREATE 新表 + INSERT 新表；禁止 DROP/ALTER 老表、禁止删老表数据。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_config import (  # noqa: E402
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PASSWORD,
    DB_PORT,
    DB_USER,
)
from core.symbol_utils import SymbolError, infer_cn_market, parse_ts_code  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
PROGRESS_PATH = os.environ.get(
    "PHASE3_KLINE_PROGRESS",
    "/tmp/fin_data_migrate_phase3_kline.progress",
)
SCHEMA_SQL = os.path.join(_FINDATA_ROOT, "migrations", "phase3_kline_schema.sql")
PAGE_SIZE = 5000
LOGICAL_TABLES = ("kline_stats", "hk_kline_stats")
EXPECTED_TABLES = [
    ("market.kline_stats", "UNIQUE(instrument_id, trade_date)"),
    ("market.hk_kline_stats", "UNIQUE(instrument_id, trade_date)"),
]


def log(msg: str) -> None:
    print(msg, flush=True)


def write_progress(msg: str) -> None:
    ts = datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        with open(PROGRESS_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception as ex:
        log(f"  progress write fail: {ex}")
    log(msg)


def parse_tables_arg(raw: str) -> list[str]:
    items = [x.strip().lower() for x in (raw or "").split(",") if x.strip()]
    if not items or items == ["all"]:
        return list(LOGICAL_TABLES)
    unknown = [x for x in items if x not in LOGICAL_TABLES]
    if unknown:
        raise SystemExit(f"--tables 非法: {unknown}，可选: {','.join(LOGICAL_TABLES)} 或 all")
    seen: list[str] = []
    for x in items:
        if x not in seen:
            seen.append(x)
    return seen


def connect():
    import pymysql
    import pymysql.cursors

    return pymysql.connect(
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


def describe_columns(cur, schema: str, table: str) -> list[str]:
    cur.execute(
        f"DESCRIBE `{schema}_{table}`" if schema != DB_NAME else f"DESCRIBE `{table}`"
    )
    return [r["Field"] for r in cur.fetchall()]


def iso_date(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%d")
    if isinstance(raw, date):
        return raw.strftime("%Y-%m-%d")
    s = str(raw).strip()
    if not s:
        return None
    digits = s.replace("-", "")[:8]
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return s[:10]


def created_dt(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%d %H:%M:%S")
    s = str(raw).strip()
    if not s:
        return None
    if len(s) >= 19 and s[4] == "-" and s[10:11] in (" ", "T"):
        return s[:19].replace("T", " ")
    d = iso_date(s)
    return f"{d} 00:00:00" if d else None


def _parse_or_none(ts_code: str, default_market: Optional[str] = None) -> Optional[dict]:
    try:
        return parse_ts_code(ts_code, default_market)
    except SymbolError:
        return None


def _cn_market_for_code(code: str, default_market: Optional[str] = None) -> Optional[str]:
    if default_market:
        return default_market
    digits = "".join(ch for ch in str(code) if ch.isdigit())
    if digits.startswith("92") or (digits[:1] in ("8", "4") and len(digits) >= 6):
        return "BJ"
    return infer_cn_market(digits or code)


def lookup_iid(cache: dict[str, int], raw: Any, default_market: Optional[str] = None) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.upper().endswith(".SS"):
        s = s[:-3] + ".SH"
    if "." not in s:
        mkt = _cn_market_for_code(s, default_market)
        p = _parse_or_none(s, mkt)
    else:
        p = _parse_or_none(s, default_market)
        if p and p["symbol"] not in cache and p["symbol"].endswith(".SH"):
            code = p["code"]
            if code.startswith("92"):
                p = _parse_or_none(code, "BJ")
    if not p:
        return None
    return cache.get(p["symbol"])


def load_symbol_ids(cur) -> dict[str, int]:
    cur.execute("SELECT id, symbol FROM `core_instruments`")
    return {r["symbol"]: int(r["id"]) for r in cur.fetchall()}


def exec_schema_sql(cur) -> list[tuple[str, str, bool, str]]:
    sql = open(SCHEMA_SQL, encoding="utf-8").read()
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
    for stmt in statements:
        cur.execute(stmt)
        snippet = stmt.strip().split("\n", 1)[0][:80]
        log(f"  DDL ok: {snippet}")
    results = []
    for name, uk in EXPECTED_TABLES:
        schema, table = name.split(".", 1)
        ok = table_exists(cur, DB_NAME, f"{schema}_{table}")
        results.append((name, uk, ok, "created_or_exists" if ok else "MISSING"))
    return results


def print_precheck(cur) -> None:
    log("======== DESCRIBE 老表 ========")
    for tbl in LOGICAL_TABLES:
        if not table_exists(cur, DB_NAME, tbl):
            log(f"  {tbl}: ABSENT")
            continue
        cols = describe_columns(cur, DB_NAME, tbl)
        n = count_table(cur, f"`{tbl}`")
        cur.execute(f"SELECT MIN(date) AS mn, MAX(date) AS mx FROM `{tbl}`")
        row = cur.fetchone() or {}
        log(f"  {tbl}: rows={n} min={row.get('mn')} max={row.get('mx')} cols={cols}")
    log("======== 新表 ========")
    for name, _uk in EXPECTED_TABLES:
        schema, table = name.split(".", 1)
        if table_exists(cur, DB_NAME, f"{schema}_{table}"):
            n = count_table(cur, f"`{schema}_{table}`")
            cols = describe_columns(cur, DB_NAME, f"{schema}_{table}")
            log(f"  {name}: rows={n} cols={cols}")
        else:
            log(f"  {name}: ABSENT")
    log("======== instruments ========")
    if table_exists(cur, DB_NAME, "core_instruments"):
        cur.execute(
            "SELECT market, COUNT(*) AS c FROM `core_instruments` GROUP BY market"
        )
        for r in cur.fetchall():
            log(f"  market={r['market']} n={r['c']}")
    else:
        log("  core.instruments ABSENT")


def flush_upsert(cur, conn, sql: str, payload: list) -> int:
    if not payload:
        return 0
    cur.executemany(sql, payload)
    conn.commit()
    return len(payload)


def migrate_a_share(cur, conn, cache: dict[str, int]) -> dict:
    if not table_exists(cur, DB_NAME, "kline_stats"):
        return {"old": 0, "upserted": 0, "skipped": 0}
    old_n = count_table(cur, "`kline_stats`")
    upserted = 0
    skipped = 0
    last_id = 0
    sql = """
        INSERT INTO `market_kline_stats` (
            instrument_id, trade_date, latest_close, latest_pct_chg,
            consecutive_red_days, red_days_in_period, period_days, period_change_pct,
            volume, volume_ma5, volume_ratio, natural_red_days,
            limit_up_days, pseudo_red_days, weighted_red_score, created_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON DUPLICATE KEY UPDATE
            latest_close=VALUES(latest_close),
            latest_pct_chg=VALUES(latest_pct_chg),
            consecutive_red_days=VALUES(consecutive_red_days),
            red_days_in_period=VALUES(red_days_in_period),
            period_days=VALUES(period_days),
            period_change_pct=VALUES(period_change_pct),
            volume=VALUES(volume),
            volume_ma5=VALUES(volume_ma5),
            volume_ratio=VALUES(volume_ratio),
            natural_red_days=VALUES(natural_red_days),
            limit_up_days=VALUES(limit_up_days),
            pseudo_red_days=VALUES(pseudo_red_days),
            weighted_red_score=VALUES(weighted_red_score),
            created_at=VALUES(created_at)
    """
    while True:
        cur.execute(
            "SELECT * FROM `kline_stats` WHERE id > %s ORDER BY id ASC LIMIT %s",
            (last_id, PAGE_SIZE),
        )
        rows = cur.fetchall()
        if not rows:
            break
        payload = []
        for r in rows:
            last_id = max(last_id, int(r["id"]))
            iid = lookup_iid(cache, r.get("ts_code") or r.get("code"))
            d = iso_date(r.get("date"))
            if not iid or not d:
                skipped += 1
                continue
            payload.append((
                iid, d, r.get("latest_close"), r.get("latest_pct_chg"),
                r.get("consecutive_red_days") or 0, r.get("red_days_in_period") or 0,
                r.get("period_days") or 30, r.get("period_change_pct") or 0,
                r.get("volume"), r.get("volume_ma5"), r.get("volume_ratio"),
                r.get("natural_red_days") or 0, r.get("limit_up_days") or 0,
                r.get("pseudo_red_days") or 0, r.get("weighted_red_score") or 0,
                created_dt(r.get("created_at")),
            ))
        upserted += flush_upsert(cur, conn, sql, payload)
        write_progress(f"  kline_stats page last_id={last_id} upserted={upserted} skipped={skipped}")
    new_n = count_table(cur, "`market_kline_stats`")
    return {"old": old_n, "upserted": upserted, "skipped": skipped, "new": new_n}


def migrate_hk(cur, conn, cache: dict[str, int]) -> dict:
    if not table_exists(cur, DB_NAME, "hk_kline_stats"):
        return {"old": 0, "upserted": 0, "skipped": 0}
    old_n = count_table(cur, "`hk_kline_stats`")
    upserted = 0
    skipped = 0
    last_id = 0
    sql = """
        INSERT INTO `market_hk_kline_stats` (
            instrument_id, trade_date, latest_close, latest_pct_chg,
            consecutive_red_days, red_days_in_period, period_days,
            period_change_pct, created_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON DUPLICATE KEY UPDATE
            latest_close=VALUES(latest_close),
            latest_pct_chg=VALUES(latest_pct_chg),
            consecutive_red_days=VALUES(consecutive_red_days),
            red_days_in_period=VALUES(red_days_in_period),
            period_days=VALUES(period_days),
            period_change_pct=VALUES(period_change_pct),
            created_at=VALUES(created_at)
    """
    while True:
        cur.execute(
            "SELECT * FROM `hk_kline_stats` WHERE id > %s ORDER BY id ASC LIMIT %s",
            (last_id, PAGE_SIZE),
        )
        rows = cur.fetchall()
        if not rows:
            break
        payload = []
        for r in rows:
            last_id = max(last_id, int(r["id"]))
            iid = lookup_iid(cache, r.get("ts_code") or r.get("code"), "HK")
            d = iso_date(r.get("date"))
            if not iid or not d:
                skipped += 1
                continue
            payload.append((
                iid, d, r.get("latest_close"), r.get("latest_pct_chg"),
                r.get("consecutive_red_days") or 0, r.get("red_days_in_period") or 0,
                r.get("period_days") or 30, r.get("period_change_pct") or 0,
                created_dt(r.get("created_at")),
            ))
        upserted += flush_upsert(cur, conn, sql, payload)
        write_progress(f"  hk_kline_stats page last_id={last_id} upserted={upserted} skipped={skipped}")
    new_n = count_table(cur, "`market_hk_kline_stats`")
    return {"old": old_n, "upserted": upserted, "skipped": skipped, "new": new_n}


def verify(cur) -> dict:
    out = {}
    for old_t, new_t in (("kline_stats", "market.kline_stats"), ("hk_kline_stats", "market.hk_kline_stats")):
        schema, table = new_t.split(".", 1)
        old_n = count_table(cur, f"`{old_t}`") if table_exists(cur, DB_NAME, old_t) else 0
        new_n = count_table(cur, f"`{schema}_{table}`") if table_exists(cur, DB_NAME, f"{schema}_{table}") else 0
        old_max = new_max = None
        if old_n:
            cur.execute(f"SELECT MAX(date) AS d FROM `{old_t}`")
            old_max = str((cur.fetchone() or {}).get("d") or "")
        if new_n:
            cur.execute(f"SELECT MAX(trade_date) AS d FROM `{schema}_{table}`")
            new_max = str((cur.fetchone() or {}).get("d") or "")
        out[old_t] = {"old": old_n, "new": new_n, "old_max": old_max, "new_max": new_max}
        log(f"  verify {old_t}: old={old_n} new={new_n} old_max={old_max} new_max={new_max}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="迁移 kline_stats / hk_kline_stats 到 market.*")
    ap.add_argument("--precheck", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--tables", default="all")
    args = ap.parse_args()
    tables = parse_tables_arg(args.tables)

    conn = connect()
    try:
        cur = conn.cursor()
        if args.precheck:
            print_precheck(cur)
            return 0
        if args.verify_only:
            verify(cur)
            return 0

        write_progress("== apply schema ==")
        exec_schema_sql(cur)
        conn.commit()
        write_progress("== load instruments ==")
        cache = load_symbol_ids(cur)
        write_progress(f"  instruments cache size={len(cache)}")

        results = {}
        if "kline_stats" in tables:
            write_progress("== migrate kline_stats ==")
            results["kline_stats"] = migrate_a_share(cur, conn, cache)
            write_progress(f"  result {results['kline_stats']}")
        if "hk_kline_stats" in tables:
            write_progress("== migrate hk_kline_stats ==")
            results["hk_kline_stats"] = migrate_hk(cur, conn, cache)
            write_progress(f"  result {results['hk_kline_stats']}")

        write_progress("== verify ==")
        results["verify"] = verify(cur)
        write_progress(f"DONE {results}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
