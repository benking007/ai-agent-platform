#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
优品题材查询后台（CLI 工具）

用途：
  - 方便在命令行下按日期 / 关键词 / topic_id 检查优品题材数据与个股明细
  - 输出为 JSON，便于后续管道处理（jq 等）

示例：
  # 查看已有数据日期
  python3 query_yp_topic.py dates

  # 查看某日所有题材（含前几只成分股）
  python3 query_yp_topic.py list 2026-03-11

  # 搜索题材（按题材名 / 驱动逻辑 / 个股名）
  python3 query_yp_topic.py search OpenClaw --limit 10

  # 查看单个题材详情（包含全部成分股）
  python3 query_yp_topic.py detail 1
"""

import argparse
import json
from typing import Any

from core.db import (
    get_yp_topic_detail,
    list_yp_topic_by_date,
    list_yp_topic_dates,
    search_yp_topic,
)


def cmd_dates(args: argparse.Namespace) -> None:
    dates = list_yp_topic_dates()
    print(json.dumps({"dates": dates, "count": len(dates)}, ensure_ascii=False, indent=2))


def cmd_list(args: argparse.Namespace) -> None:
    items = list_yp_topic_by_date(args.date)
    print(
        json.dumps(
            {"date": args.date, "count": len(items), "items": items},
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_search(args: argparse.Namespace) -> None:
    items = search_yp_topic(
        args.keyword,
        limit_topics=args.limit,
        max_stocks_per_topic=args.max_stocks,
    )
    print(
        json.dumps(
            {
                "keyword": args.keyword,
                "count": len(items),
                "items": items,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_detail(args: argparse.Namespace) -> None:
    item = get_yp_topic_detail(args.id)
    if not item:
        print(json.dumps({"error": "not_found", "id": args.id}, ensure_ascii=False, indent=2))
        return
    print(json.dumps(item, ensure_ascii=False, indent=2))


def main() -> int:
    ap = argparse.ArgumentParser(description="优品题材查询 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_dates = sub.add_parser("dates", help="查看已有数据日期")
    p_dates.set_defaults(fn=cmd_dates)

    p_list = sub.add_parser("list", help="按日期查看题材列表")
    p_list.add_argument("date", help="YYYY-MM-DD")
    p_list.set_defaults(fn=cmd_list)

    p_search = sub.add_parser("search", help="按关键词搜索题材（题材名/驱动逻辑/个股名）")
    p_search.add_argument("keyword", help="关键词")
    p_search.add_argument("--limit", type=int, default=50, help="最多返回题材数，默认 50")
    p_search.add_argument(
        "--max-stocks",
        type=int,
        default=5,
        help="每个题材最多展示的成分股数量（默认 5）",
    )
    p_search.set_defaults(fn=cmd_search)

    p_detail = sub.add_parser("detail", help="查看单个题材详情（包含全部个股）")
    p_detail.add_argument("id", type=int, help="topic_id（yp_topic_daily.id）")
    p_detail.set_defaults(fn=cmd_detail)

    args = ap.parse_args()
    args.fn(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

