#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tushare 金融数据 CLI。

示例：
  python3 query_tushare_finance.py docs --limit 20
  python3 query_tushare_finance.py search GDP --limit 5
  python3 query_tushare_finance.py stock-info 000001.SZ
  python3 query_tushare_finance.py stock-daily 000001.SZ 2024-01-01 2024-01-31
  python3 query_tushare_finance.py index-daily 000300.SH 2024-01-01 2024-01-31
  python3 query_tushare_finance.py fina 000001.SZ 2023-01-01 2024-12-31
  python3 query_tushare_finance.py income 000001.SZ 2023-01-01 2024-12-31
"""

import argparse
import json
import sys

from clients.tushare_handler import tushare_handlers, TushareSkillUnavailable


def main() -> int:
    h = tushare_handlers()

    ap = argparse.ArgumentParser(description="Tushare 金融数据查询 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_docs = sub.add_parser("docs", help="列出文档接口索引")
    p_docs.add_argument("--limit", type=int, default=20)

    p_search = sub.add_parser("search", help="搜索接口文档")
    p_search.add_argument("keyword")
    p_search.add_argument("--limit", type=int, default=10)

    p_info = sub.add_parser("stock-info", help="查询股票基础信息")
    p_info.add_argument("ts_code")

    p_sd = sub.add_parser("stock-daily", help="查询股票日线")
    p_sd.add_argument("ts_code")
    p_sd.add_argument("start_date")
    p_sd.add_argument("end_date")

    p_id = sub.add_parser("index-daily", help="查询指数日线")
    p_id.add_argument("ts_code")
    p_id.add_argument("start_date")
    p_id.add_argument("end_date")

    p_fina = sub.add_parser("fina", help="查询财务指标")
    p_fina.add_argument("ts_code")
    p_fina.add_argument("start_date")
    p_fina.add_argument("end_date")

    p_income = sub.add_parser("income", help="查询利润表")
    p_income.add_argument("ts_code")
    p_income.add_argument("start_date")
    p_income.add_argument("end_date")

    args = ap.parse_args()

    try:
        if args.cmd == "docs":
            docs = h["list_dates"]()[: args.limit]
            print(json.dumps({"count": len(docs), "items": docs}, ensure_ascii=False, indent=2))
        elif args.cmd == "search":
            data = h["search"](args.keyword, limit=args.limit)
            print(json.dumps({"keyword": args.keyword, "count": len(data), "items": data}, ensure_ascii=False, indent=2))
        elif args.cmd == "stock-info":
            data = h["get_stock_info"](args.ts_code)
            print(json.dumps(data, ensure_ascii=False, indent=2))
        elif args.cmd == "stock-daily":
            data = h["get_stock_daily"](args.ts_code, args.start_date, args.end_date)
            print(json.dumps({"ts_code": args.ts_code, "count": len(data), "items": data}, ensure_ascii=False, indent=2))
        elif args.cmd == "index-daily":
            data = h["get_index_daily"](args.ts_code, args.start_date, args.end_date)
            print(json.dumps({"ts_code": args.ts_code, "count": len(data), "items": data}, ensure_ascii=False, indent=2))
        elif args.cmd == "fina":
            data = h["get_financial_indicator"](args.ts_code, args.start_date, args.end_date)
            print(json.dumps({"ts_code": args.ts_code, "count": len(data), "items": data}, ensure_ascii=False, indent=2))
        elif args.cmd == "income":
            data = h["get_income_statement"](args.ts_code, args.start_date, args.end_date)
            print(json.dumps({"ts_code": args.ts_code, "count": len(data), "items": data}, ensure_ascii=False, indent=2))
        return 0
    except TushareSkillUnavailable as e:
        print(json.dumps({"error": "tushare_unavailable", "detail": str(e)}, ensure_ascii=False, indent=2))
        return 2
    except Exception as e:
        print(json.dumps({"error": "query_failed", "detail": str(e)}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
