#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
龙头选股策略：从 industry_leaders 龙头池筛选当日值得跟踪的标的。

流程：
1. 从 industry_leaders 获取在池龙头（按 tier+score 排序）
2. 调 strategies.run_industry_leader_consensus 叠加当日多源信号
3. 用 realtime_quotes 取实时行情，过滤涨跌幅在 low-position 区间内的标的
4. 结合 enrich_with_leader_tag 打龙头标签
5. 输出 core（综合分 top 且低位）+ watch（稍高位但强共振）两池

设计原则：
- 与 paper_trade.py 的 signal dict 格式兼容（code/name/score/pool_type）
- 输出 JSON 可直接被 leader_paper_trade.py 消费
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone, timedelta
from typing import Optional

# 确保项目根目录在 path
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# fin-data 扩展目录（industry_leaders / strategies / paper_trade 等模块所在）
_FIN_DATA = os.path.abspath(os.path.join(_ROOT, "..", "extensions", "fin-data"))
if _FIN_DATA not in sys.path:
    sys.path.insert(0, _FIN_DATA)

from industry_leaders import store as il_store
from industry_leaders.strategy_adapter import enrich_with_leader_tag

BEIJING_TZ = timezone(timedelta(hours=8))

STRATEGY_NAME = "leader-pick"
STRATEGY_VERSION = "v1.0"

# 低位区间（与 low-position-pick v3.2 对齐）
LOW_POSITION_MIN = -3.0   # 当日涨跌 ≥ -3%
LOW_POSITION_MAX = 4.0    # 当日涨跌 ≤ +4%

# 核心池/观察池阈值
CORE_MIN_SCORE = 40.0     # consensus 综合分
CORE_MIN_TIER = 2         # 至少 tier 2
WATCH_MIN_SCORE = 25.0


def _today() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _fetch_realtime(codes: list[str]) -> dict[str, dict]:
    """批量取实时行情，返回 {code: {price, change_pct, ...}}"""
    from paper_trade import get_stock_prices, to_realtime_symbol
    symbols = [to_realtime_symbol(c) for c in codes]
    raw = get_stock_prices(symbols)
    out: dict[str, dict] = {}
    for sym, info in raw.items():
        code = sym[2:] if len(sym) > 2 else sym
        if info.get("ok"):
            out[code] = info
    return out


