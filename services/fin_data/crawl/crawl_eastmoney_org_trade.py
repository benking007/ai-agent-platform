#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
机构买卖（东财）抓取脚本。

按交易日从东方财富 datacenter 接口拉取 RPT_ORGANIZATION_TRADE_DETAILS 报表，
写入 data/eastmoney_org_trade/YYYY-MM-DD.json，并同步到 SQLite 表 eastmoney_org_trade。

用法：
  python3 crawl_eastmoney_org_trade.py --date 2026-03-10
  python3 crawl_eastmoney_org_trade.py              # 默认最近已完成交易日
  python3 crawl_eastmoney_org_trade.py --no-verify-ssl
"""

import argparse
import json
import os
from datetime import datetime
from typing import Any

import requests

import _repo_root  # noqa: F401
from core.a_share_market import last_completed_trade_date
from core.db import BEIJING_TZ, upsert_eastmoney_org_trade_day


API_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def fetch_org_trade(date_str: str, verify_ssl: bool = True) -> list[dict]:
    """
    调用东财 datacenter 接口，返回指定交易日的机构买卖明细列表（result.data）。
    接口要求精确 filter：TRADE_DATE='YYYY-MM-DD 00:00:00'。
    当日未出数返回空列表，不再把上一交易日复制记为请求日。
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
    # 当日未出数不再把上一交易日复制记为请求日（否则 8/24=8/23 克隆）
    return items


def _refresh_dragon_tiger_snapshot() -> None:
    """抓取成功后幂等写 dragon_tiger 快照，并清看板进程内缓存（同进程才生效）。"""
    from core.a_share_market import build_dragon_tiger, upsert_snapshot

    written = upsert_snapshot("dragon_tiger", build_dragon_tiger())
    print(f"[eastmoney_org_trade] dragon_tiger snapshot upsert={written}")
    try:
        from composite_routes.a_share_market_dashboard import clear_memory_cache

        clear_memory_cache()
        print("[eastmoney_org_trade] cleared a-share memory cache")
    except Exception as exc:  # noqa: BLE001
        print(f"[eastmoney_org_trade] memory cache clear skipped: {exc}")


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
        help="交易日期 YYYY-MM-DD；默认最近已完成交易日（15:00 前=上一交易日）",
    )
    ap.add_argument(
        "--no-verify-ssl",
        action="store_true",
        help="不校验证书（本地环境出现证书问题时使用）",
    )
    args = ap.parse_args()

    date_str = args.date or last_completed_trade_date()
    verify_ssl = not args.no_verify_ssl

    print(f"[eastmoney_org_trade] fetching date={date_str} verify_ssl={verify_ssl}")
    items = fetch_org_trade(date_str, verify_ssl=verify_ssl)
    print(f"[eastmoney_org_trade] fetched {len(items)} items")

    path = save_to_file(date_str, items)
    print(f"[eastmoney_org_trade] saved to {path}")

    n = upsert_eastmoney_org_trade_day(date_str, items)
    print(f"[eastmoney_org_trade] upsert {n} rows into DB")
    if items:
        # is_enabled() 只看 DUAL_WRITE + mysql + 无 db_path，不看 LEGACY。
        # upsert 在 LEGACY=off 时 return 0（老表行数），_dual→maybe 成功时仍可能已写新表；
        # 此处绕过 maybe，直接 write_dragon_tiger，保证 T 日进入 flow_dragon_tiger。
        try:
            from core.dual_write import write_dragon_tiger

            n_flow = write_dragon_tiger(date_str, items)
            print(f"[eastmoney_org_trade] flow_dragon_tiger upsert {n_flow} rows")
        except Exception as exc:  # noqa: BLE001
            print(f"[eastmoney_org_trade] flow_dragon_tiger write failed: {exc}")
        try:
            _refresh_dragon_tiger_snapshot()
        except Exception as exc:  # noqa: BLE001
            print(f"[eastmoney_org_trade] dragon_tiger snapshot refresh failed: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

