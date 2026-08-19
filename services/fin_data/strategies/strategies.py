# -*- coding: utf-8 -*-
"""
策略实现：只做数据筛选与组合，不构成任何投资建议。
"""

from __future__ import annotations

from typing import Any, Optional

# 统一从 db 读，避免循环导入
def _db():
    from core.db import (
        list_eastmoney_org_trade_by_date,
        list_sentiment_popular_by_date,
        list_yp_topic_by_date,
        list_xuangubao_pool_by_date,
        list_emo_mover_by_date,
    )
    return list_eastmoney_org_trade_by_date, list_sentiment_popular_by_date, list_yp_topic_by_date, list_xuangubao_pool_by_date, list_emo_mover_by_date


def _norm_code(s: str) -> str:
    """统一为 6 位代码或 带后缀的 symbol，便于跨源匹配。"""
    if not s or not isinstance(s, str):
        return ""
    s = s.strip().upper()
    # 取前 6 位数字
    digits = "".join(c for c in s if c.isdigit())
    if len(digits) >= 6:
        return digits[:6]
    return s


def _symbol_match(secucode: str, symbol_code: str) -> bool:
    """机构 secucode 与人气 symbol_code 是否同一只。"""
    a = _norm_code(secucode or "")
    b = _norm_code(symbol_code or "")
    if not a or not b:
        return False
    return a == b or (secucode and symbol_code and (secucode.upper() == symbol_code.upper() or _norm_code(secucode) == _norm_code(symbol_code)))


# 策略 5 默认关键词（可被调用方覆盖）
DEFAULT_FLASH_KEYWORDS = ["政策", "利好", "涨停", "龙头", "复苏", "增长", "创新", "突破", "签约", "获批"]


def list_strategies() -> list[dict]:
    """返回已实现的策略 id、名称、说明。"""
    return [
        {"id": "org_consensus", "name": "机构共识", "desc": "机构净买入前 N，观察池"},
        {"id": "popular_org", "name": "人气+资金共振", "desc": "人气 top 与机构净买交集"},
        {"id": "topic_leaders", "name": "题材龙头", "desc": "优品题材按多因子排序取龙头代表"},
        {"id": "emo_strength", "name": "情绪强度", "desc": "涨停池与异动解读交集"},
        {"id": "flash_driven", "name": "快讯驱动", "desc": "快讯关键词命中 + 相关题材及成分股，消息驱动观察池"},
        {"id": "industry_leader_consensus", "name": "行业龙头多源共振",
         "desc": "在 industry_leaders 池基础上叠加机构净买 / 红K线 / 涨停池信号，输出综合评分排序"},
    ]


