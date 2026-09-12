#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
同花快讯查询 API：提供 HTTP 服务与命令行查询。

HTTP 服务（需安装 fastapi、uvicorn）：
  python3 -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

命令行查询（不依赖 FastAPI）：
  python3 -m app.main list 2026-03-11
  python3 -m app.main range 2026-03-10 2026-03-11
  python3 -m app.main premarket 2026-03-11
  python3 -m app.main search 原油 --limit 5
  python3 -m app.main latest --limit 10
  python3 -m app.main get 4072827
  python3 -m app.main dates
"""

import argparse
import json
import os
import sys

from core.db import (
    count_by_date,
    get_by_id,
    get_latest,
    list_by_date,
    list_by_date_range,
    list_dates,
    list_premarket,
    search,
)

# 尝试导入 FastAPI，未安装时仅提供 CLI。
try:
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


def _serialize_item(item: dict) -> dict:
    """对外输出时统一字段名（保留 createTime/updateTime）。"""
    return item


def cli_list(date_str: str) -> None:
    data = list_by_date(date_str)
    print(json.dumps({"date": date_str, "count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_range(start: str, end: str) -> None:
    data = list_by_date_range(start, end)
    print(json.dumps({"start": start, "end": end, "count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_premarket(date_str: str) -> None:
    data = list_premarket(date_str)
    print(json.dumps({"date": date_str, "premarket_count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_search(keyword: str, limit: int) -> None:
    data = search(keyword, limit=limit)
    print(json.dumps({"keyword": keyword, "count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_latest(limit: int) -> None:
    data = get_latest(limit=limit)
    print(json.dumps({"count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_get(flash_id: int) -> None:
    item = get_by_id(flash_id)
    if item is None:
        print(json.dumps({"error": "not_found", "id": flash_id}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(item, ensure_ascii=False, indent=2))


def cli_dates() -> None:
    dates = list_dates()
    print(json.dumps({"dates": dates, "count": len(dates)}, ensure_ascii=False, indent=2))


def main() -> int:
    ap = argparse.ArgumentParser(description="同花快讯查询 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="按日期查询")
    p_list.add_argument("date", help="YYYY-MM-DD")
    p_list.set_defaults(fn=lambda a: cli_list(a.date))

    p_range = sub.add_parser("range", help="按日期范围查询")
    p_range.add_argument("start", help="起始日期 YYYY-MM-DD")
    p_range.add_argument("end", help="结束日期 YYYY-MM-DD")
    p_range.set_defaults(fn=lambda a: cli_range(a.start, a.end))

    p_pre = sub.add_parser("premarket", help="盘前快讯")
    p_pre.add_argument("date", help="YYYY-MM-DD")
    p_pre.set_defaults(fn=lambda a: cli_premarket(a.date))

    p_search = sub.add_parser("search", help="关键词搜索")
    p_search.add_argument("keyword", help="关键词")
    p_search.add_argument("--limit", type=int, default=100, help="最多条数")
    p_search.set_defaults(fn=lambda a: cli_search(a.keyword, a.limit))

    p_latest = sub.add_parser("latest", help="最新 N 条")
    p_latest.add_argument("--limit", type=int, default=20, help="条数")
    p_latest.set_defaults(fn=lambda a: cli_latest(a.limit))

    p_get = sub.add_parser("get", help="按 id 查询单条")
    p_get.add_argument("flash_id", type=int, metavar="id", help="快讯 id")
    p_get.set_defaults(fn=lambda a: cli_get(a.flash_id))

    p_dates = sub.add_parser("dates", help="已有数据日期列表")
    p_dates.set_defaults(fn=lambda a: cli_dates())

    args = ap.parse_args()
    args.fn(args)
    return 0


# --------------- FastAPI 应用（可选） ---------------

if HAS_FASTAPI:
    # 这些导入同时保留 app.main 的历史符号，避免外部调用方因拆分失效。
    from app.error_contract import install_validation_error_handler
    from app.http_security import (
        FIN_DATA_TOKEN,
        _COOKIE_NAME,
        _HEADER_NAME,
        _LOGIN_HTML,
        _TOKEN_FILE,
        _TRUSTED_IPS,
        _api_logger,
        _auth_middleware,
        _auth_ok,
        _cookie_secure,
        _global_exception_handler,
        _is_localhost,
        _load_or_create_token,
        install_http_security,
    )
    from app.lifecycle import install_lifecycle
    from app.param_compat import install_param_compat
    from app.request_stats import (
        _request_stats,
        _stat_start,
        count_requests,
        install_request_stats,
        reset_stats,
        usage_stats,
    )
    from app.router_registry import _root_status, register_routers
    from core._runtime_state import startup_status as _startup_status

    app = FastAPI(
        title="财经数据查询",
        description="快讯检索 / 盘前快讯与定时任务管理",
    )

    # OnePage assets must stay ahead of all included routers.
    app.mount(
        "/onepage/static",
        StaticFiles(
            directory=os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "onepage",
                "static",
            )
        ),
        name="onepage-static",
    )

    install_request_stats(app)
    install_http_security(app)
    _cron_available = register_routers(app)
    install_param_compat(app)
    install_validation_error_handler(app)
    startup, shutdown = install_lifecycle(app, _cron_available)


if __name__ == "__main__":
    exit(main())
