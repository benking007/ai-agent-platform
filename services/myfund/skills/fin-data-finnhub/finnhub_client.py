#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Finnhub API 客户端（用于 fin-data-finnhub 技能）。
"""

import os
import sys
import json
import requests
from typing import Any, Dict, Optional

FINNHUB_BASE = "https://finnhub.io/api/v1"
TIMEOUT = 10


def get_api_key() -> str:
    """从环境变量或配置文件获取 Finnhub API key。"""
    # 优先环境变量
    key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if key:
        return key
    # 备用：从技能 env 配置读取（由 OpenClaw 注入）
    # 通常 OpenClaw 会将 skills.entries[xxx].env 注入进程环境
    # 这里保持简单，强制要求环境变量
    raise RuntimeError("FINNHUB_API_KEY not set in environment")


def _get(url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """发起 GET 请求并返回 JSON。"""
    if params is None:
        params = {}
    params["token"] = get_api_key()
    resp = requests.get(url, params=params, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def get_quote(symbol: str) -> Dict[str, Any]:
    """实时报价。"""
    url = f"{FINNHUB_BASE}/quote"
    data = _get(url, {"symbol": symbol})
    return data


def get_profile(symbol: str) -> Dict[str, Any]:
    """公司基本信息（市值、行业、市盈率等）。"""
    url = f"{FINNHUB_BASE}/stock/profile2"
    data = _get(url, {"symbol": symbol})
    return data


def get_news(category: str = "general", count: int = 10) -> Dict[str, Any]:
    """新闻列表（category: general, forex, crypto, merger 等）。"""
    url = f"{FINNHUB_BASE}/news"
    data = _get(url, {"category": category, "count": count})
    return data


def get_financials(symbol: str, freq: str = "quarterly") -> Dict[str, Any]:
    """财务报表（季度或年度）。"""
    url = f"{FINNHUB_BASE}/stock/financials"
    data = _get(url, {"symbol": symbol, "freq": freq})
    return data


def get_metrics(symbol: str, metric: str = "all") -> Dict[str, Any]:
    """估值与财务指标（如 PE、PB、ROE）。"""
    url = f"{FINNHUB_BASE}/stock/metric"
    data = _get(url, {"symbol": symbol, "metric": metric})
    return data


def main() -> None:
    """
    命令行测试入口（可选）：`python finnhub_client.py quote AAPL`
    """
    if len(sys.argv) < 2:
        print("Usage: finnhub_client.py <action> [args...]")
        sys.exit(1)

    action = sys.argv[1]
    try:
        if action == "quote":
            symbol = sys.argv[2]
            print(json.dumps(get_quote(symbol), ensure_ascii=False, indent=2))
        elif action == "profile":
            symbol = sys.argv[2]
            print(json.dumps(get_profile(symbol), ensure_ascii=False, indent=2))
        elif action == "news":
            category = sys.argv[2] if len(sys.argv) > 2 else "general"
            count = int(sys.argv[3]) if len(sys.argv) > 3 else 10
            print(json.dumps(get_news(category, count), ensure_ascii=False, indent=2))
        elif action == "financials":
            symbol = sys.argv[2]
            freq = sys.argv[3] if len(sys.argv) > 3 else "quarterly"
            print(json.dumps(get_financials(symbol, freq), ensure_ascii=False, indent=2))
        elif action == "metrics":
            symbol = sys.argv[2]
            metric = sys.argv[3] if len(sys.argv) > 3 else "all"
            print(json.dumps(get_metrics(symbol, metric), ensure_ascii=False, indent=2))
        else:
            print(f"Unknown action: {action}")
            sys.exit(1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()