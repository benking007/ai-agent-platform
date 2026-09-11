#!/usr/bin/env python3
"""读 gold_factors 数据 → 算 6 因子 → upsert gold_factor_daily → 打印摘要。

幂等：同日重跑覆盖。默认写截至主表最新日的全历史；--date 截到该日。
默认拒绝远程生产库；主代理可用 FIN_DATA_APPLY_PROD=1 放行。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

FIN_DATA = Path(__file__).resolve().parents[2]
if str(FIN_DATA) not in sys.path:
    sys.path.insert(0, str(FIN_DATA))


def _refuse_remote_prod() -> None:
    from core.db_config import DB_HOST, DB_NAME, DB_TYPE

    if DB_TYPE != "mysql":
        return
    host = (DB_HOST or "").strip().lower()
    name = (DB_NAME or "").strip().lower()
    local = host.startswith(("127.", "localhost", "::1"))
    test = "_test" in name or name.startswith("test_")
    if os.environ.get("FIN_DATA_APPLY_PROD") == "1":
        return
    if not local and not test:
        raise SystemExit(
            f"refuse: will not write {DB_NAME!r}@{DB_HOST}; "
            "use a local/test DB or FIN_DATA_APPLY_PROD=1"
        )


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--date", default=None, help="YYYYMMDD 或 YYYY-MM-DD，默认主表最新日"
    )
    parser.add_argument(
        "--latest-only",
        action="store_true",
        help="只 upsert 截至日当天 6 行（默认写入截至日的全历史）",
    )
    args = parser.parse_args()
    _refuse_remote_prod()

    from core.gold_factor_db import fetch_rows, init_table, upsert_rows
    from gold_factors.factor_core import (
        FACTOR_KEYS,
        compute_factor_history,
        compute_factors,
    )

    started = time.perf_counter()
    init_table()
    if args.latest_only:
        as_of, rows = compute_factors(args.date)
    else:
        as_of, rows = compute_factor_history(args.date)
    written = upsert_rows(rows)
    elapsed = time.perf_counter() - started
    latest = fetch_rows(as_of)
    by_key = {row["factor_key"]: row for row in latest}
    print(f"as_of={as_of} rows_upserted={written} elapsed_s={elapsed:.2f}")
    for key in FACTOR_KEYS:
        row = by_key.get(key) or {}
        print(
            f"{as_of}  {key:18}  {row.get('state') or '—':12}  "
            f"value={_fmt(row.get('value')):10}  "
            f"pct={_fmt(row.get('percentile')):8}  "
            f"{row.get('note') or ''}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
