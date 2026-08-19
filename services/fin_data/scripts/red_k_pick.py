#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
红K趋势启动选股 v1（red-k-pick）

策略哲学（与已退役的 low-position-pick v4 / leader-pick 对比）：
  旧策略：静态低位 + 资金 + 题材 + 多源（all 满足，门槛 ≥40）
          → 17 个交易日核心池 0 命中，结构性失效
  新策略：连红天数已确认趋势启动 + 风险可控（主排序 + 过滤）
          → 必选出股票，关注启动初期而非已飙升

主排序：consecutive_red_days DESC（连红天数）
过滤层：
  1. ST / *ST（硬过滤，看 name 中是否含 ST/*ST/退）
  2. 30 日涨幅 ≥ 50%（已飙升，不再低位）
  3. 当日涨幅 ≥ 7%（不追大阳线）
  4. 最新价 < 1 元（仙股）
  5. 龙虎榜机构明显净卖 ≥ 5000 万

加分层（综合分 = 连红×权重 + 各因子加分，重排）：
  - 连红基础分：consecutive_red_days
  - 30 日涨幅 < 5% → +8（极早期）
    < 15% → +5（启动初期）
    ≥ 30% → 0（接近上沿）
  - 龙虎榜机构净买 > 5000 万 → +10
  - 行业龙头池命中 tier ≤ 2 → +8；tier ≤ 4 → +4
  - 当日 popular Top 10 → +8；Top 50 → +5
  - 在活跃小题材中 → +6

输出：综合分前 10 → core_picked；前 20 中评分 ≥ 15 但未入 core → watch_picked；
持仓止盈/止损 → stop_suggestions

由 fin-data cron 在每日 15:20 自动执行（早于 Agent 的 15:30）。脚本只负责
数据准备，写 JSON 到 ai-agent-platform/agents/stock-tracker/data/red_k_pick_{date}.json
（同仓库相对路径，opencode / Claude Code 入口走 symlink 也能读到），由 Agent 读取做最终决策。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

# 让脚本可被 fin-data 进程内 import 调用、也可直接 python red_k_pick.py 跑
_FIN_DATA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _FIN_DATA_DIR not in sys.path:
    sys.path.insert(0, _FIN_DATA_DIR)

from core.db import (
    list_kline_stats_by_date,
    list_kline_stats_dates,
    list_eastmoney_org_trade_by_date,
    list_sentiment_popular_by_date,
    list_yp_topic_by_date,
)

BEIJING_TZ = timezone(timedelta(hours=8))

STRATEGY_NAME = "red-k-pick"
STRATEGY_VERSION = "v1.0"

# 输出目录：stock-tracker agent 的 data/（ai-agent-platform 仓库内单一真源）
OUT_DIR_DEFAULT = os.path.normpath(
    os.path.join(_FIN_DATA_DIR, "agents", "stock-tracker", "data")
)

# ─── 过滤参数 ─────────────────────────────────────────────
# 调参数前请同步更新 stock-tracker/MEMORY.md 与 AGENT.md
HARD_FILTER = {
    "min_price": 1.0,                # 仙股
    "max_period_change_pct": 50.0,   # 30 日累涨 ≥50% 视为已飙升
    "max_today_pct_chg": 7.0,        # 当日 ≥7% 视为大阳线（沪深主板涨停 10%，留缓冲）
    "max_org_net_sell": -5000,       # 龙虎榜净卖 ≥5000 万剔除（万元单位）
    "st_keywords": ("ST", "*ST", "退"),
}
# 选股目标
TARGET = {
    "candidates_buffer": 100,   # 取连红 TOP 100 作为候选池
    "core_size": 10,            # 综合分前 10 入核心池
    "watch_extra": 10,          # 11~20 名中评分 ≥15 入观察池
    "watch_min_score": 15,
}

# 加分权重（调参时记 score_breakdown，便于事后分析）
WEIGHTS = {
    "low_position_extreme": 8,   # 30d 涨幅 <5%
    "low_position_early": 5,     # 30d 涨幅 5-15%
    "low_position_mid": 2,       # 30d 涨幅 15-30%
    "low_position_high": 0,      # 30d 涨幅 30-50%（已被过滤层 ≥50% 剔除）
    "org_net_buy": 10,           # 龙虎榜机构净买 >5000 万
    "industry_top_tier": 8,      # tier ≤ 2
    "industry_mid_tier": 4,      # tier ≤ 4
    "popular_top10": 8,
    "popular_top50": 5,
    "topic_active": 6,
}


# ─── ST 检测 ──────────────────────────────────────────────
def _norm_cn_code(code: str) -> str:
    """A股/北交所代码统一为 6 位，兼容 600519.SH / BJ920670 / 920670.BJ。"""
    raw = str(code or "").strip().upper()
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) >= 6:
        return digits[:6]
    return raw


def _is_st(name: str) -> bool:
    if not name:
        return False
    upper = name.upper()
    return any(kw in upper for kw in HARD_FILTER["st_keywords"])


# ─── 主流程 ───────────────────────────────────────────────
def _today_beijing() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _build_org_trade_index(date: str) -> dict[str, dict]:
    """code → 龙虎榜机构交易（按 net_buy_amt 取最大一条，单位：万元）。"""
    try:
        rows = list_eastmoney_org_trade_by_date(date)
    except Exception:
        return {}
    idx: dict[str, dict] = {}
    for r in rows:
        code = _norm_cn_code(r.get("security_code") or r.get("symbol") or r.get("secucode") or "")
        if not code:
            continue
        # 同一 code 可能有多条上榜原因，取 |net_buy_amt| 最大一条
        cur = idx.get(code)
        nb = r.get("net_buy_amt")
        if cur is None or (nb is not None and abs(nb) > abs(cur.get("net_buy_amt") or 0)):
            idx[code] = r
    return idx


def _build_popular_index(date: str) -> dict[str, int]:
    """code → 当日人气排名（rank，1 最热）。"""
    try:
        rows = list_sentiment_popular_by_date(date)
    except Exception:
        return {}
    return {_norm_cn_code(r.get("symbol_code") or r.get("code") or ""): r.get("rank", 9999) for r in rows}


def _build_topic_index(date: str) -> dict[str, list[str]]:
    """code → 该股所在的活跃小题材名称列表。"""
    try:
        rows = list_yp_topic_by_date(date, max_stocks_per_topic=20)
    except Exception:
        return {}
    idx: dict[str, list[str]] = {}
    for topic in rows:
        # 仅取活跃题材：level≥2 且成分股数 ≤25（避免大题材稀释）
        level = topic.get("level") or 0
        cons = topic.get("cons_total") or 0
        if level < 2 or cons > 25:
            continue
        topic_name = topic.get("plate_name") or ""
        for stock in topic.get("stocks", []) or []:
            code = _norm_cn_code(stock.get("symbol_code") or stock.get("code") or "")
            if not code:
                continue
            idx.setdefault(code, []).append(topic_name)
    return idx


def _build_industry_index(codes: list[str]) -> dict[str, dict]:
    """批量构建 code → 最高 tier 行业龙头池条目索引。"""
    wanted = {_norm_cn_code(code) for code in codes if _norm_cn_code(code)}
    if not wanted:
        return {}
    try:
        from industry_leaders import store as il_store
        rows = il_store.list_leaders(listing="CN", active=True, limit=10000)
        ind_map = {x["code"]: x["name"] for x in il_store.list_industries()}
    except (ImportError, Exception):
        return {}

    idx: dict[str, dict] = {}
    for row in rows:
        code = _norm_cn_code(row.get("stock_code") or "")
        if code not in wanted:
            continue
        item = dict(row)
        item["industry_name"] = ind_map.get(item.get("industry_code"), "")
        cur = idx.get(code)
        key = (item.get("tier") or 99, -(item.get("score") or 0))
        cur_key = (cur.get("tier") or 99, -(cur.get("score") or 0)) if cur else None
        if cur is None or key < cur_key:
            idx[code] = item
    return idx


def _filter_candidate(item: dict) -> Optional[str]:
    """通过过滤返回 None；被过滤返回剔除原因（用于 stats）。"""
    name = item.get("name") or ""
    if _is_st(name):
        return "st"
    price = item.get("latest_close") or 0
    if price < HARD_FILTER["min_price"]:
        return "penny_stock"
    period_chg = item.get("period_change_pct") or 0
    if period_chg >= HARD_FILTER["max_period_change_pct"]:
        return "already_surged"
    today_chg = item.get("latest_pct_chg") or 0
    if today_chg >= HARD_FILTER["max_today_pct_chg"]:
        return "today_big_red"
    return None


def _score_one(
    item: dict,
    org_trade_idx: dict[str, dict],
    popular_idx: dict[str, int],
    topic_idx: dict[str, list[str]],
    industry_idx: dict[str, dict],
) -> tuple[int, dict, list[str], Optional[dict]]:
    """返回 (综合分, score_breakdown, tags)。"""
    code = _norm_cn_code(item.get("code") or item.get("ts_code") or "")
    consec = item.get("consecutive_red_days") or 0
    period_chg = item.get("period_change_pct") or 0

    bd = {
        "consecutive_base": consec,
        "low_position_bonus": 0,
        "org_trade_bonus": 0,
        "industry_bonus": 0,
        "popular_bonus": 0,
        "topic_bonus": 0,
    }
    tags: list[str] = [f"连红 {consec} 日", f"30d {period_chg:+.1f}%"]

    # 30d 涨幅档位（启动越早，加分越多）
    if period_chg < 5:
        bd["low_position_bonus"] = WEIGHTS["low_position_extreme"]
        tags.append("⭐ 极早期启动")
    elif period_chg < 15:
        bd["low_position_bonus"] = WEIGHTS["low_position_early"]
        tags.append("启动初期")
    elif period_chg < 30:
        bd["low_position_bonus"] = WEIGHTS["low_position_mid"]
    # 30~50 不加分；≥50 在过滤层已剔除

    # 龙虎榜机构资金
    org = org_trade_idx.get(code)
    if org:
        nb = org.get("net_buy_amt") or 0
        # 净卖剔除已在过滤层
        if nb >= 5000:  # 万元
            bd["org_trade_bonus"] = WEIGHTS["org_net_buy"]
            tags.append(f"机构净买 {nb/1e4:.1f} 亿")
        elif nb > 0:
            tags.append(f"机构小买 {nb/1e4:.2f} 亿")

    # 行业龙头池
    industry = industry_idx.get(code)
    industry_meta = None
    if industry:
        tier = industry.get("tier") or 99
        if tier <= 2:
            bd["industry_bonus"] = WEIGHTS["industry_top_tier"]
            tags.append(f"行业 tier{tier} 龙头")
        elif tier <= 4:
            bd["industry_bonus"] = WEIGHTS["industry_mid_tier"]
            tags.append(f"行业 tier{tier}")
        industry_meta = {
            "industry_code": industry.get("industry_code"),
            "industry_name": industry.get("industry_name"),
            "tier": tier,
            "score": industry.get("score"),
        }

    # 人气
    rank = popular_idx.get(code, 9999)
    if rank <= 10:
        bd["popular_bonus"] = WEIGHTS["popular_top10"]
        tags.append(f"人气 Top{rank}")
    elif rank <= 50:
        bd["popular_bonus"] = WEIGHTS["popular_top50"]
        tags.append(f"人气 Top{rank}")

    # 题材
    topics = topic_idx.get(code, [])
    if topics:
        bd["topic_bonus"] = WEIGHTS["topic_active"]
        tags.append("题材：" + " / ".join(topics[:2]))

    score = sum(bd.values())
    return score, bd, tags, industry_meta


def run_red_k_pick(
    target_date: Optional[str] = None,
    out_dir: Optional[str] = None,
) -> dict:
    """主入口：跑选股流程，返回结果字典 + 写 JSON 文件。"""
    out_dir = out_dir or OUT_DIR_DEFAULT
    os.makedirs(out_dir, exist_ok=True)

    # 1. 锁定数据日期：默认用 kline_stats 的最新日期（避免节假日今日没数据）
    if not target_date:
        dates = list_kline_stats_dates()
        if not dates:
            return {"error": "no_kline_data", "message": "kline_stats 表空，请先跑 crawl_kline_stats"}
        target_date = dates[0]

    # 2. 拉候选池：连红 TOP candidates_buffer
    candidates = list_kline_stats_by_date(
        target_date,
        order_by="consecutive_red_days",
        limit=TARGET["candidates_buffer"],
    )

    # 3. 拉辅助索引（一次拉完，所有股票共用）
    org_trade_idx = _build_org_trade_index(target_date)
    popular_idx = _build_popular_index(target_date)
    topic_idx = _build_topic_index(target_date)
    industry_idx = _build_industry_index([
        item.get("code") or item.get("ts_code") or "" for item in candidates
    ])

    # 4. 过滤 + 评分
    filter_stats = {"st": 0, "penny_stock": 0, "already_surged": 0, "today_big_red": 0, "org_net_sell": 0}
    scored: list[dict] = []
    for item in candidates:
        item = dict(item)
        item["code"] = _norm_cn_code(item.get("code") or item.get("ts_code") or "")
        # 龙虎榜净卖剔除（写在过滤层但需要 org_trade_idx）
        org = org_trade_idx.get(item.get("code") or "")
        if org and (org.get("net_buy_amt") or 0) <= HARD_FILTER["max_org_net_sell"]:
            filter_stats["org_net_sell"] += 1
            continue
        reason = _filter_candidate(item)
        if reason:
            filter_stats[reason] += 1
            continue
        score, breakdown, tags, industry_meta = _score_one(
            item, org_trade_idx, popular_idx, topic_idx, industry_idx
        )
        scored.append({
            "code": item.get("code"),
            "ts_code": item.get("ts_code"),
            "name": item.get("name"),
            "latest_close": item.get("latest_close"),
            "latest_pct_chg": item.get("latest_pct_chg"),
            "consecutive_red_days": item.get("consecutive_red_days"),
            "red_days_in_period": item.get("red_days_in_period"),
            "period_change_pct": item.get("period_change_pct"),
            "score": score,
            "score_breakdown": breakdown,
            "tags": tags,
            "industry": industry_meta,
        })

    # 5. 综合分排序
    scored.sort(key=lambda x: (-x["score"], -x["consecutive_red_days"]))

    # 6. core / watch 划分
    core = scored[:TARGET["core_size"]]
    watch_pool = scored[TARGET["core_size"]:TARGET["core_size"] + TARGET["watch_extra"]]
    watch = [w for w in watch_pool if w["score"] >= TARGET["watch_min_score"]]

    # 7. 输出 JSON
    result = {
        "strategy": STRATEGY_NAME,
        "version": STRATEGY_VERSION,
        "date": target_date,
        "generated_at": datetime.now(BEIJING_TZ).isoformat(timespec="seconds"),
        "summary": {
            "candidates_total": len(candidates),
            "filter_stats": filter_stats,
            "scored_total": len(scored),
            "core_count": len(core),
            "watch_count": len(watch),
        },
        "filter_config": HARD_FILTER,
        "weights": WEIGHTS,
        "core_picked": core,
        "watch_picked": watch,
        # 持仓止盈止损建议留空 — Agent 自己结合 context.md 判定
        "stop_suggestions": [],
    }

    out_path = os.path.join(out_dir, f"red_k_pick_{target_date}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    result["_out_path"] = out_path
    return result


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="red-k-pick 选股流水线")
    ap.add_argument("--date", help="日期 YYYY-MM-DD（默认使用 kline_stats 的最新日期）")
    ap.add_argument("--out-dir", help="输出目录（默认仓库内 agents/stock-tracker/data）")
    ap.add_argument("--print", action="store_true", help="同时把核心池打到 stdout")
    args = ap.parse_args()

    res = run_red_k_pick(target_date=args.date, out_dir=args.out_dir)
    if "error" in res:
        print(json.dumps(res, ensure_ascii=False), file=sys.stderr)
        return 1

    print(f"[red-k-pick] date={res['date']} out={res['_out_path']}")
    print(f"[summary] candidates={res['summary']['candidates_total']} "
          f"scored={res['summary']['scored_total']} "
          f"core={res['summary']['core_count']} watch={res['summary']['watch_count']}")
    print(f"[filter] {res['summary']['filter_stats']}")

    if args.print:
        print("\n=== Core (top 10) ===")
        print(f"{'代码':<8}{'名称':<14}{'连红':<5}{'30d':<8}{'分':<5}{'tags':<40}")
        for c in res["core_picked"]:
            tags = " / ".join(c["tags"][:3])
            print(f"{c['code']:<8}{c['name']:<14}{c['consecutive_red_days']:<5}"
                  f"{c['period_change_pct']:>6.1f}% {c['score']:<5}{tags}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
