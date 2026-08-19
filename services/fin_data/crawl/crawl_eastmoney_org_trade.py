#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
机构买卖（东财）抓取脚本。

按交易日从东方财富 datacenter 接口拉取 RPT_ORGANIZATION_TRADE_DETAILS 报表，
写入 data/eastmoney_org_trade/YYYY-MM-DD.json，并同步到 SQLite 表 eastmoney_org_trade。

用法：
  python3 crawl_eastmoney_org_trade.py --date 2026-03-10
  python3 crawl_eastmoney_org_trade.py              # 默认为当日
  python3 crawl_eastmoney_org_trade.py --no-verify-ssl
"""

import argparse
import json
import os
from datetime import date, datetime, timezone, timedelta
from typing import Any

import requests

import _repo_root  # noqa: F401
from core.db import BEIJING_TZ, upsert_eastmoney_org_trade_day


API_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _today_beijing_str() -> str:
    now = datetime.now(BEIJING_TZ)
    return now.strftime("%Y-%m-%d")


def fetch_org_trade(date_str: str, verify_ssl: bool = True) -> list[dict]:
    """
    调用东财 datacenter 接口，返回指定交易日的机构买卖明细列表（result.data）。
    接口要求精确 filter：TRADE_DATE='YYYY-MM-DD 00:00:00'。
    当请求日为当日且接口返回 0 条时，改为不传 filter 取最新一页，取其中最新日期的数据并记为请求日（与选股通全一致）。
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; fin-data-bot/1.0)",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": "https://data.eastmoney.com/",
    }
    filter_val = f"(TRADE_DATE='{date_str} 00:00:00')"
    params = {
        "reportName": "RPT_ORGANIZATION_TRADE_DETAILS",
        "sortColumns": "NET_BUY_AMT,TRADE_DATE,SECURITY_CODE",
        "sortTypes": "-1,-1,1",
        "pageSize": 5000,
        "pageNumber": 1,
        "columns": "ALL",
        "source": "WEB",
        "filter": filter_val,
    }
    resp = requests.get(API_URL, params=params, headers=headers, timeout=15, verify=verify_ssl)
    resp.raise_for_status()
    data = resp.json()
    result = data.get("result") or {}
    items = result.get("data") or []
    if not isinstance(items, list):
        items = []
    today = _today_beijing_str()
    if len(items) == 0 and date_str == today:
        # 当日接口常未出数：不传 filter，按 TRADE_DATE 降序取一页，用最新日期的数据记为当日
        params.pop("filter", None)
        params["sortColumns"] = "TRADE_DATE,NET_BUY_AMT,SECURITY_CODE"
        params["sortTypes"] = "-1,-1,1"
        resp2 = requests.get(API_URL, params=params, headers=headers, timeout=15, verify=verify_ssl)
        resp2.raise_for_status()
        data2 = resp2.json()
        all_items = (data2.get("result") or {}).get("data") or []
        if not isinstance(all_items, list):
            return []
        if not all_items:
            return []
        # 取第一条的 TRADE_DATE 作为“最新日期”，只保留该日期的记录
        latest_raw = (all_items[0].get("TRADE_DATE") or "").strip()
        latest_date = latest_raw[:10] if len(latest_raw) >= 10 else ""
        items = [x for x in all_items if (x.get("TRADE_DATE") or "").startswith(latest_date)]
    return items


def save_to_file(date_str: str, items: list[dict]) -> str:
    """写入 data/eastmoney_org_trade/YYYY-MM-DD.json，返回文件路径。"""
    root = _project_root()
    out_dir = os.path.join(root, "data", "eastmoney_org_trade")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{date_str}.json")
    payload: dict[str, Any] = {
        "date": date_str,
        "crawl_ts": datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "total": len(items),
        "items": items,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description="机构买卖（东财）抓取脚本")
    ap.add_argument(
        "--date",
        help="交易日期 YYYY-MM-DD，默认当天（北京时）",
    )
    ap.add_argument(
        "--no-verify-ssl",
        action="store_true",
        help="不校验证书（本地环境出现证书问题时使用）",
    )
    args = ap.parse_args()

    date_str = args.date or _today_beijing_str()
    verify_ssl = not args.no_verify_ssl

    print(f"[eastmoney_org_trade] fetching date={date_str} verify_ssl={verify_ssl}")
    items = fetch_org_trade(date_str, verify_ssl=verify_ssl)
    print(f"[eastmoney_org_trade] fetched {len(items)} items")

    path = save_to_file(date_str, items)
    print(f"[eastmoney_org_trade] saved to {path}")

    n = upsert_eastmoney_org_trade_day(date_str, items)
    print(f"[eastmoney_org_trade] upsert {n} rows into DB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

