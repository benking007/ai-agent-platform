#!/usr/bin/env python3
"""SELECT-only metadata/data audit using the existing production EnvironmentFile.

Run after sourcing /etc/fin-data-prod.env. Explicit READ ONLY transaction,
no ensure/init/upsert calls; no credentials printed or saved.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("spot", "etf"), default="spot")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from core.db_config import require_mysql_production
    from core.db_connection import get_connection

    require_mysql_production("probe_metals_db (read only)")
    queries = (
        {
            "snapshots": "SELECT trade_date,xau_usd,xag_usd,source,collected_at FROM gold_pm_daily_snapshot WHERE xag_usd IS NOT NULL ORDER BY trade_date DESC LIMIT 5",
            "cny": "SELECT obs_date,value,unit,source,collected_at FROM cn_macro_monthly WHERE indicator='usdcny' ORDER BY obs_date DESC LIMIT 30",
        }
        if args.scope == "spot"
        else {
            "coverage": "SELECT product,COUNT(*) AS n,MIN(trade_date) AS first_date,MAX(trade_date) AS last_date FROM gold_etf_holdings_history GROUP BY product",
            "gld": "SELECT * FROM gold_etf_holdings_history WHERE product='GLD' ORDER BY trade_date DESC LIMIT 5",
            "slv": "SELECT * FROM gold_etf_holdings_history WHERE product='SLV' ORDER BY trade_date DESC LIMIT 5",
        }
    )
    output = {"fetched_at": datetime.now(timezone.utc).isoformat(), "queries": {}}
    connection = get_connection(adapt_sql=False, read_timeout=30)
    try:
        connection.execute("START TRANSACTION READ ONLY")
        for key, sql in queries.items():
            rows = [dict(r) for r in connection.execute(sql).fetchall()]
            output["queries"][key] = {"sql": sql, "count": len(rows), "rows": rows}
            print(key, len(rows))
    finally:
        connection.rollback()
        connection.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(output, default=str, ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
