#!/usr/bin/env python3
"""One-shot local migration: SW sector + ETF daily → canonical market_* tables.

Pure local INSERT...SELECT; never calls Tushare.  Batches ≤50k rows with
idempotent LEFT JOIN missing-key gates and post-commit COUNT verification.
Default invocation is read-only precheck. Writes require --apply --confirm MIGRATE.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db_connection import get_connection  # noqa: E402

BATCH_SIZE = 50_000
SW_SOURCE = "legacy_mirror_sw_sector_daily"
ETF_SOURCE = "legacy_etf_daily"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _one(cur, sql: str, params=()) -> tuple:
    cur.execute(sql, params if params else ())
    row = cur.fetchone()
    if isinstance(row, dict):
        return tuple(row.values())
    return row


def precheck(cur) -> dict:
    out: dict = {}
    out["mirror_sw_rows"], out["mirror_sw_codes"], out["sw_min"], out["sw_max"] = _one(
        cur,
        "SELECT COUNT(*), COUNT(DISTINCT ts_code), MIN(trade_date), MAX(trade_date) "
        "FROM mirror_sw_sector_daily",
    )
    out["etf_rows"], out["etf_codes"], out["etf_min"], out["etf_max"] = _one(
        cur,
        "SELECT COUNT(*), COUNT(DISTINCT ts_code), MIN(trade_date), MAX(trade_date) "
        "FROM etf_daily",
    )
    out["core_sw"] = _one(
        cur,
        "SELECT COUNT(*) FROM core_instruments WHERE asset_type='SW_INDEX'",
    )[0]
    out["core_etf"] = _one(
        cur,
        "SELECT COUNT(*) FROM core_instruments WHERE asset_type IN ('ETF','LOF','REIT')",
    )[0]
    out["kline_before"] = _one(cur, "SELECT COUNT(*) FROM market_daily_kline")[0]
    out["basic_before"] = _one(cur, "SELECT COUNT(*) FROM market_daily_basic")[0]
    (out["sw_kline_gap"],) = _one(
        cur,
        """
        SELECT COUNT(*) FROM mirror_sw_sector_daily m
        JOIN core_instruments ci ON ci.symbol=m.ts_code AND ci.asset_type='SW_INDEX'
        LEFT JOIN market_daily_kline k
          ON k.instrument_id=ci.id
         AND k.trade_date=STR_TO_DATE(m.trade_date,'%%Y%%m%%d')
        WHERE k.id IS NULL
        """,
    )
    (out["sw_basic_gap"],) = _one(
        cur,
        """
        SELECT COUNT(*) FROM mirror_sw_sector_daily m
        JOIN core_instruments ci ON ci.symbol=m.ts_code AND ci.asset_type='SW_INDEX'
        LEFT JOIN market_daily_basic b
          ON b.instrument_id=ci.id
         AND b.trade_date=STR_TO_DATE(m.trade_date,'%%Y%%m%%d')
        WHERE b.id IS NULL
          AND (m.pe IS NOT NULL OR m.pb IS NOT NULL
               OR m.total_mv IS NOT NULL OR m.float_mv IS NOT NULL OR m.close IS NOT NULL)
        """,
    )
    (out["etf_kline_gap"],) = _one(
        cur,
        """
        SELECT COUNT(*) FROM etf_daily e
        JOIN core_instruments ci
          ON ci.symbol=e.ts_code AND ci.asset_type IN ('ETF','LOF','REIT')
        LEFT JOIN market_daily_kline k
          ON k.instrument_id=ci.id
         AND k.trade_date=STR_TO_DATE(e.trade_date,'%%Y%%m%%d')
        WHERE k.id IS NULL
        """,
    )
    (out["etf_unmapped_codes"],) = _one(
        cur,
        """
        SELECT COUNT(DISTINCT e.ts_code) FROM etf_daily e
        LEFT JOIN core_instruments ci
          ON ci.symbol=e.ts_code AND ci.asset_type IN ('ETF','LOF','REIT')
        WHERE ci.id IS NULL
        """,
    )
    return out


def insert_sw_instruments(cur, ingest_run_id: str, fetched_at: str) -> int:
    (expected,) = _one(
        cur,
        """
        SELECT COUNT(DISTINCT ts_code) FROM mirror_sw_sector_daily m
        LEFT JOIN core_instruments ci ON ci.symbol=m.ts_code
        WHERE ci.id IS NULL
        """,
    )
    cur.execute(
        """
        INSERT INTO core_instruments
          (symbol, code, market, exchange, name, list_status, list_date,
           currency, is_index, asset_type, instrument_type, governance_flag,
           source_priority)
        SELECT
          agg.ts_code,
          SUBSTRING_INDEX(agg.ts_code,'.',1),
          'SI','SW',agg.name,'L',
          STR_TO_DATE(agg.first_trade_date,'%%Y%%m%%d'),
          'CNY',1,'SW_INDEX','index','active',1
        FROM (
          SELECT ts_code,
                 MAX(name) AS name,
                 MIN(trade_date) AS first_trade_date
          FROM mirror_sw_sector_daily
          GROUP BY ts_code
        ) agg
        LEFT JOIN core_instruments ci ON ci.symbol=agg.ts_code
        WHERE ci.id IS NULL
        ORDER BY agg.ts_code
        """,
        (),
    )
    affected = cur.rowcount
    if affected != expected:
        raise RuntimeError(f"SW core insert gate fail: expected={expected} affected={affected}")
    return affected


def _migrate_sw_kline_batch(cur, ingest_run_id: str, fetched_at: str, limit: int) -> int:
    cur.execute(
        """
        INSERT INTO market_daily_kline (
          instrument_id, trade_date, open, high, low, close, pre_close,
          `change`, pct_chg, vol, amount, vwap, cached_at,
          source, fetched_at, ingest_run_id, raw_hash, quality_status
        )
        SELECT
          ci.id,
          STR_TO_DATE(m.trade_date,'%%Y%%m%%d'),
          m.open, m.high, m.low, m.close, NULL,
          m.`change`, m.pct_change, m.vol, m.amount, NULL, m.cached_at,
          %s, %s, %s,
          UNHEX(SHA2(CAST(JSON_ARRAY(
            m.ts_code, m.trade_date, m.open, m.high, m.low, m.close,
            m.`change`, m.pct_change, m.vol, m.amount
          ) AS CHAR),256)),
          'VERIFIED'
        FROM mirror_sw_sector_daily m
        JOIN core_instruments ci
          ON ci.symbol=m.ts_code AND ci.asset_type='SW_INDEX'
        LEFT JOIN market_daily_kline k
          ON k.instrument_id=ci.id
         AND k.trade_date=STR_TO_DATE(m.trade_date,'%%Y%%m%%d')
        WHERE k.id IS NULL
        ORDER BY m.trade_date, m.ts_code
        LIMIT %s
        """,
        (SW_SOURCE, fetched_at, ingest_run_id, limit),
    )
    return cur.rowcount


def _migrate_sw_basic_batch(cur, ingest_run_id: str, fetched_at: str, limit: int) -> int:
    cur.execute(
        """
        INSERT INTO market_daily_basic (
          instrument_id, trade_date, close, pe, pe_ttm, pb, ps, ps_ttm,
          dv_ratio, dv_ttm, total_share, float_share, free_share,
          total_mv, circ_mv, turnover_rate, turnover_rate_f, volume_ratio,
          source, fetched_at, ingest_run_id, raw_hash, quality_status
        )
        SELECT
          ci.id,
          STR_TO_DATE(m.trade_date,'%%Y%%m%%d'),
          m.close, m.pe, NULL, m.pb, NULL, NULL,
          NULL, NULL, NULL, NULL, NULL,
          m.total_mv, m.float_mv, NULL, NULL, NULL,
          %s, %s, %s,
          UNHEX(SHA2(CAST(JSON_ARRAY(
            m.ts_code, m.trade_date, m.close, m.pe, m.pb, m.float_mv, m.total_mv
          ) AS CHAR),256)),
          'VERIFIED'
        FROM mirror_sw_sector_daily m
        JOIN core_instruments ci
          ON ci.symbol=m.ts_code AND ci.asset_type='SW_INDEX'
        LEFT JOIN market_daily_basic b
          ON b.instrument_id=ci.id
         AND b.trade_date=STR_TO_DATE(m.trade_date,'%%Y%%m%%d')
        WHERE b.id IS NULL
          AND (m.pe IS NOT NULL OR m.pb IS NOT NULL
               OR m.total_mv IS NOT NULL OR m.float_mv IS NOT NULL OR m.close IS NOT NULL)
        ORDER BY m.trade_date, m.ts_code
        LIMIT %s
        """,
        (SW_SOURCE, fetched_at, ingest_run_id, limit),
    )
    return cur.rowcount


def _migrate_etf_kline_batch(cur, ingest_run_id: str, fetched_at: str, limit: int) -> int:
    cur.execute(
        """
        INSERT INTO market_daily_kline (
          instrument_id, trade_date, open, high, low, close, pre_close,
          `change`, pct_chg, vol, amount, vwap, cached_at,
          source, fetched_at, ingest_run_id, raw_hash, quality_status
        )
        SELECT
          ci.id,
          STR_TO_DATE(e.trade_date,'%%Y%%m%%d'),
          e.open, e.high, e.low, e.close, e.pre_close,
          e.`change`, e.pct_chg, e.vol, e.amount, NULL, e.cached_at,
          %s, %s, %s,
          UNHEX(SHA2(CAST(JSON_ARRAY(
            e.ts_code, e.trade_date, e.open, e.high, e.low, e.close,
            e.pre_close, e.`change`, e.pct_chg, e.vol, e.amount
          ) AS CHAR),256)),
          'VERIFIED'
        FROM etf_daily e
        JOIN core_instruments ci
          ON ci.symbol=e.ts_code AND ci.asset_type IN ('ETF','LOF','REIT')
        LEFT JOIN market_daily_kline k
          ON k.instrument_id=ci.id
         AND k.trade_date=STR_TO_DATE(e.trade_date,'%%Y%%m%%d')
        WHERE k.id IS NULL
        ORDER BY e.trade_date, e.ts_code
        LIMIT %s
        """,
        (ETF_SOURCE, fetched_at, ingest_run_id, limit),
    )
    return cur.rowcount


def migrate(conn, *, dry_run: bool = False) -> dict:
    ingest_run_id = str(uuid.uuid4())
    fetched_at = _now()
    cur = conn.cursor()
    before = precheck(cur)
    stats = {"before": before, "ingest_run_id": ingest_run_id, "fetched_at": fetched_at}

    sw_core = insert_sw_instruments(cur, ingest_run_id, fetched_at)
    stats["sw_core_inserted"] = sw_core

    sw_kline_total = 0
    while True:
        n = _migrate_sw_kline_batch(cur, ingest_run_id, fetched_at, BATCH_SIZE)
        sw_kline_total += n
        if n < BATCH_SIZE:
            break
    stats["sw_kline_migrated"] = sw_kline_total

    sw_basic_total = 0
    while True:
        n = _migrate_sw_basic_batch(cur, ingest_run_id, fetched_at, BATCH_SIZE)
        sw_basic_total += n
        if n < BATCH_SIZE:
            break
    stats["sw_basic_migrated"] = sw_basic_total

    etf_kline_total = 0
    while True:
        n = _migrate_etf_kline_batch(cur, ingest_run_id, fetched_at, BATCH_SIZE)
        etf_kline_total += n
        if n < BATCH_SIZE:
            break
    stats["etf_kline_migrated"] = etf_kline_total

    after = precheck(cur)
    stats["after"] = after

    # post gates (only for rows that had instruments before/after core insert)
    if after["sw_kline_gap"] != 0:
        raise RuntimeError(f"SW kline gap remaining: {after['sw_kline_gap']}")
    if after["sw_basic_gap"] != 0:
        raise RuntimeError(f"SW basic gap remaining: {after['sw_basic_gap']}")
    if after["etf_kline_gap"] != 0:
        raise RuntimeError(f"ETF kline gap remaining: {after['etf_kline_gap']}")

    if dry_run:
        conn.rollback()
        stats["committed"] = False
    else:
        conn.commit()
        stats["committed"] = True
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--precheck", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", choices=("MIGRATE",))
    parser.add_argument("--evidence-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.apply and args.confirm != "MIGRATE":
        parser.error("--apply requires --confirm MIGRATE")

    conn = get_connection()
    try:
        cur = conn.cursor()
        if args.precheck or (not args.apply and not args.dry_run):
            print(json.dumps(precheck(cur), indent=2, default=str))
            return 0
        stats = migrate(conn, dry_run=not args.apply)
        print(json.dumps(stats, indent=2, default=str))
        if args.evidence_dir:
            args.evidence_dir.mkdir(parents=True, exist_ok=True)
            (args.evidence_dir / "migration_result.json").write_text(
                json.dumps(stats, indent=2, default=str), encoding="utf-8"
            )
        return 0
    except Exception as exc:
        conn.rollback()
        print(f"MIGRATION FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
