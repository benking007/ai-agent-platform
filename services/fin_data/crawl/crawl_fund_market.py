#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基金市场看板预聚合：5 端点 → fund_market_snapshot。

调度：APScheduler cron_tasks（Asia/Shanghai，0=周一）工作日 08:42
  cron_expr = 42 8 * * 0-4
  source_id / label = fund_market_snapshot

用法:
    python3 crawl/crawl_fund_market.py
    python3 crawl/crawl_fund_market.py --force
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time

import _repo_root  # noqa: F401

from core.fund_market import (
    ENDPOINTS,
    build_endpoint,
    payload_row_hint,
    snapshot_exists,
    today_bj,
    upsert_snapshot,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_fund_market")


async def _run_one(endpoint: str, force: bool) -> dict:
    snap_date = today_bj()
    if not force and snapshot_exists(endpoint, snap_date):
        logger.info("skip %s snap_date=%s (exists, use --force)", endpoint, snap_date)
        return {
            "endpoint": endpoint,
            "ok": True,
            "skipped": True,
            "rows": 0,
            "elapsed_s": 0.0,
            "written": False,
        }
    t0 = time.time()
    data = await build_endpoint(endpoint)
    elapsed = round(time.time() - t0, 3)
    ok = isinstance(data, dict) and data.get("success") is not False
    written = False
    if ok:
        written = upsert_snapshot(endpoint, data, snap_date)
    else:
        logger.warning(
            "aggregate fail endpoint=%s note=%s",
            endpoint,
            (data or {}).get("note") or (data or {}).get("error"),
        )
    rows = payload_row_hint(endpoint, data) if ok else 0
    logger.info(
        "endpoint=%s ok=%s rows=%s elapsed=%.3fs written=%s",
        endpoint,
        ok,
        rows,
        elapsed,
        written,
    )
    return {
        "endpoint": endpoint,
        "ok": ok,
        "skipped": False,
        "rows": rows,
        "elapsed_s": elapsed,
        "written": written,
        "note": (data or {}).get("note") if isinstance(data, dict) else None,
    }


async def _run_all(force: bool) -> list[dict]:
    results = []
    for ep in ENDPOINTS:
        results.append(await _run_one(ep, force))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="预聚合基金市场看板 5 端点并落库")
    parser.add_argument("--force", action="store_true", help="忽略当日已有快照，强制重跑")
    args = parser.parse_args()
    snap_date = today_bj().isoformat()
    logger.info("start crawl_fund_market force=%s snap_date=%s", args.force, snap_date)
    results = asyncio.run(_run_all(args.force))
    written_n = sum(1 for r in results if r.get("written"))
    ok_n = sum(1 for r in results if r.get("ok"))
    summary = {
        "snap_date": snap_date,
        "force": bool(args.force),
        "ok": ok_n,
        "written": written_n,
        "results": results,
    }
    print(json.dumps(summary, ensure_ascii=False))
    logger.info("done snap_date=%s ok=%s/%s written=%s", snap_date, ok_n, len(ENDPOINTS), written_n)
    if written_n <= 0 and ok_n <= 0:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
