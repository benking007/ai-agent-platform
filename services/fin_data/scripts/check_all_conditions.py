#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""条件选股全策略自检：逐个请求并输出 status / 条数 / 异常。"""
import json
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services.realtime_conditions import STRATEGY_QUERIES, fetch_realtime_conditions

def main():
    base = "http://127.0.0.1:8000"
    results = []
    for strategy in sorted(STRATEGY_QUERIES.keys()):
        try:
            data = fetch_realtime_conditions(strategy=strategy, q=None, limit=20, add_index=1)
            status = data.get("upstream_status")
            n = len(data.get("items") or [])
            results.append((strategy, status, n, None))
        except Exception as e:
            results.append((strategy, None, 0, str(e)))

    # print table
    ok = sum(1 for _, s, _, err in results if s == 200 and err is None)
    fail = sum(1 for _, s, _, err in results if s != 200 or err)
    print("strategy                      | upstream_status | items | error")
    print("-" * 75)
    for strategy, status, n, err in results:
        status_s = str(status) if status is not None else "-"
        err_s = (err or "")[:40] if err else ""
        print(f"{strategy:28} | {status_s:>15} | {n:>5} | {err_s}")
    print("-" * 75)
    print(f"OK: {ok}  FAIL: {fail}  TOTAL: {len(results)}")
    return 0 if fail == 0 else 1

if __name__ == "__main__":
    sys.exit(main())
