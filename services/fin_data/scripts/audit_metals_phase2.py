#!/usr/bin/env python3
"""Read-only production acceptance report for metals phase 2."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.metals_store import TABLE_KEYS, connect, utcnow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = {"observed_at_utc": utcnow(), "tables": {}}
    conn = connect()
    try:
        conn.execute("START TRANSACTION READ ONLY")
        for table in TABLE_KEYS:
            etf = table.startswith("global_")
            day = (
                "as_of"
                if etf
                else "valuation_date"
                if table == "metal_import_spread"
                else "trade_date"
            )
            group = "ticker" if etf else "metal"
            columns = conn.execute(
                "SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION",
                (table,),
            ).fetchall()
            keys = ",".join(f"`{k}` DESC" for k in TABLE_KEYS[table])
            result["tables"][table] = {
                "fields": len(columns),
                "columns": columns,
                "count": conn.execute(
                    f"SELECT COUNT(*) AS n FROM `{table}`"
                ).fetchone()["n"],
                "coverage": conn.execute(
                    f"SELECT source,`{group}`,COUNT(*) AS n,COUNT(DISTINCT `{day}`) AS dates,MIN(`{day}`) AS first_date,MAX(`{day}`) AS last_date FROM `{table}` GROUP BY source,`{group}`"
                ).fetchall(),
                "latest3": conn.execute(
                    f"SELECT * FROM `{table}` ORDER BY `{day}` DESC,{keys} LIMIT 3"
                ).fetchall(),
                "metadata_missing": conn.execute(
                    f"SELECT COUNT(*) AS n FROM `{table}` WHERE source IS NULL OR observed_at IS NULL OR quality_flags IS NULL OR raw_hash IS NULL"
                ).fetchone()["n"],
            }
        result["member_levels"] = conn.execute(
            "SELECT metal,aggregation_level,COUNT(*) AS n,COUNT(DISTINCT trade_date) AS dates FROM metal_member_position GROUP BY metal,aggregation_level"
        ).fetchall()
        result["warehouse_nonadditive"] = conn.execute(
            "SELECT metal,warehouse_name,COUNT(*) AS n FROM metal_warehouse_daily "
            "WHERE JSON_CONTAINS(quality_flags,'\"aggregate_do_not_sum_with_details\"') "
            "OR JSON_CONTAINS(quality_flags,'\"duplicate_alias_do_not_sum\"') "
            "GROUP BY metal,warehouse_name"
        ).fetchall()
        result["missing_member_dates"] = conn.execute(
            "SELECT d.metal,d.trade_date,d.contract_code FROM metal_futures_daily d LEFT JOIN metal_member_position p ON p.trade_date=d.trade_date AND p.contract_code=d.contract_code AND p.aggregation_level='contract' WHERE p.contract_code IS NULL ORDER BY d.trade_date,d.metal"
        ).fetchall()
        result["missing_warehouse_dates"] = conn.execute(
            "SELECT d.metal,d.trade_date FROM metal_futures_daily d LEFT JOIN metal_warehouse_daily w ON w.trade_date=d.trade_date AND w.metal=d.metal WHERE d.metal IN ('AU','AG') AND w.metal IS NULL ORDER BY d.trade_date,d.metal"
        ).fetchall()
        result["missing_mapping"] = conn.execute(
            "SELECT COUNT(*) AS n FROM metal_futures_daily WHERE contract_code IS NULL"
        ).fetchone()["n"]
        result["flow_coverage"] = conn.execute(
            "SELECT ticker,method,COUNT(*) AS n,SUM(flow_usd IS NOT NULL) AS computed,SUM(flow_usd IS NULL) AS unavailable FROM global_metal_etp_flow GROUP BY ticker,method ORDER BY ticker,method"
        ).fetchall()
        result["split_quarantine"] = conn.execute(
            "SELECT ticker,as_of,split_factor,flow_usd,quality_flags FROM global_metal_etp_flow WHERE JSON_CONTAINS(quality_flags,'\"split_suspected_unverified\"') ORDER BY ticker,as_of"
        ).fetchall()
        result["missing_gold_price_0904"] = conn.execute(
            "SELECT ticker,as_of,delta_tons,metal_price_usd_oz,flow_usd,quality_flags FROM global_metal_etp_flow WHERE ticker IN ('GLD','GLDM') AND as_of='2026-09-04' AND method='tonnage_price_proxy'"
        ).fetchall()
        result["legacy_slv_unchanged"] = conn.execute(
            "SELECT product,trade_date,tons,change_tons FROM gold_etf_holdings_history WHERE product='SLV' AND trade_date='2026-09-10'"
        ).fetchall()
        result["holdings_revisions"] = conn.execute(
            "SELECT ticker,revision,COUNT(*) AS n FROM global_metal_etp_holdings GROUP BY ticker,revision"
        ).fetchall()
    finally:
        conn.rollback()
        conn.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    print(json.dumps({t: v["count"] for t, v in result["tables"].items()}))


if __name__ == "__main__":
    main()
