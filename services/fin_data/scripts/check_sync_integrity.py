#!/usr/bin/env python3
"""Read-only Phase 2a daily key-set checker."""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from jobs.sync_integrity import check_many


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--datasets", default="a_daily,a_daily_basic,adj_factor")
    parser.add_argument("--market", default="A")
    parser.add_argument("--trade-date")
    parser.add_argument("--sample-limit", type=int, default=50)
    args = parser.parse_args()
    report = check_many(
        [value.strip() for value in args.datasets.split(",") if value.strip()],
        args.market,
        trade_date=args.trade_date,
        sample_limit=args.sample_limit,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 1 if report["status"] == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
