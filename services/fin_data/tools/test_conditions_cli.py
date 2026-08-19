#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
命令行测试「实时条件选股」：直接调用 fetch_realtime_conditions，打印发往上游的 query 与返回结果，便于排查无数据等问题。
不依赖 FastAPI 服务，无需先启动 8000 端口。

用法:
  cd /root/.openclaw/extensions/fin-data
  python3 test_conditions_cli.py --strategy price_above_250ma
  python3 test_conditions_cli.py --q 站上年线
  python3 test_conditions_cli.py --strategy box_breakout --limit 20
"""

import argparse
import json
import sys

# 确保从本目录加载
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from services.realtime_conditions import fetch_realtime_conditions


def main():
    p = argparse.ArgumentParser(description="测试实时条件选股（看 query 与上游返回）")
    p.add_argument("--strategy", "-s", type=str, default=None, help="预设策略 ID，如 price_above_250ma, box_breakout")
    p.add_argument("--q", type=str, default=None, help="自由文本条件，如 站上年线")
    p.add_argument("--limit", "-n", type=int, default=50, help="最多返回条数，默认 50")
    args = p.parse_args()

    if not args.strategy and not args.q:
        print("请至少指定 --strategy 或 --q", file=sys.stderr)
        sys.exit(1)

    try:
        data = fetch_realtime_conditions(
            strategy=args.strategy,
            q=args.q,
            limit=args.limit,
            add_index=1,
        )
    except Exception as e:
        print(f"请求异常: {e}", file=sys.stderr)
        sys.exit(2)

    # 日志式输出
    print("======== 发往上游 ========")
    print("strategy:", data.get("strategy"))
    print("query   :", data.get("query"))
    print("limit   :", data.get("limit"))
    print("upstream_status:", data.get("upstream_status"))
    print("fetched_at     :", data.get("fetched_at"))
    print()
    print("======== 返回条数 ========")
    items = data.get("items") or []
    print(f"items 数量: {len(items)}")
    print()
    if items:
        print("======== 前 3 条 ========")
        for i, it in enumerate(items[:3], 1):
            print(json.dumps(it, ensure_ascii=False, indent=2))
    else:
        print("======== 上游原始 (upstream_raw) ========")
        raw = data.get("upstream_raw") or {}
        # 只打印前 2000 字符，避免刷屏
        s = json.dumps(raw, ensure_ascii=False, indent=2)
        if len(s) > 2000:
            s = s[:2000] + "\n... (已截断)"
        print(s)
    print()
    print("======== 完整 JSON（可重定向到文件） ========")
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
