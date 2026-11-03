#!/usr/bin/env python3
"""Collect the full current A-share inventory in resumable anonymous batches.

Examples:
  python crawl/crawl_kaipanla.py --date 2026-11-02 --dataset members
  python crawl/crawl_kaipanla.py --dataset tags
  python crawl/crawl_kaipanla.py --max-stocks 100 --max-requests 300
  python crawl/crawl_kaipanla.py --dataset stock_profile --symbol 600570 --date 2026-11-03

No date: use the A-share trade calendar and last closed session. Auction's
upstream method has no documented historical parameter: a date mismatch fails
closed rather than relabeling today's bid as history.
"""
from __future__ import annotations

import argparse
import json
import sys

if __package__:
    from . import _repo_root  # noqa: F401
else:
    import _repo_root  # noqa: F401

from kaipanla.health import monitor
from kaipanla.client import Client
from kaipanla.registry import DATASETS, STOCK_DIRECT_DATASETS, UNDATED_DATASETS, tag_scope, validate_date, validate_scope
from kaipanla.service import Service, calendar_date, configured_scopes, enabled
from kaipanla.full_market import collect_full_market, queue_status
from kaipanla.universe import coverage_report


def collect(service, *, dataset=None, requested_date=None, max_pages=50, plate_id=None, tag_id=None, symbol=None):
    validate_date(requested_date)
    if bool(plate_id) != bool(tag_id) or (tag_id and dataset not in {None, "tag_stocks"}):
        raise ValueError("plate_id_and_tag_id_require_tag_stocks")
    if symbol is not None:
        if dataset not in STOCK_DIRECT_DATASETS | {"auction"} or plate_id or tag_id:
            raise ValueError("symbol_requires_individual_stock_dataset")
        scopes = [(dataset, validate_scope(dataset, symbol))]
    else:
        scopes = [("tag_stocks", tag_scope(plate_id, tag_id))] if tag_id else [(d, s) for d, s in configured_scopes() if dataset is None or d == dataset]
    if not scopes:
        return {"status": "not_configured", "reason_code": "no_configured_scopes", "items": []}, 1
    if not enabled():
        return {"status": "disabled", "reason_code": "source_disabled", "items": []}, 0
    owner = service.store.acquire()
    if owner is None:
        return {"status": "busy", "reason_code": "collector_lease_busy", "items": []}, 1
    items = []
    try:
        day = requested_date or calendar_date(service.store)
        for key, scope in scopes:
            if not service.store.renew(owner):
                return {"status": "partial", "reason_code": "collector_lease_lost", "items": items}, 1
            if key not in UNDATED_DATASETS and day is None:
                service.store.record(key, scope, None, state="failed", reason_code="calendar_unavailable", reason="交易日历不可用，请补齐日历或显式指定日期")
                items.append({"dataset": key, "scope": scope, "available": False, "reason_code": "calendar_unavailable"})
                continue
            result = service.refresh(key, scope, None if key in UNDATED_DATASETS else day, max_pages=max_pages)
            items.append({k: result.get(k) for k in ("dataset", "scope", "available", "status", "reason_code", "row_count", "upstream_total", "is_complete")})
        report = {"status": "healthy" if all(item["available"] and item.get("status") == "healthy" for item in items) else "partial", "items": items}
        return report, int(report["status"] != "healthy")
    finally:
        service.store.release(owner)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=sorted(DATASETS))
    parser.add_argument("--date")
    parser.add_argument("--plate-id", help="与 --tag-id 一起显式采集一个板块标签")
    parser.add_argument("--tag-id", help="仅允许实际标签配置中登记的编号")
    parser.add_argument("--symbol", help="显式核验一个股票盘口、概念或竞价，不替代全A采集")
    parser.add_argument("--scoped", action="store_true", help="仅手动采集旧配置池；默认采集全A股主表")
    parser.add_argument("--max-stocks", type=int, choices=range(1, 101), default=100)
    parser.add_argument("--max-pages", type=int, choices=range(1, 51), default=50)
    parser.add_argument("--max-requests", type=int, choices=range(1, 1001), default=300)
    parser.add_argument("--monitor", action="store_true", help="只读本地采集健康状态，不请求上游")
    args = parser.parse_args(argv)
    service = Service(client=Client(max_requests=args.max_requests))
    try:
        if args.monitor:
            report = monitor(service.store)
            day = args.date or calendar_date(service.store, deadline_hour=16)
            report["scoped_expected_data_date"] = report.get("expected_data_date")
            report["expected_data_date"] = day
            if day:
                market = coverage_report(service.store, day, limit=1)
                queue = queue_status(service.store, day)
                report["market_coverage"] = {key: market[key] for key in ("status", "ready", "coverage", "reason_codes", "support_status")}
                report["full_market_collection"] = queue
                report["ready"] = report["ready"] and market["ready"]
                report["collection_ready"] = queue["collection_complete"]
                report["status"], report["status_scope"] = queue["status"], "full_a_share_collection"
            exit_code = int(not report["ready"])
        elif args.scoped or args.dataset or args.plate_id or args.tag_id or args.symbol:
            report, exit_code = collect(service, dataset=args.dataset, requested_date=args.date, max_pages=args.max_pages,
                                        plate_id=args.plate_id, tag_id=args.tag_id, symbol=args.symbol)
        else:
            report = collect_full_market(service, args.date, max_stocks=args.max_stocks)
            exit_code = report.get("exit_code", 1)
    except ValueError as exc:
        report, exit_code = {"status": "failed", "reason_code": str(exc)}, 1
    json.dump(report, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
