#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A 股市场看板预聚合：宽度/估值落表 + 15 端点 → a_share_market_snapshot。

调度：APScheduler cron_tasks（Asia/Shanghai，0=周一）工作日 16:30
  cron_expr = 30 16 * * 0-4
  source_id / label = a_share_market_snapshot

用法:
    python3 crawl/crawl_a_share.py
    python3 crawl/crawl_a_share.py --force
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import timedelta

import _repo_root  # noqa: F401

from core.a_share_market import (
    ENDPOINTS,
    INDEX_TS_CODES,
    VALUATION_FIRST_START,
    aggregate_basic_stats,
    aggregate_daily_breadth,
    aggregate_kline_breadth,
    build_endpoint,
    fetch_index_dailybasic_range,
    fetch_limit_counts,
    now_iso,
    payload_row_hint,
    resolve_trade_date,
    snapshot_exists,
    today_bj,
    upsert_breadth,
    upsert_snapshot,
    upsert_valuation_rows,
    valuation_row_count,
    ymd_iso,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_a_share")


def _step_a(trade_date: str) -> dict:
    t0 = time.time()
    data, err = aggregate_daily_breadth(trade_date)
    out = {"step": "A_daily", "ok": False, "elapsed_s": 0.0, "note": err}
    if err or not data:
        out["elapsed_s"] = round(time.time() - t0, 3)
        logger.warning("step A fail: %s", err)
        return out
    counts, notes = fetch_limit_counts(trade_date)
    fields = {
        "up_count": data.get("up_count"),
        "down_count": data.get("down_count"),
        "flat_count": data.get("flat_count"),
        "amount_total": data.get("amount_total"),
        "limit_up": counts.get("limit_up"),
        "limit_down": counts.get("limit_down"),
    }
    written = upsert_breadth(trade_date, fields)
    out.update(
        {
            "ok": True,
            "written": written,
            "sample": data.get("sample"),
            "fields": fields,
            "elapsed_s": round(time.time() - t0, 3),
            "note": "；".join(notes) if notes else None,
        }
    )
    logger.info(
        "step A ok date=%s up=%s down=%s amt=%s written=%s",
        trade_date,
        fields.get("up_count"),
        fields.get("down_count"),
        fields.get("amount_total"),
        written,
    )
    return out


def _step_b(trade_date: str) -> dict:
    t0 = time.time()
    data, err = aggregate_kline_breadth(trade_date)
    basic, berr = aggregate_basic_stats(trade_date)
    notes: list[str] = []
    td = ymd_iso((data or {}).get("trade_date")) or ymd_iso((basic or {}).get("trade_date")) or trade_date
    fields: dict = {}
    if data:
        fields.update(
            {
                "breadth20": data.get("breadth20"),
                "new_high20": data.get("new_high20"),
                "new_low20": data.get("new_low20"),
                "new_high60": data.get("new_high60"),
                "new_low60": data.get("new_low60"),
                "new_high250": data.get("new_high250"),
                "new_low250": data.get("new_low250"),
            }
        )
        notes.extend(data.get("notes") or [])
    elif err:
        notes.append(str(err))
        logger.warning("step B kline fail: %s", err)
    if basic:
        fields.update(
            {
                "pb_below1": basic.get("pb_below1"),
                "low_price3": basic.get("low_price3"),
                "low_price5": basic.get("low_price5"),
            }
        )
    elif berr:
        notes.append(str(berr))
        logger.warning("step B basic fail: %s", berr)
    out = {"step": "B_kline", "ok": False, "elapsed_s": 0.0, "note": "；".join(notes) or None}
    if not fields:
        out["elapsed_s"] = round(time.time() - t0, 3)
        return out
    written = upsert_breadth(td, fields)
    out.update(
        {
            "ok": True,
            "written": written,
            "trade_date": td,
            "sample": (data or {}).get("sample") or (basic or {}).get("sample"),
            "breadth20": (data or {}).get("breadth20"),
            "new_high20": (data or {}).get("new_high20"),
            "new_low20": (data or {}).get("new_low20"),
            "pb_below1": (basic or {}).get("pb_below1"),
            "low_price3": (basic or {}).get("low_price3"),
            "low_price5": (basic or {}).get("low_price5"),
            "elapsed_s": round(time.time() - t0, 3),
            "note": "；".join(notes) or None,
        }
    )
    logger.info(
        "step B ok date=%s breadth20=%s pb_below1=%s low3=%s low5=%s written=%s",
        td,
        (data or {}).get("breadth20"),
        (basic or {}).get("pb_below1"),
        (basic or {}).get("low_price3"),
        (basic or {}).get("low_price5"),
        written,
    )
    return out


def _step_c(force: bool) -> dict:
    t0 = time.time()
    end = today_bj()
    total_written = 0
    per: list[dict] = []
    notes: list[str] = []
    for ts in INDEX_TS_CODES:
        n = valuation_row_count(ts)
        if n <= 0 or force:
            start = VALUATION_FIRST_START
            mode = "full3y"
        else:
            start = (end - timedelta(days=14)).strftime("%Y%m%d")
            mode = "incr10d"
        items, err = fetch_index_dailybasic_range(ts, start, end.strftime("%Y%m%d"))
        if err:
            notes.append(f"{ts}: {err}")
            per.append({"ts_code": ts, "ok": False, "mode": mode, "note": err})
            continue
        written = upsert_valuation_rows(items)
        total_written += written
        per.append({"ts_code": ts, "ok": True, "mode": mode, "rows": written, "got": len(items)})
        logger.info("step C %s mode=%s got=%s written=%s", ts, mode, len(items), written)
    return {
        "step": "C_valuation",
        "ok": total_written > 0 or not notes,
        "written": total_written,
        "per_index": per,
        "elapsed_s": round(time.time() - t0, 3),
        "note": "；".join(notes) if notes else None,
    }


def _step_d(force: bool) -> list[dict]:
    results = []
    snap_date = today_bj()
    for ep in ENDPOINTS:
        if not force and snapshot_exists(ep, snap_date):
            logger.info("skip %s snap_date=%s (exists, use --force)", ep, snap_date)
            results.append(
                {
                    "endpoint": ep,
                    "ok": True,
                    "skipped": True,
                    "rows": 0,
                    "elapsed_s": 0.0,
                    "written": False,
                }
            )
            continue
        t0 = time.time()
        data = build_endpoint(ep)
        elapsed = round(time.time() - t0, 3)
        ok = isinstance(data, dict) and data.get("success") is not False
        written = False
        if ok:
            written = upsert_snapshot(ep, data, snap_date)
        else:
            logger.warning(
                "aggregate fail endpoint=%s note=%s",
                ep,
                (data or {}).get("note") or (data or {}).get("error"),
            )
        rows = payload_row_hint(ep, data) if ok else 0
        logger.info(
            "endpoint=%s ok=%s rows=%s elapsed=%.3fs written=%s",
            ep,
            ok,
            rows,
            elapsed,
            written,
        )
        results.append(
            {
                "endpoint": ep,
                "ok": ok,
                "skipped": False,
                "rows": rows,
                "elapsed_s": elapsed,
                "written": written,
                "note": (data or {}).get("note") if isinstance(data, dict) else None,
            }
        )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="预聚合 A 股市场看板并落库")
    parser.add_argument("--force", action="store_true", help="忽略当日已有快照，强制重跑")
    args = parser.parse_args()
    snap_date = today_bj().isoformat()
    logger.info("start crawl_a_share force=%s snap_date=%s at=%s", args.force, snap_date, now_iso())
    trade_date, notes = resolve_trade_date()
    if not trade_date:
        logger.error("no trade_date: %s", notes)
        print(json.dumps({"ok": False, "note": notes}, ensure_ascii=False))
        return 2
    logger.info("trade_date=%s notes=%s", trade_date, notes)

    step_a = _step_a(trade_date)
    step_b = _step_b(trade_date)
    step_c = _step_c(args.force)
    step_d = _step_d(args.force)

    written_n = sum(1 for r in step_d if r.get("written"))
    ok_n = sum(1 for r in step_d if r.get("ok"))
    summary = {
        "snap_date": snap_date,
        "trade_date": trade_date,
        "force": bool(args.force),
        "step_a": step_a,
        "step_b": step_b,
        "step_c": step_c,
        "ok": ok_n,
        "written": written_n,
        "results": step_d,
    }
    print(json.dumps(summary, ensure_ascii=False, default=str))
    logger.info(
        "done snap_date=%s trade_date=%s ok=%s/%s written=%s val_rows=%s",
        snap_date,
        trade_date,
        ok_n,
        len(ENDPOINTS),
        written_n,
        (step_c or {}).get("written"),
    )
    if written_n <= 0 and ok_n <= 0 and not step_a.get("ok"):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
