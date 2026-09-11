#!/usr/bin/env python3
"""Idempotent historical backfill for metal_warehouse_daily (AG/AU).

INSERT missing fut_wsr rows only. Existing primary keys are left untouched
(observed_at / quality_flags / raw_hash unchanged). Missing vols stay NULL.
Does not alter tables, daily timers, myfund, or gold_factors.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from clients.tushare_client_pool import call
from scripts.collect_metals import windows
from scripts.metals_store import build_warehouse_rows, connect, digest, insert_missing

LOG = logging.getLogger("warehouse_backfill")
SOURCE = "tushare.fut_wsr"
WSR_CAP = 1000


def fetch_wsr(metal, start, end):
    time.sleep(0.65)
    frame = call(
        "fut_wsr",
        ttl=0,
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
        symbol=metal,
        exchange="SHFE",
    )
    rows = json.loads(frame.to_json(orient="records", force_ascii=False))
    if len(rows) >= WSR_CAP:
        if start == end:
            raise ValueError(
                "Single-day response reached upstream cap; refusing truncation"
            )
        middle = start + (end - start) // 2
        return fetch_wsr(metal, start, middle) + fetch_wsr(
            metal, middle + timedelta(days=1), end
        )
    if any(not start <= date.fromisoformat(r["trade_date"]) <= end for r in rows):
        raise ValueError("Upstream ignored requested date bounds")
    return rows


def snapshot(conn, metals, first, last):
    placeholders = ",".join(["%s"] * len(metals))
    coverage = conn.execute(
        "SELECT metal,COUNT(*) AS n,COUNT(DISTINCT trade_date) AS dates,"
        "MIN(trade_date) AS first_date,MAX(trade_date) AS last_date "
        f"FROM metal_warehouse_daily WHERE metal IN ({placeholders}) "
        "GROUP BY metal ORDER BY metal",
        metals,
    ).fetchall()
    existing = conn.execute(
        "SELECT metal,trade_date,warehouse_id,raw_hash,observed_at,quality_flags,"
        "quantity,change_qty "
        f"FROM metal_warehouse_daily WHERE metal IN ({placeholders}) AND trade_date>=%s "
        "ORDER BY metal,trade_date,warehouse_id",
        (*metals, first),
    ).fetchall()
    sample = conn.execute(
        "SELECT source,trade_date,metal,warehouse_id,warehouse_name,quantity,"
        "change_qty,unit,quality_flags,raw_hash,observed_at "
        f"FROM metal_warehouse_daily WHERE metal IN ({placeholders}) AND trade_date>=%s "
        "ORDER BY metal,trade_date,warehouse_id LIMIT 8",
        (*metals, first),
    ).fetchall()
    bounded = conn.execute(
        "SELECT COUNT(*) AS n FROM metal_warehouse_daily "
        f"WHERE metal IN ({placeholders}) AND trade_date BETWEEN %s AND %s",
        (*metals, first, last),
    ).fetchone()["n"]
    return {
        "coverage": coverage,
        "existing_count": len(existing),
        "existing_fingerprint": digest(
            [
                (
                    r["metal"],
                    str(r["trade_date"]),
                    r["warehouse_id"],
                    r["raw_hash"],
                    str(r["observed_at"]),
                    str(r["quality_flags"]),
                    str(r["quantity"]),
                    str(r["change_qty"]),
                )
                for r in existing
            ]
        ),
        "sample": sample,
        "bounded_count": bounded,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2014, 5, 19))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2024, 8, 30))
    parser.add_argument("--metals", default="AG,AU")
    parser.add_argument("--window-days", type=int, default=14)
    parser.add_argument(
        "--existing-since",
        type=date.fromisoformat,
        default=date(2024, 9, 2),
        help="Fingerprint existing rows on/after this date (must stay unchanged)",
    )
    args = parser.parse_args()
    metals = [m.strip().upper() for m in args.metals.split(",") if m.strip()]
    if args.start > args.end or set(metals) - {"AG", "AU"}:
        parser.error("start<=end and metals must be AG/AU")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )

    conn = connect()
    try:
        before = snapshot(conn, metals, args.existing_since, date(2099, 12, 31))
    finally:
        conn.close()

    fetched = inserted = skipped_windows = 0
    per_metal = {
        m: {"fetched": 0, "inserted": 0, "first": None, "last": None} for m in metals
    }
    for start, end in windows(args.start, args.end, args.window_days):
        for metal in metals:
            raw = fetch_wsr(metal, start, end)
            rows = build_warehouse_rows(raw, metal)
            changed = insert_missing("metal_warehouse_daily", rows)
            fetched += len(rows)
            inserted += changed
            stats = per_metal[metal]
            stats["fetched"] += len(rows)
            stats["inserted"] += changed
            if rows:
                days = [r["trade_date"] for r in rows]
                stats["first"] = min(filter(None, [stats["first"], min(days)]))
                stats["last"] = max(filter(None, [stats["last"], max(days)]))
            if not rows:
                skipped_windows += 1
            LOG.info(
                "window=%s/%s metal=%s fetched=%s inserted=%s",
                start,
                end,
                metal,
                len(rows),
                changed,
            )

    conn = connect()
    try:
        after = snapshot(conn, metals, args.existing_since, date(2099, 12, 31))
        coverage = after["coverage"]
    finally:
        conn.close()

    result = {
        "start": args.start,
        "end": args.end,
        "metals": metals,
        "fetched_rows": fetched,
        "inserted_rows": inserted,
        "empty_windows": skipped_windows,
        "per_metal": per_metal,
        "existing_since": args.existing_since,
        "before_existing": before,
        "after_existing": after,
        "existing_fingerprint_unchanged": before["existing_fingerprint"]
        == after["existing_fingerprint"],
        "existing_sample_unchanged": before["sample"] == after["sample"],
        "coverage": coverage,
    }
    print(json.dumps(result, ensure_ascii=False, default=str, indent=2))
    if not result["existing_fingerprint_unchanged"]:
        raise SystemExit("existing metal_warehouse_daily rows were modified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
