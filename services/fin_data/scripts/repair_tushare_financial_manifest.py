#!/usr/bin/env python3
"""Hash-guarded, key-exact repair for a financial backfill manifest."""

from __future__ import annotations

import argparse
import json

from core.db_config import require_mysql_production
from sync.tushare_financial_backfill import repair_from_manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--run-id")
    parser.add_argument("--shard-id", action="append", dest="shard_ids")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", choices=("REPAIR",))
    args = parser.parse_args()
    require_mysql_production("scripts.repair_tushare_financial_manifest")
    report = repair_from_manifest(
        args.manifest,
        run_id=args.run_id,
        shard_ids=args.shard_ids,
        apply=args.apply,
        confirm=args.confirm,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["safe_to_apply"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
