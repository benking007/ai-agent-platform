#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
选股通全（选股宝池子）抓取脚本。

请求选股宝 flash-api 的 7 个个股池，写入 data/xuangubao_pool/YYYY-MM-DD.json 并同步到表 xuangubao_pool。

用法：
  python3 crawl_xuangubao_pool.py --date 2026-03-11
  python3 crawl_xuangubao_pool.py   # 默认抓取当日
  python3 crawl_xuangubao_pool.py --date 2026-03-11 --no-verify-ssl

修复记录（2026-07-21）：
  - limit_up_broken / super_stock：加 2 次重试 + 渐进式超时（30→60s）
  - yesterday_limit_up / limit_down：尝试补 sort_field/sort_type 参数
  - 失败池不阻塞整体流程，输出汇总到 stderr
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

import _repo_root  # noqa: F401
from core.db import init_db, upsert_xuangubao_pool_day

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
# 已知脆弱的池：需要额外参数或容易超时
#   - limit_up_broken / super_stock：偶发超时，加长 timeout + 重试
#   - yesterday_limit_up / limit_down：API 可能要求 sort_field/sort_type
FRAGILE_POOLS = {"limit_up_broken", "yesterday_limit_up", "super_stock", "limit_down"}
REQUEST_DELAY_SEC = 2
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _today_str() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _build_url(date_str: str, pool_name: str, variant: int = 0) -> str:
    """构造选股宝池子请求 URL。variant 用于重试时尝试不同参数组合。

    variant 0（默认）：date 为空时省略 date 参数
    variant 1：对脆池尝试补 date + sort_field=change_percent + sort_type=desc
    variant 2：对脆池只补 date，不加排序参数
    """
    today = datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")
    params = [f"pool_name={pool_name}"]

    if date_str != today or variant > 0:
        params.append(f"date={date_str}")

    if pool_name in FRAGILE_POOLS and variant == 1:
        params.append("sort_field=change_percent")
        params.append("sort_type=desc")

    return f"{BASE_URL}?{'&'.join(params)}"


def _fetch_pool(date_str: str, pool_name: str, verify_ssl: bool = True) -> list:
    """请求单池数据，返回 data 列表；失败返回空列表并打印错误。

    对已知脆池（FRAGILE_POOLS）使用渐进式重试：
      尝试 0：默认参数，timeout=30s
      尝试 1：补 sort 参数，timeout=60s
      尝试 2：仅补 date 参数，timeout=60s
    全部失败返回空列表。
    """
    is_fragile = pool_name in FRAGILE_POOLS
    max_attempts = 3 if is_fragile else 1
    last_error = None

    for attempt in range(max_attempts):
        url = _build_url(date_str, pool_name, variant=attempt)
        timeout = 60 if (is_fragile and attempt > 0) else 30
        req = Request(url, headers={"User-Agent": USER_AGENT})
        ctx = ssl.create_default_context()
        if not verify_ssl:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        try:
            with urlopen(req, timeout=timeout, context=ctx) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (URLError, HTTPError, json.JSONDecodeError) as e:
            last_error = str(e)
            if is_fragile and attempt < max_attempts - 1:
                print(
                    f"[{pool_name}] 尝试 {attempt + 1}/{max_attempts} 失败: {e}，重试...",
                    file=sys.stderr,
                )
                time.sleep(3)
                continue
            print(f"[{pool_name}] 请求失败: {e}", file=sys.stderr)
            return []
        except Exception as e:
            print(f"[{pool_name}] 未知错误: {e}", file=sys.stderr)
            return []

        code = data.get("code")
        msg = data.get("message", "")

        if code == 20000:
            return data.get("data") or []

        # 60210 = "参数不能填空" — 换参数重试
        if code == 60210 and is_fragile and attempt < max_attempts - 1:
            print(
                f"[{pool_name}] API 返回 code=60210 ({msg})，尝试变体重试...",
                file=sys.stderr,
            )
            time.sleep(2)
            continue

        print(
            f"[{pool_name}] 接口返回 code={code} message={msg}",
            file=sys.stderr,
        )
        return []

    # 全部尝试耗尽
    print(
        f"[{pool_name}] 全部 {max_attempts} 次尝试失败 (最后错误: {last_error})",
        file=sys.stderr,
    )
    return []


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
        if items:
            print(f"  [{pool_name}] {len(items)} 条", file=sys.stderr)
        elif pool_name in FRAGILE_POOLS:
            print(f"  [{pool_name}] 0 条（池可能不可用）", file=sys.stderr)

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
