#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美股基础信息分页入库，并回写 core_instruments。

表结构在 ``migrations/20261001_us_basic.sql``。本脚本不执行 DDL，也不删除主数据。

用法（在 ``services/fin_data`` 下）::

    python3 crawl/crawl_us_basic.py --backfill
    python3 crawl/crawl_us_basic.py --backfill --db-path /tmp/us.db
    python3 crawl/crawl_us_basic.py --apply-only --db-path /tmp/us.db

``--backfill`` 拉全量分页。最后一页变短才算完整；完整且行数达到
``--min-rows`` 才把不在快照里的合格美股标成 unclassified。
数字代码每次 apply 都隔离。

venue 另外用 ``us_daily_adj`` 补齐：入参只查 ``exchange=NAS|NYS|OTC``，
再按 ``trade_date`` 无过滤翻一页，读输出列 ``exchange``。``ARC`` 收成 NYSEARCA。
AMEX / BATS / IEX 不作为查询键。查不到的代码不写 NASDAQ。
``--no-venue`` 跳过这一步。不要对生产库从本机 agent 直接跑。
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

try:
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    from . import _repo_root  # type: ignore  # noqa: F401

from core.us_product_master import (
    DEFAULT_MIN_AUTHORITATIVE_ROWS,
    DOCUMENTED_FIELDS,
    EXTENDED_FIELDS,
    UNMAPPED_US_VENUES,
    US_BASIC_PAGE_SIZE,
    US_DAILY_ADJ_ALL,
    US_DAILY_ADJ_VENUE_FIELDS,
    apply_us_master_plan,
    collect_us_daily_adj_venues,
    load_core_us_rows,
    load_published_us_basic,
    normalize_us_basic_row,
    overlay_us_venues,
    persist_us_basic,
    plan_us_master,
    recent_us_session_dates,
)

LOGGER = logging.getLogger("crawl_us_basic")
BEIJING_TZ = timezone(timedelta(hours=8))
PageFetcher = Callable[[int, int, str], list[dict[str, Any]]]


class UpstreamFieldsRejected(RuntimeError):
    """第一页扩展字段被上游拒绝，改用文档列重试。"""


def _now() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _batch_id() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y%m%d%H%M%S")


def _signature(rows: list[dict[str, Any]]) -> tuple[str, ...]:
    codes = []
    for row in rows:
        raw = row.get("ts_code") or row.get("symbol") or row.get("code") or ""
        codes.append(str(raw).strip().upper())
    return tuple(codes)


def _paginate_fields(
    fetch_page: PageFetcher,
    page_size: int,
    max_pages: int,
    fields: str,
) -> tuple[list[dict[str, Any]], str]:
    collected: list[dict[str, Any]] = []
    seen: set[str] = set()
    previous: Optional[tuple[str, ...]] = None
    offset = 0
    for page_index in range(max_pages):
        chunk = list(fetch_page(offset, page_size, fields) or [])
        if not chunk:
            status = "complete" if collected else "empty"
            return collected, status
        signature = _signature(chunk)
        if previous is not None and signature == previous:
            LOGGER.error("us_basic offset ignored at offset=%s", offset)
            return collected, "incomplete"
        previous = signature
        for row in chunk:
            key = str(row.get("ts_code") or row.get("symbol") or row.get("code") or "")
            key = key.strip().upper()
            if not key or key in seen:
                continue
            seen.add(key)
            collected.append(row)
        if len(chunk) < page_size:
            return collected, "complete"
        offset += len(chunk)
        if page_index == max_pages - 1:
            return collected, "incomplete"
    return collected, "incomplete"


def paginate_us_basic(
    fetch_page: PageFetcher,
    *,
    page_size: int = US_BASIC_PAGE_SIZE,
    max_pages: int = 40,
    field_sets: tuple[str, ...] = (EXTENDED_FIELDS, DOCUMENTED_FIELDS),
) -> tuple[list[dict[str, Any]], str]:
    """从 offset=0 向后翻页。扩展字段被拒时，用官方列重拉。"""
    last_error: Optional[Exception] = None
    for fields in field_sets:
        try:
            return _paginate_fields(fetch_page, page_size, max_pages, fields)
        except UpstreamFieldsRejected as exc:
            last_error = exc
            LOGGER.info("us_basic fields rejected, retry without extras: %s", exc)
            continue
    if last_error:
        raise last_error
    return [], "empty"