def run_leader_pick(
    trade_date: Optional[str] = None,
    industry: Optional[str] = None,
    listing: str = "CN",
    top_consensus: int = 200,
    core_count: int = 5,
    watch_count: int = 10,
) -> dict:
    """
    龙头选股主函数。返回与 paper_trade 兼容的 signal 列表。

    Returns:
        {
            "date": "YYYY-MM-DD",
            "strategy": "leader-pick",
            "version": "v1.0",
            "market_summary": {...},
            "core": [signal_dict, ...],
            "watch": [signal_dict, ...],
            "all_scored": [signal_dict, ...],  # 全部打分后的标的
        }
    """
    date_str = trade_date or _today()

    # 1) 从 industry_leaders 获取龙头池
    base_leaders = il_store.list_leaders(
        industry_code=industry, listing=listing,
        active=True, limit=5000,
    )
    if not base_leaders:
        return {
            "date": date_str, "strategy": STRATEGY_NAME, "version": STRATEGY_VERSION,
            "core": [], "watch": [], "all_scored": [],
            "note": "龙头池为空，请先 seed-pack",
        }

    # 去重（同一 stock_code 取最高 tier）
    by_code: dict[str, dict] = {}
    for r in base_leaders:
        code = r["stock_code"]
        if code not in by_code or r["tier"] < by_code[code]["tier"]:
            by_code[code] = r
    unique_codes = list(by_code.keys())

    # 2) 调 industry_leader_consensus 获取综合分
    try:
        from strategies import run_industry_leader_consensus
        consensus = run_industry_leader_consensus(
            date_str, industry=industry, listing=listing,
            limit=top_consensus,
        )
        scored_items = consensus.get("items") or []
    except Exception:
        scored_items = []

    scored_map: dict[str, dict] = {}
    for it in scored_items:
        scored_map[it["stock_code"]] = it

    # 3) 取实时行情
    prices = _fetch_realtime(unique_codes[:300])

    # 4) 组装打分
    candidates: list[dict] = []
    for code, leader in by_code.items():
        consensus_info = scored_map.get(code) or {}
        price_info = prices.get(code) or {}

        change_pct = price_info.get("change_pct")
        current_price = price_info.get("price")
        if change_pct is None and price_info.get("prev_close") and current_price:
            prev = float(price_info["prev_close"])
            if prev > 0:
                change_pct = (float(current_price) - prev) / prev * 100

        # 综合分 = consensus_score（如有）+ tier 基础分
        tier_base = {1: 30, 2: 20, 3: 10}.get(leader["tier"], 5)
        consensus_score = consensus_info.get("score") or tier_base
        total_score = float(consensus_score)

        # 低位判断
        in_low_position = (
            change_pct is not None
            and LOW_POSITION_MIN <= change_pct <= LOW_POSITION_MAX
        )

        industries = consensus_info.get("industries") or []
        if not industries:
            industries = [{"code": leader["industry_code"], "tier": leader["tier"]}]

        signal = {
            "code": code,
            "name": leader["stock_name"],
            "listing": leader.get("listing") or "CN",
            "tier": leader["tier"],
            "leader_score": float(leader.get("score") or 0),
            "consensus_score": total_score,
            "score": round(total_score, 2),
            "price": current_price,
            "change_pct": round(change_pct, 2) if change_pct is not None else None,
            "in_low_position": in_low_position,
            "industries": industries[:3],
            "signals": consensus_info.get("signals") or [],
            "source": leader.get("source") or "manual",
            "reason": leader.get("reason") or "",
        }
        candidates.append(signal)

    # 排序：consensus_score 降序
    candidates.sort(key=lambda x: -x["score"])

    # 5) 分池
    core: list[dict] = []
    watch: list[dict] = []
    for c in candidates:
        if len(core) >= core_count and len(watch) >= watch_count:
            break
        if (
            c["in_low_position"]
            and c["score"] >= CORE_MIN_SCORE
            and c["tier"] <= CORE_MIN_TIER
            and len(core) < core_count
        ):
            c["pool_type"] = "core"
            core.append(c)
        elif c["score"] >= WATCH_MIN_SCORE and len(watch) < watch_count:
            c["pool_type"] = "watch"
            watch.append(c)

    # 市场摘要
    market_summary = {}
    try:
        from paper_trade import get_benchmark_price
        bm = get_benchmark_price("sh000001")
        if bm.get("ok"):
            market_summary["上证"] = bm.get("price")
        bm2 = get_benchmark_price("sz399001")
        if bm2.get("ok"):
            market_summary["深证"] = bm2.get("price")
    except Exception:
        pass

    return {
        "date": date_str,
        "strategy": STRATEGY_NAME,
        "version": STRATEGY_VERSION,
        "market_summary": market_summary,
        "core": core,
        "watch": watch,
        "all_scored": candidates[:50],
        "stats": {
            "total_leaders": len(unique_codes),
            "priced": len(prices),
            "in_low_position": sum(1 for c in candidates if c.get("in_low_position")),
            "core_count": len(core),
            "watch_count": len(watch),
        },
    }


def main():
    import argparse
    ap = argparse.ArgumentParser(description="龙头选股 — 从 industry_leaders 龙头池筛选当日标的")
    ap.add_argument("--date", default=None, help="交易日期 YYYY-MM-DD")
    ap.add_argument("--industry", default=None, help="限定行业")
    ap.add_argument("--listing", default="CN", choices=["CN", "HK"])
    ap.add_argument("--core", type=int, default=5, help="核心池最大数量")
    ap.add_argument("--watch", type=int, default=10, help="观察池最大数量")
    ap.add_argument("--output", default=None, help="输出 JSON 文件路径")
    args = ap.parse_args()

    result = run_leader_pick(
        trade_date=args.date, industry=args.industry, listing=args.listing,
        core_count=args.core, watch_count=args.watch,
    )
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[OK] 输出到 {args.output}")
    else:
        print(text)


if __name__ == "__main__":
    main()
