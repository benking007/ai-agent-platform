#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
同花快讯增量爬虫：按日期写入 data/ths_flash/YYYY-MM-DD.json，增量去重。

数据源：同花顺 news.10jqka.com.cn（与 WzSLinker 站内「同花快讯」一致）。
状态：data/ths_flash/state.json 记录 last_crawl_date，每次从上一次日期起抓增量。

用法：
  python3 crawl_ths_flash.py                    # 增量抓取（默认）
  python3 crawl_ths_flash.py --init-days 7       # 首次或回填：从 7 天前起抓
  python3 crawl_ths_flash.py --no-verify-ssl      # 本地 SSL 异常时使用
"""

import argparse
import json
import os
import ssl
import time
from datetime import datetime, timezone, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

import _repo_root  # noqa: F401

API_URL = "https://news.10jqka.com.cn/app/flash/flashnews/v1/list"
REFERER = "https://wzslinker.hrfocus.top/"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
BEIJING_TZ = timezone(timedelta(hours=8))

# 数据与状态路径（相对项目根，即脚本所在目录的父目录或 cwd）
def _base_dir():
    return os.path.dirname(os.path.abspath(__file__))

def _data_dir():
    return os.path.join(_base_dir(), "data", "ths_flash")

def _state_path():
    return os.path.join(_data_dir(), "state.json")

def _daily_path(date_str: str):
    return os.path.join(_data_dir(), f"{date_str}.json")


def create_ssl_ctx(verify: bool):
    if verify:
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def fetch_page(seq: int, tag_id: int = -21101, verify_ssl: bool = True, retries: int = 3) -> dict:
    url = f"{API_URL}?seq={seq}&tagId={tag_id}"
    req = Request(url, headers={"Referer": REFERER, "User-Agent": USER_AGENT})
    ctx = create_ssl_ctx(verify_ssl)
    last_err = None
    for attempt in range(max(1, retries)):
        try:
            with urlopen(req, timeout=15, context=ctx) as resp:
                return json.loads(resp.read().decode())
        except HTTPError as e:
            last_err = e
            if e.code not in (429, 500, 502, 503, 504) or attempt >= retries - 1:
                raise
            time.sleep(min(30, (2 ** attempt) * 2))
        except URLError as e:
            last_err = e
            if attempt >= retries - 1:
                raise
            time.sleep(min(30, (2 ** attempt) * 2))
    raise RuntimeError(f"请求失败: {last_err}")


def ts_to_date_str(create_time_ts: int) -> str:
    """将 createTime（秒级）转为北京时间日期 YYYY-MM-DD。"""
    dt = datetime.fromtimestamp(create_time_ts, tz=BEIJING_TZ)
    return dt.strftime("%Y-%m-%d")


def load_state() -> dict:
    path = _state_path()
    if not os.path.isfile(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(last_crawl_date: str, last_run: str, last_error: str = ""):
    os.makedirs(_data_dir(), exist_ok=True)
    path = _state_path()
    payload = {"last_crawl_date": last_crawl_date, "last_run": last_run}
    if last_error:
        payload["last_error"] = last_error
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def load_daily(date_str: str) -> list:
    path = _daily_path(date_str)
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("items", [])


def save_daily(date_str: str, items: list):
    """按日期保存，items 按 createTime 升序、以 id 去重。"""
    os.makedirs(_data_dir(), exist_ok=True)
    by_id = {item["id"]: item for item in items}
    merged = sorted(by_id.values(), key=lambda x: x.get("createTime", 0))
    payload = {
        "date": date_str,
        "source": "10jqka_flash",
        "updated_at": datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "count": len(merged),
        "items": merged,
    }
    path = _daily_path(date_str)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def crawl(incremental: bool, last_crawl_date: str, init_days: int, verify_ssl: bool, request_interval: float):
    """抓取快讯并按日合并写入；返回 (new_count, dates_updated)。"""
    today = datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")
    if not incremental or not last_crawl_date:
        from datetime import timedelta as td
        start = datetime.now(BEIJING_TZ).date() - td(days=init_days)
        last_crawl_date = start.strftime("%Y-%m-%d")

    # 按日期收集本轮抓到的条目（只保留 date >= last_crawl_date）
    by_date = {}
    seq = 0
    total_fetched = 0
    seen_old = False

    while True:
        try:
            data = fetch_page(seq, verify_ssl=verify_ssl)
        except (HTTPError, URLError) as e:
            raise RuntimeError(f"请求失败: {e}") from e

        if data.get("status_code") != 0:
            raise RuntimeError(f"接口异常: {data.get('status_msg', data)}")

        lst = data.get("data", {}).get("list", [])
        if not lst:
            break

        total_fetched += len(lst)
        seqs = [item.get("seq") for item in lst if item.get("seq") is not None]
        min_seq = min(seqs) if seqs else None

        for item in lst:
            ct = item.get("createTime")
            if ct is None:
                continue
            date_str = ts_to_date_str(ct)
            if date_str < last_crawl_date:
                seen_old = True
                continue
            by_date.setdefault(date_str, []).append(item)

        if seen_old:
            break
        if min_seq is None:
            break
        # 分页：用本页最小 seq 请求更早的一页
        seq = min_seq
        time.sleep(request_interval)

    # 与已有每日文件合并、去重、写回
    dates_updated = []
    for date_str in sorted(by_date.keys()):
        existing = load_daily(date_str)
        merged = existing + by_date[date_str]
        save_daily(date_str, merged)
        dates_updated.append(date_str)

    return total_fetched, dates_updated, last_crawl_date


def main():
    ap = argparse.ArgumentParser(description="同花快讯增量爬虫，按日存 JSON")
    ap.add_argument("--init-days", type=int, default=0, help="首次/回填：从今天起往前抓 N 天（0=仅增量）")
    ap.add_argument("--no-verify-ssl", action="store_true", help="跳过 SSL 证书校验")
    ap.add_argument("--interval", type=float, default=1.0, help="每页请求间隔秒数，默认 1")
    args = ap.parse_args()

    state = load_state()
    last_crawl_date = state.get("last_crawl_date", "")
    incremental = args.init_days <= 0 and bool(last_crawl_date)
    if not incremental and args.init_days <= 0:
        args.init_days = 1  # 至少抓今天

    try:
        total, dates_updated, boundary = crawl(
            incremental=incremental,
            last_crawl_date=last_crawl_date,
            init_days=args.init_days,
            verify_ssl=not args.no_verify_ssl,
            request_interval=args.interval,
        )
    except Exception as e:
        print("抓取失败:", e)
        try:
            save_state(
                last_crawl_date or state.get("last_crawl_date", ""),
                datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                last_error=str(e),
            )
        except Exception:
            pass
        return 1

    # 更新状态：已覆盖到的最大日期；并将更新过的日期同步到 SQLite（Web UI 从库查）
    if dates_updated:
        new_last = max(dates_updated)
        save_state(new_last, datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"))
        print(f"本次拉取 {total} 条，合并去重后更新日期: {', '.join(dates_updated)}")
        print(f"状态已更新: last_crawl_date={new_last}")
        try:
            from core.db import upsert_items
            synced_total = 0
            for date_str in dates_updated:
                items = load_daily(date_str)
                if items:
                    n = upsert_items(items, date_str)
                    synced_total += n
            if synced_total:
                print(f"已同步到数据库: {synced_total} 条，日期: {', '.join(dates_updated)}")
        except Exception as e:
            print(f"同步数据库时出错（JSON 已保存）: {e}")
    else:
        print("本次无新数据写入")

    return 0


if __name__ == "__main__":
    exit(main())
