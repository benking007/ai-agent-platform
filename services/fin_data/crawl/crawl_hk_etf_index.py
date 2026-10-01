#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""港股 ETF / 指数入库，并回写 core_instruments。

表结构在 ``migrations/20261001_hk_etf_index.sql``。本脚本不执行 DDL，也不删除主数据。

用法（在 ``services/fin_data`` 下）::

    python3 crawl/crawl_hk_etf_index.py --backfill
    python3 crawl/crawl_hk_etf_index.py --backfill --db-path /tmp/hk.db
    python3 crawl/crawl_hk_etf_index.py --apply-only --db-path /tmp/hk.db

``hk_basic`` 拉 L/D/P。只有显式类型令牌才进入 ETF / 指数。``index_basic`` 探测
HK/HKEX/HI。``index_global`` 文档里的 HSI/HKTECH/HKAH 作为种子写入，不触发对账。
调度默认关闭。不要对生产库从本机 agent 直接跑。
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

from core.hk_product_master import (
    DEFAULT_MIN_HK_ETF_ROWS,
    DEFAULT_MIN_HK_INDEX_ROWS,
    HK_BASIC_DOCUMENTED_FIELDS,
    HK_BASIC_EXTENDED_FIELDS,
    INDEX_BASIC_FIELDS,
    INDEX_BASIC_PROBE_MARKETS,
    apply_hk_master_plan,
    index_global_hk_seed_rows,
    index_probe_kept,
    load_core_hk_rows,
    load_published_hk_products,
    persist_hk_etf_basic,
    persist_hk_index_basic,
    plan_hk_master,
    split_hk_basic_products,
    upstream_gaps,
)

LOGGER = logging.getLogger("crawl_hk_etf_index")
BEIJING_TZ = timezone(timedelta(hours=8))
HkFetcher = Callable[[str, str], list[dict[str, Any]]]
IndexFetcher = Callable[[str, str], list[dict[str, Any]]]
HK_LIST_STATUSES = ("L", "D", "P")


class UpstreamFieldsRejected(RuntimeError):
    """扩展字段被上游拒绝，改用 hk_basic 文档列重试。"""


class IndexMarketRejected(RuntimeError):
    """index_basic 不接受这个 market，或本次探测失败。"""


def _now() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _batch_id() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y%m%d%H%M%S")


def _records(frame: Any) -> list[dict[str, Any]]:
    from routes.tushare.routes_util import df_to_records

    return [row for row in df_to_records(frame) if isinstance(row, dict)]


def fetch_hk_basic_universe(
    fetch_status: HkFetcher,
    fields: str,
) -> tuple[list[dict[str, Any]], str]:
    """按上市状态各拉一次。L 失败或 D/P 失败时快照不算完整。"""
    collected: list[dict[str, Any]] = []
    failed: list[str] = []
    for status in HK_LIST_STATUSES:
        try:
            chunk = list(fetch_status(status, fields) or [])
        except UpstreamFieldsRejected:
            raise
        except Exception as exc:
            LOGGER.warning("hk_basic list_status=%s failed: %s", status, exc)
            failed.append(status)
            continue
        for row in chunk:
            item = dict(row)
            if not item.get("list_status"):
                item["list_status"] = status
            collected.append(item)
    if "L" in failed:
        return collected, "incomplete"
    if not collected:
        return [], "empty" if not failed else "incomplete"
    if failed:
        return collected, "incomplete"
    return collected, "complete"


def fetch_hk_basic_with_fallback(fetch_status: HkFetcher) -> tuple[list[dict[str, Any]], str]:
    try:
        return fetch_hk_basic_universe(fetch_status, HK_BASIC_EXTENDED_FIELDS)
    except UpstreamFieldsRejected as exc:
        LOGGER.info("hk_basic extended fields rejected, retry documented columns: %s", exc)
        return fetch_hk_basic_universe(fetch_status, HK_BASIC_DOCUMENTED_FIELDS)


def fetch_index_probes(
    fetch_market: IndexFetcher,
) -> tuple[list[dict[str, Any]], str, list[dict[str, str]]]:
    """探测 HK/HKEX/HI。未知市场记下来，不让 A 股指数混进港股。"""
    kept: list[dict[str, Any]] = []
    notes: list[dict[str, str]] = []
    reached = False
    truncated = False
    for market in INDEX_BASIC_PROBE_MARKETS:
        try:
            raw = list(fetch_market(market, INDEX_BASIC_FIELDS) or [])
        except IndexMarketRejected as exc:
            notes.append({"market": market, "error": str(exc)})
            continue
        except Exception as exc:
            notes.append({"market": market, "error": str(exc)})
            continue
        reached = True
        normalized, state = index_probe_kept(raw)
        if state == "filter_ignored":
            notes.append({"market": market, "error": "filter_ignored"})
            continue
        if state == "truncated":
            truncated = True
            notes.append({"market": market, "error": "truncated"})
        kept.extend(normalized)
    if not reached:
        return kept, "probe_rejected", notes
    # 任一市场报错或打满 8000 行，都不能把「没出现」理解成退市。
    if truncated or any(note.get("error") != "filter_ignored" for note in notes):
        return kept, "incomplete", notes
    return kept, "complete", notes


