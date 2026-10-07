#!/usr/bin/env python3
"""把 NDX 宽度补到最近可核实交易日。

NDX 宽度缓存过期后，cron 会在时间预算内增量重算：优先 mirror_us_daily，
成员缓存里仍新鲜的成分跳过，Yahoo 只补缺口。本脚本用于一次性补到最近交易日。

用法（在 services/fin_data 目录）：

  python3 -u scripts/backfill_ndx_breadth.py --dry-run
  python3 -u scripts/backfill_ndx_breadth.py
  python3 -u scripts/backfill_ndx_breadth.py --budget-sec 240

--dry-run 只打印将写入的日期、样本和宽度，不写 us_breadth_snapshots / us_breadth_members。
样本不足或日期无法核实时退出码为 1，不会把旧宽度当成成功。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 NDX 宽度补到最近可核实交易日")
    parser.add_argument("--dry-run", action="store_true", help="只计算并打印，不写库")
    parser.add_argument(
        "--budget-sec",
        type=float,
        default=None,
        help="Yahoo 补洞的总时间预算（秒）。默认使用温度任务的补跑预算",
    )
    args = parser.parse_args(argv)

    from composite_routes.us_temperature import refresh_ndx_breadth

    result = asyncio.run(refresh_ndx_breadth(dry_run=args.dry_run, budget_sec=args.budget_sec))
    print(json.dumps(result, ensure_ascii=False, default=str), flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