def production_fetch_page(offset: int, limit: int, fields: str) -> list[dict[str, Any]]:
    """Tushare us_basic 单页。ttl=0，避免把半页缓存当成全量。"""
    from clients.tushare_client_pool import call as tushare_call
    from routes.tushare.routes_util import df_to_records

    try:
        frame = tushare_call(
            "us_basic",
            offset=str(offset),
            limit=str(limit),
            fields=fields,
            ttl=0,
        )
    except Exception as exc:
        if offset == 0 and fields != DOCUMENTED_FIELDS:
            raise UpstreamFieldsRejected(str(exc)) from exc
        raise
    return [row for row in df_to_records(frame) if isinstance(row, dict)]


def _venue_summary(status: str, **extra: Any) -> dict[str, Any]:
    payload = {
        "status": status,
        "source": "us_daily_adj",
        "assigned": 0,
        "conflicts": 0,
        "gaps": list(UNMAPPED_US_VENUES),
    }
    payload.update(extra)
    payload["gaps"] = list(UNMAPPED_US_VENUES)
    return payload


def venue_query_kwargs(exchange: str, offset: int, limit: int, trade_date: str) -> dict[str, Any]:
    """NAS/NYS/OTC 才传 exchange。ALL 只留 trade_date，避免把哨兵发给上游。"""
    kwargs: dict[str, Any] = {
        "trade_date": trade_date,
        "offset": str(offset),
        "limit": str(limit),
        "ttl": 0,
    }
    if exchange and exchange != US_DAILY_ADJ_ALL:
        kwargs["exchange"] = exchange
    return kwargs


def production_fetch_venue_page(
    exchange: str,
    offset: int,
    limit: int,
    trade_date: str,
) -> list[dict[str, Any]]:
    """拉一页复权日线。查询键或输出列 exchange 才是 venue，不猜交易所。"""
    from clients.tushare_client_pool import call as tushare_call
    from routes.tushare.routes_util import df_to_records

    kwargs = venue_query_kwargs(exchange, offset, limit, trade_date)
    try:
        frame = tushare_call("us_daily_adj", fields=US_DAILY_ADJ_VENUE_FIELDS, **kwargs)
    except Exception:
        frame = tushare_call("us_daily_adj", **kwargs)
    return [row for row in df_to_records(frame) if isinstance(row, dict)]


def production_resolve_venues() -> tuple[dict[str, str], dict[str, Any]]:
    """从最近一个有成交的纽约工作日收集 venue。全空就再往前试，不发明 venue。"""
    import time

    last = _venue_summary("empty")
    for trade_date in recent_us_session_dates():
        def fetch(exchange: str, offset: int, limit: int, td: str = trade_date) -> list[dict[str, Any]]:
            if offset:
                time.sleep(0.25)
            return production_fetch_venue_page(exchange, offset, limit, td)

        venues, meta = collect_us_daily_adj_venues(fetch, trade_date=trade_date)
        if int(meta.get("positive_rows") or 0) > 0:
            return venues, meta
        last = meta
    return {}, last


