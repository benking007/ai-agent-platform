#!/usr/bin/env python3
"""Backfill feeder/FOF holdings that iFund stock sync does not store.

Example:
    python3 scripts/backfill_feeder_holdings.py --codes 000216
    python3 scripts/backfill_feeder_holdings.py --codes 000216 --dry-run

Writes ``data/feeder_holdings.sqlite`` (or ``FEEDER_HOLDINGS_DB``). The fund
portfolio route reads that store before calling Eastmoney again. The daily
job is cron_store ``feeder_holdings_daily`` (``crawl/crawl_detail_gap_refresh.py
--job feeder``). No figures are invented: an empty upstream response is stored
as nothing.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from clients.eastmoney_feeder_holdings import (  # noqa: E402
    fetch_feeder_holdings,
    write_store,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codes", required=True, help="逗号分隔基金代码，如 000216")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写 sqlite")
    args = parser.parse_args()
    codes = [part.strip() for part in args.codes.split(",") if part.strip()]
    report = []
    for code in codes:
        try:
            rows = fetch_feeder_holdings(code)
        except Exception as exc:  # noqa: BLE001 - one code must not abort the batch
            report.append({"fund_code": code, "error": f"{type(exc).__name__}: {exc}", "count": 0})
            continue
        stored = 0 if args.dry_run or not rows else write_store(code, rows)
        report.append({
            "fund_code": code,
            "count": len(rows),
            "stored": stored,
            "items": [
                {
                    "symbol": row.get("symbol"),
                    "name": row.get("name"),
                    "ratio": row.get("ratio"),
                    "period": row.get("period"),
                    "weight_basis": row.get("weight_basis"),
                }
                for row in rows
            ],
        })
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if all(not item.get("error") for item in report) else 1


if __name__ == "__main__":
    raise SystemExit(main())
