#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
选股通全（选股宝池子）抓取脚本。

请求选股宝 flash-api 的 7 个个股池，写入 data/xuangubao_pool/YYYY-MM-DD.json 并同步到表 xuangubao_pool。

用法：
  python3 crawl_xuangubao_pool.py --date 2026-03-11
  python3 crawl_xuangubao_pool.py   # 默认抓取当日
  python3 crawl_xuangubao_pool.py --date 2026-03-11 --no-verify-ssl
"""

import argparse
import json
import os
import ssl
import sys
import time
from datetime import datetime, timezone, timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from db import init_db, upsert_xuangubao_pool_day

BEIJING_TZ = timezone(timedelta(hours=8))

BASE_URL = "https://flash-api.xuangubao.cn/api/pool/detail"
POOL_NAMES = [
    "limit_up",
    "limit_up_broken",
    "yesterday_limit_up",
    "super_stock",
    "limit_down",
    "new_stock",
    "nearly_new",
]
REQUEST_DELAY_SEC = 2
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _today_str() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _fetch_pool(date_str: str, pool_name: str, verify_ssl: bool = True) -> list:
    """请求单池数据，返回 data 列表；失败返回空列表并打印错误。
    当 date_str 为当日时，接口带 date 常返回 0 条，故当日改为不传 date 取最新数据并记为该日。
    """
    today = datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")
    if date_str == today:
        url = f"{BASE_URL}?pool_name={pool_name}"
    else:
        url = f"{BASE_URL}?pool_name={pool_name}&date={date_str}"
    req = Request(url, headers={"User-Agent": USER_AGENT})
    ctx = ssl.create_default_context()
    if not verify_ssl:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with urlopen(req, timeout=30, context=ctx) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (URLError, HTTPError, json.JSONDecodeError) as e:
        print(f"[{pool_name}] 请求失败: {e}", file=sys.stderr)
        return []
    if data.get("code") != 20000:
        print(f"[{pool_name}] 接口返回 code={data.get('code')} message={data.get('message')}", file=sys.stderr)
        return []
    return data.get("data") or []


def crawl_day(date_str: str, verify_ssl: bool = True, write_json: bool = True, write_db: bool = True) -> dict:
    """
    抓取指定日期的 7 个池，写 JSON 与 DB。
    返回 {"date": date_str, "pools": {pool_name: list}, "count": 总条数, "errors": 失败池名列表}。
    """
    pools: dict[str, list] = {pn: [] for pn in POOL_NAMES}
    errors: list[str] = []
    for i, pool_name in enumerate(POOL_NAMES):
        if i > 0:
            time.sleep(REQUEST_DELAY_SEC)
        items = _fetch_pool(date_str, pool_name, verify_ssl=verify_ssl)
        if items is None:
            errors.append(pool_name)
            continue
        pools[pool_name] = items
    total = sum(len(v) for v in pools.values())
    out = {
        "date": date_str,
        "crawl_ts": datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "pools": pools,
    }
    if write_json:
        root = os.path.dirname(os.path.abspath(__file__))
        data_dir = os.path.join(root, "data", "xuangubao_pool")
        os.makedirs(data_dir, exist_ok=True)
        path = os.path.join(data_dir, f"{date_str}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print(f"已写入 {path}", file=sys.stderr)
    if write_db:
        init_db()
        n = upsert_xuangubao_pool_day(date_str, pools)
        print(f"已同步数据库 {n} 条", file=sys.stderr)
    return {"date": date_str, "pools": pools, "count": total, "errors": errors}


def main() -> int:
    ap = argparse.ArgumentParser(description="选股通全（选股宝池子）抓取")
    ap.add_argument("--date", type=str, default=None, help="日期 YYYY-MM-DD，默认当日")
    ap.add_argument("--no-verify-ssl", action="store_true", help="跳过 SSL 校验")
    ap.add_argument("--no-db", action="store_true", help="仅写 JSON，不写数据库")
    ap.add_argument("--no-json", action="store_true", help="仅写数据库，不写 JSON")
    args = ap.parse_args()
    date_str = args.date or _today_str()
    if len(date_str) != 10 or date_str[4] != "-" or date_str[7] != "-":
        print("无效日期，请使用 YYYY-MM-DD", file=sys.stderr)
        return 1
    res = crawl_day(
        date_str,
        verify_ssl=not args.no_verify_ssl,
        write_json=not args.no_json,
        write_db=not args.no_db,
    )
    print(f"{date_str} 共 {res['count']} 条", end="")
    if res["errors"]:
        print(f"，失败池: {', '.join(res['errors'])}", end="")
    print()
    return 0 if not res["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