def _attach_venues(
    records: list[dict[str, Any]],
    *,
    with_venue: bool,
    fetcher: Optional[PageFetcher],
    venue_fetcher: Optional[Callable[[], tuple[dict[str, str], dict[str, Any]]]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """测试传入 us_basic fetcher 时不打生产 venue。显式 venue_fetcher 或生产路径才查。"""
    if not with_venue:
        return records, _venue_summary("skipped")
    if venue_fetcher is None and fetcher is not None:
        return records, _venue_summary("skipped")
    try:
        if venue_fetcher is not None:
            venues, meta = venue_fetcher()
        else:
            venues, meta = production_resolve_venues()
        return overlay_us_venues(records, venues or {}), dict(meta)
    except Exception as exc:  # noqa: BLE001 — venue 失败不能挡住 us_basic 入库
        LOGGER.warning("us venue fetch failed: %s", exc)
        return records, _venue_summary("failed", error=str(exc))


def _normalize_all(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized = []
    for row in rows:
        item = normalize_us_basic_row(row)
        if item is not None:
            normalized.append(item)
    return normalized


def run_us_basic(
    *,
    full: bool = True,
    apply_master: bool = True,
    apply_only: bool = False,
    db_path: Optional[str] = None,
    fetcher: Optional[PageFetcher] = None,
    venue_fetcher: Optional[Callable[[], tuple[dict[str, str], dict[str, Any]]]] = None,
    with_venue: bool = True,
    min_rows: int = DEFAULT_MIN_AUTHORITATIVE_ROWS,
    page_size: int = US_BASIC_PAGE_SIZE,
    publish_floor: Optional[int] = None,
) -> dict[str, Any]:
    """拉全量或只重放已发布快照，再回写主数据。

    ``publish_floor`` 默认跟 ``min_rows``。测试可以单独把它放低。
    """
    del full  # 美股基础列表没有安全的增量口径，入口保留是为了对齐 hk_basic。
    from core.db import get_connection

    floor = min_rows if publish_floor is None else publish_floor
    if apply_only:
        conn = get_connection(db_path)
        try:
            cur = conn.cursor()
            records = load_published_us_basic(cur)
            core_rows = load_core_us_rows(cur) if apply_master else []
            plan = plan_us_master(
                records,
                core_rows,
                ingest_complete=True,
                min_authoritative_rows=min_rows,
            )
            stats = apply_us_master_plan(cur, conn, plan) if apply_master else plan["stats"]
        finally:
            conn.close()
        fetched = len(records)
        blocked = plan["reconcile_blocked"]
        return {
            "ok": fetched > 0 and not blocked,
            "mode": "apply-only",
            "fetched": fetched,
            "status": "published" if fetched else "empty",
            "reconcile_applied": plan["reconcile_applied"],
            "reconcile_blocked": blocked,
            "master": stats,
            "venue": _venue_summary("skipped"),
            "deleted": 0,
        }

    fetch_page = fetcher or production_fetch_page
    raw_rows, status = paginate_us_basic(fetch_page, page_size=page_size)
    records = _normalize_all(raw_rows)
    records, venue_meta = _attach_venues(
        records,
        with_venue=with_venue,
        fetcher=fetcher,
        venue_fetcher=venue_fetcher,
    )
    accepted_count = sum(1 for record in records if record.get("accepted"))
    # 用合格行数而不是含数字代码的总行数，避免一页垃圾把上一份好快照作废。
    publish = status == "complete" and accepted_count >= floor
    batch_id = _batch_id()
    cached_at = _now()
    conn = get_connection(db_path)
    try:
        cur = conn.cursor()
        written = persist_us_basic(
            cur,
            conn,
            records,
            batch_id=batch_id,
            publish=publish,
            cached_at=cached_at,
        )
        plan: dict[str, Any] = {
            "reconcile_applied": False,
            "reconcile_blocked": None,
            "stats": {},
        }
        stats: dict[str, Any] = {}
        # 上游零行时不动主表。空响应不能顺便把数字代码打成隔离。
        if apply_master and records:
            core_rows = load_core_us_rows(cur)
            plan = plan_us_master(
                records,
                core_rows,
                ingest_complete=status == "complete",
                min_authoritative_rows=min_rows,
            )
            stats = apply_us_master_plan(cur, conn, plan)
        elif apply_master:
            plan["reconcile_blocked"] = "empty_upstream"
    finally:
        conn.close()
    blocked = plan.get("reconcile_blocked")
    ok = status == "complete" and len(raw_rows) > 0 and blocked is None
    return {
        "ok": ok,
        "mode": "backfill",
        "fetched": len(raw_rows),
        "normalized": len(records),
        "written": written,
        "status": status,
        "published": publish,
        "batch_id": batch_id,
        "reconcile_applied": bool(plan.get("reconcile_applied")),
        "reconcile_blocked": blocked,
        "master": stats,
        "venue": venue_meta,
        "deleted": 0,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="美股 us_basic 分页入库并回写产品档案")
    parser.add_argument(
        "--backfill",
        "--full",
        dest="full",
        action="store_true",
        help="拉全量 us_basic（这是唯一口径）",
    )
    parser.add_argument(
        "--no-apply-master",
        dest="apply_master",
        action="store_false",
        help="只写 us_basic，不改 core_instruments",
    )
    parser.add_argument(
        "--apply-only",
        action="store_true",
        help="不访问 Tushare，重放最近一次已发布快照",
    )
    parser.add_argument("--db-path", default=None, help="SQLite 路径。生产不要从 agent 调用")
    parser.add_argument(
        "--min-rows",
        type=int,
        default=DEFAULT_MIN_AUTHORITATIVE_ROWS,
        help="权威行数低于此值时不对账过期美股",
    )
    parser.add_argument("--page-size", type=int, default=US_BASIC_PAGE_SIZE)
    parser.add_argument(
        "--no-venue",
        dest="with_venue",
        action="store_false",
        help="不调用 us_daily_adj。没有 us_basic.exchange 的行保持空 venue",
    )
    parser.set_defaults(apply_master=True, with_venue=True)
    args = parser.parse_args(argv)
    try:
        summary = run_us_basic(
            full=True,
            apply_master=args.apply_master,
            apply_only=args.apply_only,
            db_path=args.db_path,
            min_rows=args.min_rows,
            page_size=args.page_size,
            with_venue=args.with_venue,
        )
    except Exception as exc:
        LOGGER.exception("US basic crawl failed")
        print(json.dumps({"ok": False, "fetched": 0, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(summary, ensure_ascii=False, default=str))
    if summary.get("status") == "incomplete":
        return 1
    if not summary.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
