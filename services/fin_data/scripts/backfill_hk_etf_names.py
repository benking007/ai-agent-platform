#!/usr/bin/env python3
"""补港股 ETF 主表名称。只 UPDATE 空的 name / name_en，不删除 core_instruments。

根因：港交所 List of Securities 的 Name of Securities 是英文短名，解析进
hk_etf_basic.enname / core_instruments.name_en。中文名只在本地 hk_basic
对得上 5 位代码时写入 name。hk_basic 是股票名单，不含这批 ETF，于是主表
name 为空。16:20 的股票任务不改 instrument_type=etf，不会把名称冲掉。

用法（在 services/fin_data 下，读当前 DB，不部署）::

    python3 scripts/backfill_hk_etf_names.py --dry-run
    python3 scripts/backfill_hk_etf_names.py --apply

再次 --apply 时计划为 0，已经写上的中文名或英文名保持不变。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_connection import get_connection  # noqa: E402
from core.hk_product_master import (  # noqa: E402
    apply_hk_etf_name_backfill,
    plan_hk_etf_name_backfill,
)


def _rows(cur, sql: str) -> list[dict]:
    cur.execute(sql)
    return [dict(row) for row in cur.fetchall()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只 UPDATE 补港股 ETF 主表名称")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="只打印计划，不写库")
    mode.add_argument("--apply", action="store_true", help="UPDATE 空名称，不删除")
    args = parser.parse_args(argv)

    conn = get_connection()
    try:
        cur = conn.cursor()
        core_rows = _rows(
            cur,
            "SELECT `id`,`symbol`,`code`,`market`,`name`,`name_en`,`instrument_type` "
            "FROM `core_instruments` WHERE `market`='HK' "
            "AND LOWER(TRIM(COALESCE(`instrument_type`,'')))='etf'",
        )
        mirror_rows = _rows(
            cur,
            "SELECT `ts_code`,`symbol`,`name`,`enname` FROM `hk_etf_basic`",
        )
        plan = plan_hk_etf_name_backfill(core_rows, mirror_rows)
        summary = apply_hk_etf_name_backfill(
            cur, conn, plan, apply=bool(args.apply)
        )
    finally:
        conn.close()

    sample = [
        {"id": item["id"], "symbol": item["symbol"], "fields": item["fields"]}
        for item in plan["updates"][:10]
    ]
    payload = {
        "core_etf": len(core_rows),
        "mirror_rows": len(mirror_rows),
        "planned": summary["planned"],
        "updated": summary["updated"],
        "skipped_filled": plan["skipped_filled"],
        "skipped_no_source": plan["skipped_no_source"],
        "deleted": summary["deleted"],
        "dry_run": summary["dry_run"],
        "sample": sample,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
