#!/usr/bin/env python3
"""Idempotent CNH-proxy backfill for metal_import_spread.

UPDATE only rows whose FX/cost fields are NULL and that already have
domestic + foreign prices. Aligns gold_factors/data/raw/usdcnh.csv bid_close
on the same valuation_date. Sets fx_pair=USDCNH and quality_flags
cnh_proxy_for_cny. Never overwrites non-NULL usdcny/cost/profit/profit_rate,
never INSERT/DELETE/DROP, never writes gold_factors or myfund.
Forward collector stays Tencent USDCNY (missing days remain NULL).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.metals_store import (
    connect,
    digest,
    load_usdcnh_map,
    spread_cnh_patch,
)

LOG = logging.getLogger("spread_cnh_backfill")
DEFAULT_CSV = ROOT / "gold_factors/data/raw/usdcnh.csv"
FILLED_SQL = (
    "usdcny IS NOT NULL OR cost IS NOT NULL "
    "OR profit IS NOT NULL OR profit_rate IS NOT NULL"
)
ELIGIBLE_SQL = (
    "usdcny IS NULL AND cost IS NULL AND profit IS NULL AND profit_rate IS NULL "
    "AND foreign_usd_oz IS NOT NULL AND domestic_price IS NOT NULL"
)
UPDATE_SQL = (
    "UPDATE metal_import_spread SET "
    "usdcny=IF(usdcny IS NULL,%s,usdcny),"
    "cost=IF(cost IS NULL,%s,cost),"
    "profit=IF(profit IS NULL,%s,profit),"
    "profit_rate=IF(profit_rate IS NULL,%s,profit_rate),"
    "fx_pair='USDCNH',"
    "quality_flags=%s "
    "WHERE source=%s AND valuation_date=%s AND metal=%s AND benchmark=%s "
    "AND usdcny IS NULL AND cost IS NULL AND profit IS NULL "
    "AND profit_rate IS NULL AND foreign_usd_oz IS NOT NULL "
    "AND domestic_price IS NOT NULL"
)


def as_plain(row):
    return {key: row[key] for key in row}


def fingerprint_filled(rows):
    return digest(
        [
            (
                r["metal"],
                str(r["valuation_date"]),
                r["benchmark"],
                str(r["usdcny"]),
                str(r["cost"]),
                str(r["profit"]),
                str(r["profit_rate"]),
                r["fx_pair"],
                str(r["quality_flags"]),
                r["raw_hash"],
                str(r["observed_at"]),
            )
            for r in rows
        ]
    )


def snapshot(conn):
    coverage = conn.execute(
        "SELECT metal,COUNT(*) AS n,"
        "SUM(usdcny IS NOT NULL) AS usdcny_nn,"
        "SUM(cost IS NOT NULL) AS cost_nn,"
        "SUM(fx_pair='USDCNY') AS pair_cny,"
        "SUM(fx_pair='USDCNH') AS pair_cnh,"
        "MIN(valuation_date) AS first_date,MAX(valuation_date) AS last_date "
        "FROM metal_import_spread GROUP BY metal ORDER BY metal"
    ).fetchall()
    filled = conn.execute(
        "SELECT source,valuation_date,metal,benchmark,usdcny,cost,profit,"
        "profit_rate,fx_pair,quality_flags,raw_hash,observed_at,"
        "foreign_usd_oz,domestic_price "
        f"FROM metal_import_spread WHERE {FILLED_SQL} "
        "ORDER BY metal,valuation_date,benchmark"
    ).fetchall()
    eligible = conn.execute(
        "SELECT source,valuation_date,metal,benchmark,domestic_price,"
        "foreign_usd_oz,usdcny,cost,profit,profit_rate,fx_pair,quality_flags "
        f"FROM metal_import_spread WHERE {ELIGIBLE_SQL} "
        "ORDER BY metal,valuation_date"
    ).fetchall()
    return {
        "coverage": [as_plain(r) for r in coverage],
        "filled_count": len(filled),
        "filled_fingerprint": fingerprint_filled(filled),
        "filled_rows": [as_plain(r) for r in filled],
        "eligible_count": len(eligible),
        "eligible_rows": [as_plain(r) for r in eligible],
    }


def apply_patches(conn, patches):
    changed = 0
    for patch in patches:
        result = conn.execute(
            UPDATE_SQL,
            (
                patch["usdcny"],
                patch["cost"],
                patch["profit"],
                patch["profit_rate"],
                patch["quality_flags"],
                patch["source"],
                patch["valuation_date"],
                patch["metal"],
                patch["benchmark"],
            ),
        )
        changed += result.rowcount
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    if not args.csv.is_file():
        raise SystemExit(f"CNH csv missing: {args.csv}")

    rates = load_usdcnh_map(args.csv)
    conn = connect()
    try:
        before = snapshot(conn)
        planned = []
        skip_no_cnh = Counter()
        skip_ineligible = 0
        for row in before["eligible_rows"]:
            day = str(row["valuation_date"])
            patch = spread_cnh_patch(row, rates.get(day))
            if patch is None:
                if rates.get(day) is None:
                    skip_no_cnh[row["metal"]] += 1
                else:
                    skip_ineligible += 1
                continue
            planned.append(
                {
                    **patch,
                    **{
                        k: row[k]
                        for k in (
                            "source",
                            "valuation_date",
                            "metal",
                            "benchmark",
                        )
                    },
                }
            )
        per_metal = Counter(p["metal"] for p in planned)
        affected = 0
        if args.dry_run:
            after = before
        else:
            affected = apply_patches(conn, planned)
            conn.commit()
            after = snapshot(conn)
        prior_keys = {
            (r["metal"], str(r["valuation_date"]), r["benchmark"])
            for r in before["filled_rows"]
        }
        after_by_key = {
            (r["metal"], str(r["valuation_date"]), r["benchmark"]): r
            for r in after["filled_rows"]
        }
        overwritten = []
        for key in prior_keys:
            old = next(
                r
                for r in before["filled_rows"]
                if (r["metal"], str(r["valuation_date"]), r["benchmark"]) == key
            )
            new = after_by_key.get(key)
            if new is None:
                overwritten.append({"key": key, "reason": "missing_after"})
                continue
            for field in (
                "usdcny",
                "cost",
                "profit",
                "profit_rate",
                "fx_pair",
                "quality_flags",
                "raw_hash",
                "observed_at",
            ):
                if str(old[field]) != str(new[field]):
                    overwritten.append({"key": key, "field": field})
                    break
        prior_after_fp = fingerprint_filled(
            [after_by_key[k] for k in sorted(prior_keys) if k in after_by_key]
        )
        result = {
            "csv": str(args.csv),
            "cnh_days": len(rates),
            "dry_run": args.dry_run,
            "planned_rows": len(planned),
            "planned_per_metal": dict(per_metal),
            "affected_rows": affected,
            "skip_no_same_day_cnh": dict(skip_no_cnh),
            "skip_ineligible": skip_ineligible,
            "before": {
                "coverage": before["coverage"],
                "filled_count": before["filled_count"],
                "filled_fingerprint": before["filled_fingerprint"],
                "eligible_count": before["eligible_count"],
            },
            "after": {
                "coverage": after["coverage"],
                "filled_count": after["filled_count"],
                "filled_fingerprint": after["filled_fingerprint"],
                "eligible_count": after["eligible_count"],
            },
            "existing_filled_unchanged": before["filled_fingerprint"] == prior_after_fp,
            "overwritten_existing": overwritten,
        }
        print(json.dumps(result, ensure_ascii=False, default=str, indent=2))
        if overwritten and not args.dry_run:
            raise SystemExit("existing non-NULL metal_import_spread rows were modified")
        return 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