def production_hk_fetcher(list_status: str, fields: str) -> list[dict[str, Any]]:
    from clients.tushare_client_pool import call as tushare_call

    try:
        frame = tushare_call("hk_basic", list_status=list_status, fields=fields, ttl=0)
    except Exception as exc:
        if fields != HK_BASIC_DOCUMENTED_FIELDS:
            raise UpstreamFieldsRejected(str(exc)) from exc
        raise
    return _records(frame)


def production_index_fetcher(market: str, fields: str) -> list[dict[str, Any]]:
    from clients.tushare_client_pool import call as tushare_call

    try:
        frame = tushare_call("index_basic", market=market, fields=fields, ttl=0)
    except Exception as exc:
        message = str(exc)
        if "field" in message.lower() or "参数" in message:
            try:
                frame = tushare_call("index_basic", market=market, ttl=0)
            except Exception as retry_exc:
                raise IndexMarketRejected(str(retry_exc)) from retry_exc
        else:
            raise IndexMarketRejected(message) from exc
    return _records(frame)


def _accepted(rows: list[dict[str, Any]], *, coverage: Optional[str] = None) -> int:
    count = 0
    for row in rows:
        if not row.get("accepted"):
            continue
        if coverage is not None and row.get("coverage") != coverage:
            continue
        count += 1
    return count


