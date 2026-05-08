#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
同花快讯 / 盘前快讯 数据获取示例
数据源：同花顺 (news.10jqka.com.cn)，与 WzSLinker 站内「同花快讯」一致。
使用方式：
  python3 fetch_ths_flash.py              # 拉取最新一页快讯
  python3 fetch_ths_flash.py --premarket # 仅输出当日 9:30 前的盘前快讯
  python3 fetch_ths_flash.py --max 5    # 最多打印 5 条
"""

import argparse
import json
import ssl
from datetime import datetime, timezone, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

API_URL = "https://news.10jqka.com.cn/app/flash/flashnews/v1/list"
REFERER = "https://wzslinker.hrfocus.top/"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"


def fetch_list(seq: int = 0, tag_id: int = -21101, verify_ssl: bool = True) -> dict:
    url = f"{API_URL}?seq={seq}&tagId={tag_id}"
    req = Request(url, headers={"Referer": REFERER, "User-Agent": USER_AGENT})
    ctx = None if verify_ssl else ssl.create_default_context()
    if not verify_ssl:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    with urlopen(req, timeout=15, context=ctx) as resp:
        return json.loads(resp.read().decode())


def is_premarket_today(create_time_ts: int, market_open_hour: int = 9, market_open_minute: int = 30) -> bool:
    """判断 createTime 是否在「当日 9:30 前」（按北京时间）。"""
    # 同花顺 createTime 一般为北京时间秒级时间戳
    dt = datetime.fromtimestamp(create_time_ts, tz=timezone(timedelta(hours=8)))
    open_time = dt.replace(hour=market_open_hour, minute=market_open_minute, second=0, microsecond=0)
    return dt.date() == open_time.date() and dt < open_time


def main():
    parser = argparse.ArgumentParser(description="同花快讯 / 盘前快讯 获取示例")
    parser.add_argument("--seq", type=int, default=0, help="分页起点 seq，默认 0")
    parser.add_argument("--premarket", action="store_true", help="仅保留当日 9:30 前快讯（盘前）")
    parser.add_argument("--max", type=int, default=20, help="最多打印条数，默认 20")
    parser.add_argument("--no-verify-ssl", action="store_true", help="跳过 SSL 证书校验（本地证书异常时可使用）")
    args = parser.parse_args()

    try:
        data = fetch_list(seq=args.seq, verify_ssl=not args.no_verify_ssl)
    except (HTTPError, URLError) as e:
        print("请求失败:", e)
        return

    if data.get("status_code") != 0:
        print("接口返回异常:", data.get("status_msg", data))
        return

    items = data.get("data", {}).get("list", [])
    if args.premarket:
        items = [x for x in items if is_premarket_today(x.get("createTime", 0))]
        print(f"# 盘前快讯（当日 9:30 前）共 {len(items)} 条\n")
    else:
        print(f"# 同花快讯 共 {len(items)} 条\n")

    for i, item in enumerate(items[: args.max]):
        ts = item.get("createTime")
        time_str = datetime.fromtimestamp(ts, tz=timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S") if ts else ""
        title = item.get("title", "")
        summary = item.get("summary", "")
        print(f"[{i+1}] {time_str} | {title}")
        if summary and summary != title:
            print(f"    {summary[:200]}{'...' if len(summary) > 200 else ''}")
        stocks = item.get("stocks") or []
        if stocks:
            codes = [f"{s.get('name','')}({s.get('stockCode','')})" for s in stocks[:5]]
            print(f"    相关: {', '.join(codes)}")
        print()
    print("(如需分页，可用 --seq 传入上一页返回的最大 seq)")


if __name__ == "__main__":
    main()
