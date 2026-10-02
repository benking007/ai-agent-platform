#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美股 ETF 目录入库，并回写 core_instruments。

表结构在 ``migrations/20261001_us_etf_basic.sql``。本脚本不执行 DDL，也不删除主数据。
不写 ``us_basic``，也不读取 ``us_daily_adj``。

用法（在 ``services/fin_data`` 下）::

    python3 crawl/crawl_us_etf.py --backfill
    python3 crawl/crawl_us_etf.py --nasdaq-path /tmp/nasdaqlisted.txt --other-path /tmp/otherlisted.txt --db-path /tmp/us.db

两份文件表头不对、或合格 ETF 为 0 时不写主表。缺结尾时间戳只更新拉到的代码，不对账。
``F`` / ``M`` 不写成 NASDAQ。新库 seed 不启用；生产开关见
``docs/runbooks/product-master.md``。不要对生产库从本机 agent 直接跑。
"""

from __future__ import annotations

import argparse
import json
import logging
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

try:
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    from . import _repo_root  # type: ignore  # noqa: F401

from core.nasdaq_etf_catalog import (
    DEFAULT_MIN_US_ETF_ROWS,
    NASDAQ_LISTED_URL,
    OTHER_LISTED_URL,
    apply_us_etf_plan,
    load_core_us_rows,
    load_owned_us_etf_symbols,
    merge_catalog_rows,
    parse_symbol_directory,
    persist_us_etf_basic,
    plan_us_etf_master,
)

LOGGER = logging.getLogger("crawl_us_etf")
BEIJING_TZ = timezone(timedelta(hours=8))
TextFetcher = Callable[[], tuple[str, str]]


def _now() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _batch_id() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y%m%d%H%M%S")


def _download_text(url: str, *, limit: int = 20_000_000) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "fin-data-etf-list/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = response.read(limit + 1)
    if len(payload) > limit:
        raise RuntimeError(f"catalog file exceeds {limit} bytes")
    try:
        return payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        return payload.decode("latin-1")


def _stopped(status: str, **extra: Any) -> dict[str, Any]:
    payload = {
        "ok": False,
        "mode": "nasdaq-catalog",
        "status": status,
        "fetched": 0,
        "wrote_master": False,
        "reconcile_applied": False,
        "deleted": 0,
        "master": {"deleted": 0},
    }
    payload.update(extra)
    return payload


def run_us_etf(
    *,
    apply_master: bool = True,
    db_path: Optional[str] = None,
    nasdaq_text: Optional[str] = None,
    other_text: Optional[str] = None,
    nasdaq_path: Optional[str] = None,
    other_path: Optional[str] = None,
    fetcher: Optional[TextFetcher] = None,
    min_rows: int = DEFAULT_MIN_US_ETF_ROWS,
) -> dict[str, Any]:
    """两份目录都要表头合格。任一失败都不写主表，也不碰港股。"""
    from core.db import get_connection

    try:
        if nasdaq_text is None or other_text is None:
            if nasdaq_path and other_path and nasdaq_text is None and other_text is None:
                with open(nasdaq_path, encoding="utf-8") as handle:
                    nasdaq_text = handle.read()
                with open(other_path, encoding="utf-8") as handle:
                    other_text = handle.read()
            elif fetcher is not None:
                nasdaq_text, other_text = fetcher()
            elif nasdaq_text is None and other_text is None:
                nasdaq_text = _download_text(NASDAQ_LISTED_URL)
                other_text = _download_text(OTHER_LISTED_URL)
    except Exception as exc:
        LOGGER.warning("nasdaq catalog download failed: %s", exc)
        return _stopped("download_failed", error=str(exc))

    if not nasdaq_text or not other_text:
        return _stopped("download_failed")

    nasdaq = parse_symbol_directory(nasdaq_text, "nasdaqlisted")
    other = parse_symbol_directory(other_text, "otherlisted")
    if nasdaq["status"] != "ok" or other["status"] != "ok":
        return _stopped(
            "header_mismatch",
            nasdaq_status=nasdaq["status"],
            other_status=other["status"],
            qualified=0,
        )
    merged, conflicts = merge_catalog_rows([*nasdaq["rows"], *other["rows"]])
    qualified = len(merged)
    if qualified <= 0:
        return _stopped(
            "no_qualified_rows",
            qualified=0,
            skipped_test=nasdaq["skipped_test"] + other["skipped_test"],
            skipped_digit=nasdaq["skipped_digit"] + other["skipped_digit"],
        )

    complete = bool(nasdaq["complete"] and other["complete"] and qualified >= int(min_rows))
    batch_id = _batch_id()
    cached_at = _now()
    conn = get_connection(db_path)
    try:
        cur = conn.cursor()
        owned = load_owned_us_etf_symbols(cur)
        written = persist_us_etf_basic(
            cur,
            conn,
            merged,
            batch_id=batch_id,
            publish=complete,
            cached_at=cached_at,
        )
        plan: dict[str, Any] = {
            "reconcile_applied": False,
            "reconcile_blocked": None,
            "stats": {"deleted": 0},
        }
        stats: dict[str, Any] = {"deleted": 0}
        if apply_master:
            core_rows = load_core_us_rows(cur)
            plan = plan_us_etf_master(
                merged,
                core_rows,
                ingest_complete=bool(nasdaq["complete"] and other["complete"]),
                previously_owned=owned,
                min_rows=min_rows,
            )
            stats = apply_us_etf_plan(cur, conn, plan)
    finally:
        conn.close()
    return {
        "ok": True,
        "mode": "nasdaq-catalog",
        "status": "complete" if nasdaq["complete"] and other["complete"] else "incomplete",
        "wrote_master": bool(apply_master),
        # legacy_crawl 只把 fetched / *_fetched 当成上游行数。
        # qualified 与 etf_written 不会被计入，缺 fetched 会被误判 upstream_empty。
        "fetched": qualified,
        "qualified": qualified,
        "conflicts": conflicts,
        "skipped_test": nasdaq["skipped_test"] + other["skipped_test"],
        "skipped_not_etf": nasdaq["skipped_not_etf"] + other["skipped_not_etf"],
        "skipped_digit": nasdaq["skipped_digit"] + other["skipped_digit"],
        "etf_written": written,
        "published": complete,
        "batch_id": batch_id,
        "reconcile_applied": bool(plan.get("reconcile_applied")),
        "reconcile_blocked": plan.get("reconcile_blocked"),
        "master": stats,
        "deleted": 0,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Nasdaq 目录入库美股 ETF 并回写产品档案")
    parser.add_argument("--backfill", action="store_true", help="下载两份符号目录并回写")
    parser.add_argument("--nasdaq-path", default=None, help="本地 nasdaqlisted.txt")
    parser.add_argument("--other-path", default=None, help="本地 otherlisted.txt")
    parser.add_argument(
        "--no-apply-master",
        dest="apply_master",
        action="store_false",
        help="只写 us_etf_basic，不改 core_instruments",
    )
    parser.add_argument("--db-path", default=None, help="SQLite 路径。生产不要从 agent 调用")
    parser.add_argument("--min-rows", type=int, default=DEFAULT_MIN_US_ETF_ROWS)
    parser.set_defaults(apply_master=True)
    args = parser.parse_args(argv)
    try:
        summary = run_us_etf(
            apply_master=args.apply_master,
            db_path=args.db_path,
            nasdaq_path=args.nasdaq_path,
            other_path=args.other_path,
            min_rows=args.min_rows,
        )
    except Exception as exc:
        LOGGER.exception("US ETF catalog crawl failed")
        print(json.dumps({"ok": False, "error": str(exc), "deleted": 0}, ensure_ascii=False))
        return 1
    print(json.dumps(summary, ensure_ascii=False, default=str))
    if summary.get("status") in {"header_mismatch", "no_qualified_rows", "download_failed"}:
        return 1
    if not summary.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
