#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fin-data-finnhub 技能主入口
OpenClaw 会调用此脚本，传入 JSON 参数（通过 stdin），输出 JSON 结果（stdout）。
参数格式（示例）：
{
  "action": "quote",        # 或 "profile", "news", "financials", "metrics"
  "symbol": "AAPL",         # 股票代码（大多数 action 需要）
  "category": "general",    # news 专用
  "count": 10,              # news 专用
  "freq": "quarterly",      # financials 专用
  "metric": "all"           # metrics 专用
}
"""

import os
import sys
import json
import traceback

# 将技能目录加入路径，以便导入 finnhub_client
SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SKILL_DIR)

from finnhub_client import (
    get_quote,
    get_profile,
    get_news,
    get_financials,
    get_metrics,
    get_api_key,
)


def main():
    try:
        # 读取输入 JSON
        raw = sys.stdin.read()
        if not raw:
            raise RuntimeError("No input provided")
        args = json.loads(raw)

        action = args.get("action")
        if not action:
            raise ValueError("Missing 'action' in input")

        # 根据 action 调用对应函数
        if action == "quote":
            symbol = args.get("symbol")
            if not symbol:
                raise ValueError("quote requires 'symbol'")
            result = get_quote(symbol)

        elif action == "profile":
            symbol = args.get("symbol")
            if not symbol:
                raise ValueError("profile requires 'symbol'")
            result = get_profile(symbol)

        elif action == "news":
            category = args.get("category", "general")
            count = int(args.get("count", 10))
            result = get_news(category, count)

        elif action == "financials":
            symbol = args.get("symbol")
            if not symbol:
                raise ValueError("financials requires 'symbol'")
            freq = args.get("freq", "quarterly")
            result = get_financials(symbol, freq)

        elif action == "metrics":
            symbol = args.get("symbol")
            if not symbol:
                raise ValueError("metrics requires 'symbol'")
            metric = args.get("metric", "all")
            result = get_metrics(symbol, metric)

        else:
            raise ValueError(f"Unsupported action: {action}")

        # 输出结果 JSON
        output = {"success": True, "data": result, "source": "finnhub"}
        print(json.dumps(output, ensure_ascii=False))

    except Exception as e:
        # 错误时返回错误信息
        err = {"success": False, "error": str(e), "trace": traceback.format_exc()}
        print(json.dumps(err, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()