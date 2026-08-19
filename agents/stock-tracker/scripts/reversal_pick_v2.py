#!/usr/bin/env python3
"""Single-day reversal v2 (超跌反转 v2) screener.

v2 vs v1 difference (see reports/reversal_v2_strategy.md):
- Rule 6 (业绩) 从 v1 的累计同比 (netprofit_yoy / or_yoy) 升级为
  单季同比 (q_profit_yoy / q_revenue_yoy)，由 compute_quarterly_yoy() 自算

Usage:
    python3 scripts/reversal_pick_v2.py --date 20260617 [--max-mcap 1000000]

Output:
    data/reversal_v2_pick_<date>.json  — list of hits with all v2 fields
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


def run(signal_date: str, max_mcap_wan: float, max_vol_ratio: float = 1.2) -> list[dict]:
    t0 = time.time()
    print(f"[picker-v2] signal_date={signal_date} max_mcap_wan={max_mcap_wan} max_vol_ratio={max_vol_ratio}", file=sys.stderr)

    cal_start = (int(signal_date[:4]) - 1)
    cal_end = int(signal_date)
    tcal = rl.trade_days(f"{cal_start}0101", str(cal_end))
    if signal_date not in tcal:
        print(f"[picker-v2] signal_date {signal_date} not a trade day; aborting", file=sys.stderr)
        return []
    needed = rl.need_history_dates(signal_date, tcal)
    print(f"[picker-v2] need {len(needed)} trade days of history ({needed[0]} -> {needed[-1]})", file=sys.stderr)

    basic = rl.stock_basic_all()
    print(f"[picker-v2] universe: {len(basic)} stocks (pre-exclusion)", file=sys.stderr)
    basic_index = {b["ts_code"]: b for b in basic}

    t1 = time.time()
    series = rl.build_series_by_stock(needed)
    print(f"[picker-v2] series built in {time.time()-t1:.1f}s", file=sys.stderr)

    db_items = rl.fetch_daily_basic_day(signal_date)
    db_index = {it["ts_code"]: it for it in db_items}
    print(f"[picker-v2] daily-basic on {signal_date}: {len(db_items)} rows", file=sys.stderr)

    t2 = time.time()
    hits = rl.screen_signal_day_v2(signal_date, series, db_index, basic_index, max_mcap_wan, max_vol_ratio=max_vol_ratio)
    print(f"[picker-v2] {len(hits)} hits in {time.time()-t2:.1f}s; total {time.time()-t0:.1f}s", file=sys.stderr)

    return hits


def _resolve_date(d: str) -> str:
    """Accept 'today' / 'auto' / '' / YYYYMMDD; default = today (Beijing)."""
    from datetime import datetime, timezone, timedelta
    if not d or d.lower() in ("today", "auto"):
        return datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d")
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="today", help="信号日 YYYYMMDD；默认 today（北京时区）")
    ap.add_argument("--max-mcap", type=float, default=1_500_000.0, help="总市值上限（万元），默认 150亿（方案 A）")
    ap.add_argument("--max-vol-ratio", type=float, default=1.2, help="量比上限，默认 1.2（方案 A：原 v2 为 1.0）")
    args = ap.parse_args()

    signal_date = _resolve_date(args.date)
    hits = run(signal_date, args.max_mcap, args.max_vol_ratio)
    out_dir = Path("/root/workspace/ai-agent-platform/agents/stock-tracker/data")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"reversal_v2_pick_{signal_date}.json"
    out_path.write_text(
        json.dumps(hits, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[picker-v2] wrote {out_path}", file=sys.stderr)

    for h in hits[:20]:
        print(
            f"  {h['ts_code']} {h['name']:>10s}  mv={h['total_mv']/10000:.1f}亿  "
            f"vr={h['volume_ratio']:.2f}  3dr={h['3day_return']*100:.2f}%  "
            f"q_profit_yoy={h['q_profit_yoy']:+.2f}  q_revenue_yoy={h['q_revenue_yoy']:+.2f}  "
            f"conf={h['fina_confidence']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
