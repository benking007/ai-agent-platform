#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Friday 14:55 force-close job for red-K short-wave positions."""

from __future__ import annotations

import argparse
import os
from datetime import datetime
from typing import Any

try:
    from .common import (
        close_position,
        fail,
        fetch_realtime_quotes,
        is_dry_run,
        log,
        normalize_code,
        print_json,
        redk_open_positions,
        today_str,
    )
except ImportError:
    from common import (
        close_position,
        fail,
        fetch_realtime_quotes,
        is_dry_run,
        log,
        normalize_code,
        print_json,
        redk_open_positions,
        today_str,
    )


def is_friday(date_str: str) -> bool:
    return datetime.strptime(date_str, "%Y-%m-%d").weekday() == 4


def run(args: argparse.Namespace) -> int:
    if args.base_url:
        os.environ["FIN_DATA_BASE_URL"] = args.base_url
    dry_run = is_dry_run(args.dry_run)
    trade_date = args.date or today_str()
    log(f"friday force close start date={trade_date} dry_run={dry_run} force={args.force}")

    if not args.force and not is_friday(trade_date):
        summary = {"ok": True, "dry_run": dry_run, "date": trade_date, "skipped": "not_friday", "actions": []}
        print_json(summary)
        log(f"friday force close skipped: {trade_date} is not Friday")
        return 0

    positions = redk_open_positions()
    if not positions:
        summary = {"ok": True, "dry_run": dry_run, "date": trade_date, "positions": 0, "actions": []}
        print_json(summary)
        log("friday force close done: no redk open positions")
        return 0

    quotes = fetch_realtime_quotes([str(p.get("symbol")) for p in positions])
    actions: list[dict[str, Any]] = []
    failed = 0
    for pos in positions:
        code = normalize_code(pos.get("symbol"))
        quote = quotes.get(code)
        if not quote:
            failed += 1
            log(f"skip position#{pos.get('id')} {code}: realtime quote unavailable", "WARN")
            actions.append({"position_id": pos.get("id"), "code": code, "action": "skip", "reason": "missing_quote"})
            continue
        price = float(quote["price"])
        reason = "时间兜底: 周五14:55强制清仓"
        resp = close_position(int(pos["id"]), price, reason, dry_run=dry_run)
        if not resp.get("ok"):
            failed += 1
            log(f"force close failed position#{pos.get('id')} {code}: {resp}", "ERROR")
        actions.append(
            {
                "position_id": pos.get("id"),
                "code": code,
                "name": pos.get("stock_name"),
                "action": "close_all",
                "latest_price": price,
                "reason": reason,
                "response": resp,
            }
        )

    summary = {"ok": failed == 0, "dry_run": dry_run, "date": trade_date, "positions": len(positions), "failed": failed, "actions": actions}
    print_json(summary)
    log(f"friday force close done positions={len(positions)} failed={failed}")
    return 0 if failed == 0 else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="红K短波策略：周五强制清仓")
    parser.add_argument("--dry-run", action="store_true", help="只打印动作，不实际平仓")
    parser.add_argument("--date", default="", help="覆盖日期 YYYY-MM-DD；默认今天")
    parser.add_argument("--force", action="store_true", help="非周五也执行，供手动验证使用")
    parser.add_argument("--base-url", default="", help="fin-data API base URL")
    return parser.parse_args()


def main() -> int:
    try:
        return run(parse_args())
    except Exception as exc:  # noqa: BLE001
        return fail(f"friday force close crashed safely: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
