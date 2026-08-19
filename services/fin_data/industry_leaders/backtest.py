# -*- coding: utf-8 -*-
"""
industry_leader_consensus 策略回测脚本。

跨日期序列重复跑 strategies.run_industry_leader_consensus，输出：
- daily_top_n: 每日 top_n 标的（含 score 与 signals 摘要）
- score_curve: 指定 watch_codes 的综合分时间序列
- diff_summary: 对比首尾日期的池变化（/leaders/diff）

用法：
    python3 -m industry_leaders.backtest 2026-03-01 2026-04-01 \\
        --industry IND_PV --listing CN --top 20 \\
        --watch 002371,300750,600519
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta
from typing import Optional

from . import store


def _norm_date(v: str) -> str:
    """兼容 YYYY-MM-DD 与 YYYYMMDD 两种日期入参。"""
    v = (v or "").strip()
    if len(v) == 8 and v.isdigit():
        return f"{v[0:4]}-{v[4:6]}-{v[6:8]}"
    return v


def _daterange(start: str, end: str) -> list[str]:
    s = datetime.strptime(_norm_date(start), "%Y-%m-%d").date()
    e = datetime.strptime(_norm_date(end), "%Y-%m-%d").date()
    out: list[str] = []
    cur = s
    while cur <= e:
        # 保留交易日近似过滤：仅工作日；真正交易日表可后续接入
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def run_backtest(
    start_date: str,
    end_date: str,
    industry: Optional[str] = None,
    listing: Optional[str] = None,
    top: int = 20,
    watch_codes: Optional[list[str]] = None,
    db_path: Optional[str] = None,
) -> dict:
    from strategies import run_industry_leader_consensus

    dates = _daterange(start_date, end_date)
    daily_top: dict[str, list[dict]] = {}
    score_curve: dict[str, list[dict]] = {c: [] for c in (watch_codes or [])}

    for d in dates:
        try:
            res = run_industry_leader_consensus(
                d, industry=industry, listing=listing,
                limit=top, db_path=db_path,
            )
        except Exception as e:
            res = {"items": [], "error": str(e)}
        items = res.get("items") or []
        # 缩减 signals 详情，仅保留命中源
        compact = [
            {
                "stock_code": it.get("stock_code"),
                "stock_name": it.get("stock_name"),
                "listing": it.get("listing"),
                "score": it.get("score"),
                "best_tier": it.get("best_tier"),
                "industries": [x.get("name") for x in it.get("industries") or []][:3],
                "sources": sorted({s.get("src") for s in it.get("signals") or []}),
            }
            for it in items
        ]
        daily_top[d] = compact

        if watch_codes:
            by_code = {it.get("stock_code"): it for it in items}
            for c in watch_codes:
                hit = by_code.get(c)
                score_curve[c].append({
                    "date": d,
                    "score": (hit or {}).get("score"),
                    "best_tier": (hit or {}).get("best_tier"),
                    "in_top": bool(hit),
                })

    diff_summary = None
    if dates:
        diff_summary = store.diff_pool(
            from_date=dates[0], to_date=dates[-1],
            industry_code=industry, listing=listing,
            db_path=db_path,
        )["summary"]

    return {
        "start": start_date, "end": end_date,
        "industry": industry, "listing": listing, "top": top,
        "trading_days_scanned": len(dates),
        "daily_top": daily_top,
        "score_curve": score_curve,
        "diff_summary": diff_summary,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="行业龙头多源共振 策略回测")
    ap.add_argument("start_date")
    ap.add_argument("end_date")
    ap.add_argument("--industry", default=None)
    ap.add_argument("--listing", choices=["CN", "HK"], default=None)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--watch", default="", help="逗号分隔股票代码，输出综合分曲线")
    ap.add_argument("--summary", action="store_true", help="仅打印每日 top 数量与 diff 摘要")
    args = ap.parse_args()

    watch_codes = [c.strip() for c in args.watch.split(",") if c.strip()]
    out = run_backtest(
        args.start_date, args.end_date,
        industry=args.industry, listing=args.listing,
        top=args.top, watch_codes=watch_codes,
    )
    if args.summary:
        compact = {
            "start": out["start"], "end": out["end"],
            "trading_days_scanned": out["trading_days_scanned"],
            "diff_summary": out["diff_summary"],
            "daily_top_size": {d: len(v) for d, v in out["daily_top"].items()},
        }
        print(json.dumps(compact, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