def run_hk_etf_index(
    *,
    full: bool = True,
    apply_master: bool = True,
    apply_only: bool = False,
    db_path: Optional[str] = None,
    hk_fetcher: Optional[HkFetcher] = None,
    index_fetcher: Optional[IndexFetcher] = None,
    min_etf_rows: int = DEFAULT_MIN_HK_ETF_ROWS,
    min_index_rows: int = DEFAULT_MIN_HK_INDEX_ROWS,
    include_doc_seed: bool = True,
) -> dict[str, Any]:
    """拉港股列表和指数探测，回写主数据。``full`` 只为对齐 hk_basic 入口。"""
    del full
    from core.db import get_connection

    if apply_only:
        conn = get_connection(db_path)
        try:
            cur = conn.cursor()
            etf_rows, index_rows = load_published_hk_products(cur)
            core_rows = load_core_hk_rows(cur) if apply_master else []
            plan = plan_hk_master(
                etf_rows,
                index_rows,
                core_rows,
                etf_ingest_complete=len(etf_rows) >= min_etf_rows,
                index_ingest_complete=_accepted(index_rows, coverage="full_list") >= min_index_rows,
                min_etf_rows=min_etf_rows,
                min_index_rows=min_index_rows,
            )
            stats = apply_hk_master_plan(cur, conn, plan) if apply_master and (etf_rows or index_rows) else plan["stats"]
        finally:
            conn.close()
        blocked = plan["etf_reconcile_blocked"] or plan["index_reconcile_blocked"]
        return {
            "ok": bool(etf_rows or index_rows) and plan["etf_reconcile_blocked"] != "incomplete_snapshot",
            "mode": "apply-only",
            "fetched_hk": len(etf_rows),
            "fetched_index": len(index_rows),
            "status": "published" if (etf_rows or index_rows) else "empty",
            "etf_reconcile_applied": plan["etf_reconcile_applied"],
            "index_reconcile_applied": plan["index_reconcile_applied"],
            "etf_reconcile_blocked": plan["etf_reconcile_blocked"],
            "index_reconcile_blocked": plan["index_reconcile_blocked"],
            "reconcile_blocked": blocked,
            "master": stats,
            "deleted": 0,
            "upstream_gaps": list(upstream_gaps()),
        }

    hk_fetch = hk_fetcher or production_hk_fetcher
    index_fetch = index_fetcher or production_index_fetcher
    raw_hk, hk_status = fetch_hk_basic_with_fallback(hk_fetch)
    etf_rows, listing_index_rows, explicit_type = split_hk_basic_products(raw_hk)
    probed_rows, index_status, probe_notes = fetch_index_probes(index_fetch)
    if hk_status == "empty":
        return {
            "ok": False,
            "mode": "backfill",
            "fetched_hk": 0,
            "fetched_index": len(probed_rows),
            "status": "empty",
            "index_status": index_status,
            "index_probe_notes": probe_notes,
            "etf_reconcile_applied": False,
            "index_reconcile_applied": False,
            "etf_reconcile_blocked": "empty_upstream",
            "index_reconcile_blocked": "empty_upstream",
            "master": {"deleted": 0},
            "deleted": 0,
            "upstream_gaps": list(upstream_gaps()),
        }

    seed_rows = index_global_hk_seed_rows() if include_doc_seed else []
    index_rows = [*probed_rows, *listing_index_rows, *seed_rows]

    etf_block = None
    if hk_status == "complete" and not explicit_type:
        etf_block = "no_explicit_type"
    index_block = "probe_rejected" if index_status == "probe_rejected" else None

    publish_etf = (
        hk_status == "complete"
        and explicit_type
        and _accepted(etf_rows) >= min_etf_rows
    )
    publish_index = index_status == "complete" and _accepted(probed_rows, coverage="full_list") >= min_index_rows
    batch_id = _batch_id()
    cached_at = _now()
    conn = get_connection(db_path)
    try:
        cur = conn.cursor()
        etf_written = persist_hk_etf_basic(
            cur,
            conn,
            etf_rows,
            batch_id=batch_id,
            publish=publish_etf,
            cached_at=cached_at,
        )
        index_written = persist_hk_index_basic(
            cur,
            conn,
            index_rows,
            batch_id=batch_id,
            publish=publish_index,
            cached_at=cached_at,
        )
        plan: dict[str, Any] = {
            "etf_reconcile_applied": False,
            "index_reconcile_applied": False,
            "etf_reconcile_blocked": etf_block,
            "index_reconcile_blocked": index_block,
            "stats": {},
        }
        stats: dict[str, Any] = {"deleted": 0}
        # 拉到一部分也回写这一部分。空响应在上面已经返回，不会进到这里。
        if apply_master and hk_status in {"complete", "incomplete"}:
            core_rows = load_core_hk_rows(cur)
            plan = plan_hk_master(
                etf_rows,
                index_rows,
                core_rows,
                etf_ingest_complete=hk_status == "complete" and explicit_type,
                index_ingest_complete=index_status == "complete",
                etf_block_reason=etf_block,
                index_block_reason=index_block,
                min_etf_rows=min_etf_rows,
                min_index_rows=min_index_rows,
            )
            stats = apply_hk_master_plan(cur, conn, plan)
    finally:
        conn.close()

    ok = hk_status == "complete" and len(raw_hk) > 0
    return {
        "ok": ok,
        "mode": "backfill",
        "fetched_hk": len(raw_hk),
        "fetched_index": len(probed_rows),
        "etf_normalized": len(etf_rows),
        "index_normalized": len(index_rows),
        "explicit_type": explicit_type,
        "etf_written": etf_written,
        "index_written": index_written,
        "status": hk_status,
        "index_status": index_status,
        "index_probe_notes": probe_notes,
        "published_etf": publish_etf,
        "published_index": publish_index,
        "batch_id": batch_id,
        "etf_reconcile_applied": bool(plan.get("etf_reconcile_applied")),
        "index_reconcile_applied": bool(plan.get("index_reconcile_applied")),
        "etf_reconcile_blocked": plan.get("etf_reconcile_blocked"),
        "index_reconcile_blocked": plan.get("index_reconcile_blocked"),
        "master": stats,
        "deleted": 0,
        "upstream_gaps": list(upstream_gaps()),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="港股 ETF / 指数入库并回写产品档案")
    parser.add_argument(
        "--backfill",
        "--full",
        dest="full",
        action="store_true",
        help="拉取全部 hk_basic 状态，并探测港股指数",
    )
    parser.add_argument(
        "--no-apply-master",
        dest="apply_master",
        action="store_false",
        help="只写镜像表，不改 core_instruments",
    )
    parser.add_argument(
        "--apply-only",
        action="store_true",
        help="不访问 Tushare，重放最近一次已发布快照和文档种子",
    )
    parser.add_argument("--db-path", default=None, help="SQLite 路径。生产不要从 agent 调用")
    parser.add_argument("--min-etf-rows", type=int, default=DEFAULT_MIN_HK_ETF_ROWS)
    parser.add_argument("--min-index-rows", type=int, default=DEFAULT_MIN_HK_INDEX_ROWS)
    parser.set_defaults(apply_master=True, full=True)
    args = parser.parse_args(argv)
    try:
        summary = run_hk_etf_index(
            full=True,
            apply_master=args.apply_master,
            apply_only=args.apply_only,
            db_path=args.db_path,
            min_etf_rows=args.min_etf_rows,
            min_index_rows=args.min_index_rows,
        )
    except Exception as exc:
        LOGGER.exception("HK ETF/index crawl failed")
        print(json.dumps({"ok": False, "error": str(exc), "deleted": 0}, ensure_ascii=False))
        return 1
    print(json.dumps(summary, ensure_ascii=False, default=str))
    if summary.get("status") in {"incomplete", "empty"}:
        return 1
    if not summary.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