def run_org_consensus(
    date_str: str,
    top_n: int = 50,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    策略：机构共识。返回指定日期机构净买入前 top_n 的列表（按净买额降序）。
    """
    list_org, _, _, _, _ = _db()
    rows = list_org(date_str, db_path=db_path)
    # 已按 rank 升序（即净买额降序），取前 top_n
    out = rows[:top_n] if rows else []
    return {
        "strategy_id": "org_consensus",
        "name": "机构共识",
        "date": date_str,
        "top_n": top_n,
        "count": len(out),
        "items": out,
    }


def run_popular_org(
    date_str: str,
    top_popular: int = 50,
    top_org: int = 100,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    策略：人气+资金共振。取当日人气 top_popular 与机构净买 top_org 的交集。
    返回交集中的标的，并带人气 rank 与净买额。
    """
    list_org, list_popular, _, _, _ = _db()
    org_rows = list_org(date_str, db_path=db_path)[:top_org]
    popular_rows = list_popular(date_str, db_path=db_path)[:top_popular]

    org_by_code: dict[str, dict] = {}
    for r in org_rows:
        secu = (r.get("secucode") or r.get("symbol") or "").strip()
        code = _norm_code(secu)
        if code:
            org_by_code[code] = r

    seen: set[str] = set()
    items: list[dict] = []
    for p in popular_rows:
        sym = (p.get("symbol_code") or "").strip()
        code = _norm_code(sym)
        if not code or code in seen:
            continue
        o = org_by_code.get(code)
        if not o:
            continue
        seen.add(code)
        items.append({
            "symbol": o.get("secucode") or sym,
            "name": o.get("security_name_abbr") or p.get("symbol_name"),
            "popular_rank": p.get("rank"),
            "net_buy_amt": o.get("net_buy_amt"),
            "org_rank": o.get("rank"),
            "close_price": o.get("close_price"),
            "change_rate": o.get("change_rate"),
        })
    return {
        "strategy_id": "popular_org",
        "name": "人气+资金共振",
        "date": date_str,
        "top_popular": top_popular,
        "top_org": top_org,
        "count": len(items),
        "items": items,
    }


def run_topic_leaders(
    date_str: str,
    max_topics: int = 30,
    stocks_per_topic: int = 5,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    策略：题材龙头。按日期取优品题材，使用 topic_ranking 多因子排序后
    取前 max_topics，每个题材取前 stocks_per_topic 只作为龙头代表。
    """
    _, _, list_yp, _, _ = _db()
    topics = list_yp(
        date_str,
        max_stocks_per_topic=stocks_per_topic,
        limit_topics=max_topics,
        ensure_schema=False,
        db_path=db_path,
    )
    topics = topics[:max_topics] if topics else []
    out: list[dict] = []
    for t in topics:
        plate_name = t.get("plate_name") or ""
        drive_logic = (t.get("drive_logic") or "")[:200]
        for s in (t.get("stocks") or [])[:stocks_per_topic]:
            out.append({
                "plate_name": plate_name,
                "plate_score": t.get("score"),
                "plate_tags": t.get("tags") or [],
                "drive_logic": drive_logic,
                "stock_code": s.get("code"),
                "stock_name": s.get("name"),
                "reason": s.get("reason"),
            })
    return {
        "strategy_id": "topic_leaders",
        "name": "题材龙头",
        "date": date_str,
        "max_topics": max_topics,
        "stocks_per_topic": stocks_per_topic,
        "topic_count": len(topics),
        "count": len(out),
        "items": out,
    }


def run_emo_strength(
    date_str: str,
    pool_names: Optional[list[str]] = None,
    limit: Optional[int] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    策略：情绪强度。取选股通全涨停相关池（limit_up, limit_up_broken 等）与当日情绪异动解读的交集。
    只保留在涨停池中且有意动解读的标的。
    """
    _, _, _, list_pool, list_emo = _db()
    pool_names = pool_names or ["limit_up", "limit_up_broken", "yesterday_limit_up"]
    pools: dict[str, list[dict]] = {}
    for pn in pool_names:
        try:
            rows = list_pool(date_str, pool_name=pn, db_path=db_path)
        except TypeError:
            rows = list_pool(date_str, pool_name=pn)
        pools[pn] = rows if isinstance(rows, list) else []
    # 合并指定池的 symbol
    pool_symbols: set[str] = set()
    for pn in pool_names:
        for r in pools.get(pn) or []:
            sym = (r.get("symbol") or "").strip()
            if sym:
                pool_symbols.add(_norm_code(sym))
                pool_symbols.add(sym)

    try:
        emo_rows = list_emo(date_str, limit=limit, db_path=db_path)
    except TypeError:
        emo_rows = list_emo(date_str, db_path=db_path)
    items: list[dict] = []
    for e in emo_rows:
        sym = (e.get("symbol") or "").strip()
        if not sym:
            continue
        code = _norm_code(sym)
        if code not in pool_symbols and sym not in pool_symbols:
            continue
        items.append({
            "symbol": sym,
            "name": e.get("name"),
            "mover_type": e.get("mover_type"),
            "content": (e.get("content") or "")[:300],
            "tags": e.get("tags") or [],
        })
        if limit is not None and len(items) >= limit:
            break
    return {
        "strategy_id": "emo_strength",
        "name": "情绪强度",
        "date": date_str,
        "pool_names": pool_names,
        "limit": limit,
        "count": len(items),
        "items": items,
    }


def run_flash_driven(
    date_str: str,
    keywords: Optional[list[str]] = None,
    max_flashes_per_keyword: int = 10,
    max_stocks_per_topic: int = 10,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    策略：快讯驱动。用预设或传入关键词筛当日快讯（标题/摘要）与当日题材（板块名/驱动逻辑），
    输出「关键词 -> 命中快讯 + 相关题材 + 题材成分股」的观察池。
    """
    from core.db import list_by_date, list_yp_topic_by_date

    keywords = keywords or DEFAULT_FLASH_KEYWORDS
    flashes = list_by_date(date_str, db_path=db_path)
    topics = list_yp_topic_by_date(date_str, max_stocks_per_topic=max_stocks_per_topic, db_path=db_path)

    # 按关键词分组：命中快讯、命中题材（含成分股）
    groups: list[dict[str, Any]] = []
    flat_items: list[dict[str, Any]] = []
    seen_flat: set[tuple[str, str, str]] = set()  # (keyword, plate_name, stock_code)

    for kw in keywords:
        if not kw or not kw.strip():
            continue
        kw = kw.strip()
        # 命中快讯：标题或摘要含关键词
        hit_flashes = [
            {"id": f.get("id"), "title": (f.get("title") or "")[:100], "summary": (f.get("summary") or "")[:150]}
            for f in flashes
            if kw in (f.get("title") or "") or kw in (f.get("summary") or "")
        ][:max_flashes_per_keyword]
        # 命中题材：板块名或驱动逻辑含关键词
        hit_topics: list[dict] = []
        for t in topics:
            plate_name = t.get("plate_name") or ""
            drive_logic = t.get("drive_logic") or ""
            if kw not in plate_name and kw not in drive_logic:
                continue
            stocks = [{"code": s.get("code"), "name": s.get("name")} for s in (t.get("stocks") or [])]
            hit_topics.append({
                "plate_name": plate_name,
                "drive_logic": drive_logic[:200],
                "stocks": stocks,
            })
            for s in (t.get("stocks") or []):
                code = (s.get("code") or "").strip()
                name = (s.get("name") or "").strip()
                if not code:
                    continue
                key = (kw, plate_name, code)
                if key in seen_flat:
                    continue
                seen_flat.add(key)
                flat_items.append({
                    "keyword": kw,
                    "plate_name": plate_name,
                    "stock_code": code,
                    "stock_name": name,
                    "reason": (drive_logic or "")[:120],
                    "flash_titles": [h["title"] for h in hit_flashes[:3]],
                })
        groups.append({
            "keyword": kw,
            "flashes": hit_flashes,
            "topics": hit_topics,
        })

    return {
        "strategy_id": "flash_driven",
        "name": "快讯驱动",
        "date": date_str,
        "keywords_used": keywords,
        "count": len(flat_items),
        "items": flat_items,
        "groups": groups,
    }


def run_industry_leader_consensus(
    date_str: str,
    industry: Optional[str] = None,
    listing: Optional[str] = None,
    top_org: int = 100,
    top_kline: int = 100,
    pool_names: Optional[list[str]] = None,
    weight_base: float = 1.0,
    weight_org: float = 1.5,
    weight_red: float = 1.0,
    weight_pct: float = 0.8,
    weight_pool: float = 1.5,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    行业龙头多源共振：以 industry_leaders 为基础池，对每只标的累加当日多源信号分。

    分数 = base_score（来自 leader.tier 反向：tier1=30, tier2=20, tier3=10）
         + weight_org * (101 - org_rank)            (仅 top_org 内)
         + weight_red * red_days_in_period          (kline top_n)
         + weight_pct * period_change_pct           (kline top_n)
         + weight_pool * (limit_up_days * 8)        (涨停池命中)
    """
    from industry_leaders import store as il_store
    from core.db import (
        list_eastmoney_org_trade_by_date,
        list_kline_stats_by_date,
        list_xuangubao_pool_by_date,
    )

    pool_names = pool_names or ["limit_up", "yesterday_limit_up"]

    # 1) 基础池：industry_leaders（在池）
    base_limit = 10000 if industry else max(500, min(2000, limit * 10))
    base_rows = il_store.list_leaders(
        industry_code=industry, listing=listing, active=True, limit=base_limit, db_path=db_path,
    )
    if not base_rows:
        return {
            "strategy_id": "industry_leader_consensus",
            "date": date_str, "count": 0, "items": [],
            "note": "industry_leaders 池为空，请先 seed-pack",
        }

    # 行业名映射
    ind_map = {x["code"]: x["name"] for x in il_store.list_industries(db_path=db_path)}

    # 累积分：(stock_code, listing) -> {meta..., score, signals[]}
    agg: dict[tuple[str, str], dict[str, Any]] = {}
    keys_by_code: dict[str, list[tuple[str, str]]] = {}
    base_tier_score = {1: 30.0, 2: 20.0, 3: 10.0}
    for r in base_rows:
        key = (r["stock_code"], r.get("listing") or "CN")
        if key not in agg:
            keys_by_code.setdefault(r["stock_code"], []).append(key)
            agg[key] = {
                "stock_code": r["stock_code"],
                "stock_name": r["stock_name"],
                "listing": r.get("listing") or "CN",
                "industries": [],
                "best_tier": r["tier"],
                "score": 0.0,
                "signals": [],
            }
        agg[key]["industries"].append({
            "code": r["industry_code"],
            "name": ind_map.get(r["industry_code"], ""),
            "tier": r["tier"],
        })
        agg[key]["best_tier"] = min(agg[key]["best_tier"], r["tier"])

    for k, v in agg.items():
        delta = base_tier_score.get(v["best_tier"], 5.0) * weight_base
        v["score"] += delta
        v["signals"].append({"src": "leader_base", "tier": v["best_tier"], "delta": delta})

    # 2) 机构净买 top
    try:
        org_rows = list_eastmoney_org_trade_by_date(date_str, db_path=db_path) or []
    except TypeError:
        org_rows = list_eastmoney_org_trade_by_date(date_str) or []
    for r in org_rows[:top_org]:
        rank = int(r.get("rank") or 99)
        code = _norm_code(r.get("secucode") or r.get("symbol") or "")
        if not code:
            continue
        for key in keys_by_code.get(code, []):
            d = (max(0, top_org + 1 - rank)) * weight_org
            agg[key]["score"] += d
            agg[key]["signals"].append({"src": "org_trade", "rank": rank, "delta": round(d, 2)})

    # 3) 红 K 线 top
    try:
        red_rows = list_kline_stats_by_date(
            date_str, order_by="red_days_in_period", limit=top_kline, db_path=db_path,
        ) or []
    except TypeError:
        red_rows = list_kline_stats_by_date(date_str, order_by="red_days_in_period", limit=top_kline) or []
    for r in red_rows:
        code = _norm_code(r.get("code") or r.get("stock_code") or r.get("symbol") or r.get("secucode") or "")
        if not code:
            continue
        red = float(r.get("red_days_in_period") or 0)
        pct = float(r.get("period_change_pct") or 0)
        for key in keys_by_code.get(code, []):
            d = red * weight_red + pct * weight_pct
            agg[key]["score"] += d
            agg[key]["signals"].append({
                "src": "kline", "red30": red, "chgPct": pct, "delta": round(d, 2),
            })

    # 4) 涨停池连板高度
    pools: dict[str, list[dict]] = {}
    for pn in pool_names:
        try:
            rows = list_xuangubao_pool_by_date(date_str, pool_name=pn, db_path=db_path)
        except TypeError:
            rows = list_xuangubao_pool_by_date(date_str, pool_name=pn)
        pools[pn] = rows if isinstance(rows, list) else []
    for pn in pool_names:
        for r in pools.get(pn) or []:
            code = _norm_code(r.get("symbol") or "")
            days = int(r.get("limit_up_days") or 1)
            if not code:
                continue
            for key in keys_by_code.get(code, []):
                d = days * 8 * weight_pool
                agg[key]["score"] += d
                agg[key]["signals"].append({
                    "src": "xuangubao", "pool": pn, "days": days, "delta": round(d, 2),
                })

    items = sorted(agg.values(), key=lambda x: -x["score"])[:limit]
    for it in items:
        it["score"] = round(it["score"], 2)

    return {
        "strategy_id": "industry_leader_consensus",
        "name": "行业龙头多源共振",
        "date": date_str,
        "filters": {"industry": industry, "listing": listing, "limit": limit},
        "weights": {
            "base": weight_base, "org": weight_org,
            "red": weight_red, "pct": weight_pct, "pool": weight_pool,
        },
        "count": len(items),
        "items": items,
    }
