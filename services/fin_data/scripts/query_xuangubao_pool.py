#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
选股通全（选股宝池子）命令行查询。

用法：
  python3 query_xuangubao_pool.py dates
  python3 query_xuangubao_pool.py list 2026-03-11 [pool_name]
  python3 query_xuangubao_pool.py search 关键词 [--limit N]
"""

import argparse
import json
import sys

from core.db import (
    list_xuangubao_pool_by_date,
    list_xuangubao_pool_dates,
    search_xuangubao_pool,
)

POOL_LABELS = {
    "limit_up": "涨停",
    "limit_up_broken": "炸板",
    "yesterday_limit_up": "昨涨停",
    "super_stock": "强势股",
    "limit_down": "跌停",
    "new_stock": "新股",
    "nearly_new": "次新",
}


def cmd_dates() -> int:
    dates = list_xuangubao_pool_dates()
    if not dates:
        print("暂无数据日期")
        return 0
    for d in dates:
        print(d)
    return 0


def cmd_list(date_str: str, pool_name: str | None) -> int:
    out = list_xuangubao_pool_by_date(date_str, pool_name=pool_name)
    if isinstance(out, list):
        if not out:
            print(f"{date_str}" + (f" {POOL_LABELS.get(pool_name, pool_name)}" if pool_name else "") + " 无数据")
            return 0
        label = POOL_LABELS.get(pool_name, pool_name or "全部")
        print(f"# {date_str} {label} 共 {len(out)} 只")
        for r in out:
            pct = r.get("change_percent")
            pct_str = f"{(pct * 100):.2f}%" if pct is not None else ""
            print(f"  {r.get('symbol', '')} {r.get('stock_chi_name', '')} 价{r.get('price')} 涨跌{pct_str} 连板{r.get('limit_up_days')} {r.get('surge_reason', '')[:60]}")
        return 0
    if isinstance(out, dict) and "pools" in out:
        pools = out["pools"]
        total = sum(len(v) for v in pools.values())
        print(f"# {out.get('date', date_str)} 共 7 池 {total} 只")
        for pn, rows in pools.items():
            label = POOL_LABELS.get(pn, pn)
            print(f"\n## {label} ({len(rows)} 只)")
            for r in rows[:15]:
                pct = r.get("change_percent")
                pct_str = f"{(pct * 100):.2f}%" if pct is not None else ""
                print(f"  {r.get('symbol', '')} {r.get('stock_chi_name', '')} {pct_str} {r.get('surge_reason', '')[:50]}")
            if len(rows) > 15:
                print(f"  ... 等 {len(rows) - 15} 只")
        return 0
    print("无数据", file=sys.stderr)
    return 1


def cmd_search(keyword: str, limit: int) -> int:
    rows = search_xuangubao_pool(keyword, limit=limit)
    if not rows:
        print("无匹配")
        return 0
    print(f"# 检索「{keyword}」共 {len(rows)} 条")
    for r in rows:
        pct = r.get("change_percent")
        pct_str = f"{(pct * 100):.2f}%" if pct is not None else ""
        print(f"  {r.get('date')} {POOL_LABELS.get(r.get('pool_name'), r.get('pool_name'))} {r.get('symbol')} {r.get('stock_chi_name')} {pct_str} {r.get('surge_reason', '')[:50]}")
    return 0


VALID_CMDS = ("dates", "list", "search")


def _normalize_cmd_arg() -> None:
    """兼容误把多条命令粘在一起的情况，如 argv[1]='dates，python3' 改为 'dates'。"""
    if len(sys.argv) < 2:
        return
    raw = sys.argv[1]
    if raw in VALID_CMDS:
        return
    first = raw.replace("，", " ").replace(",", " ").split()[0] if raw.strip() else raw
    if first in VALID_CMDS:
        sys.argv[1] = first


def main() -> int:
    _normalize_cmd_arg()
    ap = argparse.ArgumentParser(description="选股通全命令行查询")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("dates", help="已有数据日期列表")
    p_list = sub.add_parser("list", help="按日列出，可选池类型")
    p_list.add_argument("date", help="日期 YYYY-MM-DD")
    p_list.add_argument("pool_name", nargs="?", default=None, help="池类型 limit_up / limit_up_broken 等")
    p_search = sub.add_parser("search", help="关键词检索")
    p_search.add_argument("keyword", help="股票名/代码/上榜理由")
    p_search.add_argument("--limit", type=int, default=50, help="最多条数")
    args = ap.parse_args()
    if args.cmd == "dates":
        return cmd_dates()
    if args.cmd == "list":
        return cmd_list(args.date, args.pool_name)
    if args.cmd == "search":
        return cmd_search(args.keyword, args.limit)
    return 1


if __name__ == "__main__":
    sys.exit(main())
