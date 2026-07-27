#!/usr/bin/env python3
"""Single-day reversal (超跌反转) screener.

Usage:
    python3 scripts/reversal_pick.py --date 20260616 [--max-mcap 1000000]

Output:
    data/reversal_pick_<date>.json — list of hits with all 7 fields
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

THIS = Path(__file__).resolve().parent
sys.path.insert(0, str(THIS))

import reversal_lib as rl


def run(signal_date: str, max_mcap_wan: float) -> list[dict]:
    t0 = time.time()
    print(f"[picker] signal_date={signal_date} max_mcap_wan={max_mcap_wan}", file=sys.stderr)

    # 1. Trade calendar covering 120-day lookback + signal day
    cal_start = (int(signal_date[:4]) - 1)  # safe: pull 1 year of cal
    cal_end = int(signal_date)
    tcal = rl.trade_days(f"{cal_start}0101", str(cal_end))
    if signal_date not in tcal:
        print(f"[picker] signal_date {signal_date} not a trade day; aborting", file=sys.stderr)
        return []
    needed = rl.need_history_dates(signal_date, tcal)
    print(f"[picker] need {len(needed)} trade days of history ({needed[0]} -> {needed[-1]})", file=sys.stderr)

    # 2. Stock universe
    basic = rl.stock_basic_all()
    print(f"[picker] universe: {len(basic)} stocks (pre-exclusion)", file=sys.stderr)
    basic_index = {b["ts_code"]: b for b in basic}

    # 3. Build series (loads from cache when present)
    t1 = time.time()
    series = rl.build_series_by_stock(needed)
    print(f"[picker] series built in {time.time()-t1:.1f}s (cached snapshots)", file=sys.stderr)

    # 4. daily-basic for signal day only
    db_items = rl.fetch_daily_basic_day(signal_date)
    db_index = {it["ts_code"]: it for it in db_items}
    print(f"[picker] daily-basic on {signal_date}: {len(db_items)} rows", file=sys.stderr)

    # 5. Screen
    t2 = time.time()
    hits = rl.screen_signal_day(signal_date, series, db_index, basic_index, max_mcap_wan)
    print(f"[picker] {len(hits)} hits in {time.time()-t2:.1f}s; total {time.time()-t0:.1f}s", file=sys.stderr)

    return hits


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="信号日 YYYYMMDD")
    ap.add_argument("--max-mcap", type=float, default=1_000_000.0, help="总市值上限（万元），默认 100亿")
    args = ap.parse_args()

    hits = run(args.date, args.max_mcap)
    out_dir = Path("/root/workspace/ai-agent-platform/agents/stock-tracker/data")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"reversal_pick_{args.date}.json"
    out_path.write_text(json.dumps({
        "signal_date": args.date,
        "max_mcap_wan": args.max_mcap,
        "count": len(hits),
        "items": hits,
    }, ensure_ascii=False, indent=2))
    print(f"[picker] wrote {out_path}", file=sys.stderr)

    for h in hits[:20]:
        print(f"  {h['ts_code']} {h['name']:>10s}  mv={h['total_mv']/10000:.1f}亿  vr={h['volume_ratio']:.2f}  3dr={h['3day_return']*100:.2f}%  np_yoy={h['q_profit_yoy']:.1f} or_yoy={h['or_yoy']:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
