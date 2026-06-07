"""/api/v1/composite/market-strategy — A 股策略综述（市场层）。

设计哲学（同 stock-signals）：fin-data 给"信号矩阵"，LLM 自己综合。
核心字段是 resonance_pool —— 跨多个观察池 GROUP BY ts_code 输出
"今日被几个池同时点名"的股，命中数 = 共振强度。

字段：
  sentiment      情绪快照（sentiment/analysis 五因子）
  resonance      多池共振 top N（GROUP BY ts_code，按命中池数排）
  sector_top     当日 申万一级 top5 涨幅
  flash          最近 5 条同花快讯（盘前/盘中要闻）
"""

from __future__ import annotations

import functools
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ._fetchers import fetch_json, gather_fields

router = APIRouter()

# 共振池涵盖的"观察池"（每个池贡献当日的 ts_code 列表）
RESONANCE_POOLS = [
    ("popular_org",              "人气+资金共振"),
    ("org_consensus",            "机构共识"),
    ("topic_leaders",            "题材龙头"),
    ("emo_strength",             "情绪强度"),
    ("industry_leader_consensus", "行业龙头多源"),
]

VALID_FIELDS = {"sentiment", "resonance", "sector_top", "flash"}
PRESETS = {
    "basic": sorted(VALID_FIELDS),
    "minimal": ["sentiment", "resonance"],
}


def _six(ts_code: str) -> str:
    return ts_code.split(".", 1)[0] if "." in ts_code else ts_code


def _latest_weekday() -> datetime:
    """周日 / 周六 → 上一个周五；工作日 → 今天。
    避免 strategies 接口在周日/周六按 today query 跑空 + 走满 10s timeout。"""
    d = datetime.now()
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _today_str() -> str:
    return _latest_weekday().strftime("%Y-%m-%d")


def _today_yyyymmdd() -> str:
    return _latest_weekday().strftime("%Y%m%d")


# ─── 字段 fetcher ─────────────────────────────────────────────────────────


async def _fetch_sentiment() -> dict[str, Any]:
    data = await fetch_json("/api/v1/sentiment/analysis")
    if not data:
        return {"error": "no_data", "_source": "sentiment/analysis"}
    return {
        "score": data.get("score") or data.get("total_score"),
        "verdict": data.get("verdict") or data.get("advice"),
        "factors": data.get("factors") or {},
        "as_of": data.get("as_of") or data.get("date"),
        "_source": "sentiment/analysis (本地五因子)",
    }


async def _fetch_resonance(date_str: str, top_n: int) -> dict[str, Any]:
    """5 池跨观察 GROUP BY ts_code，按命中池数排序输出 top N。"""
    import asyncio
    pool_hits: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"name": "", "pools": [], "evidence": {}}
    )
    pools_queried = len(RESONANCE_POOLS)
    pools_ok = 0

    async def _one(strategy_id: str, label: str):
        try:
            data = await asyncio.wait_for(
                fetch_json(f"/api/v1/strategies/{strategy_id}",
                           {"date": date_str, "limit": 50}),
                timeout=5.0,
            )
            return strategy_id, label, (data or {}).get("items") or []
        except Exception:
            return strategy_id, label, None

    results = await asyncio.gather(*[_one(sid, lbl) for sid, lbl in RESONANCE_POOLS])

    for strategy_id, label, items in results:
        if items is None:
            continue
        pools_ok += 1
        # 同一池里一只股多 entry 只算 1 次（如 org_consensus 同股 buy/sell 双向）
        seen_in_this_pool: set[str] = set()
        for it in items:
            sym = (it.get("symbol") or it.get("ts_code") or "").upper()
            code = _six(sym)
            if not code or code in seen_in_this_pool:
                continue
            seen_in_this_pool.add(code)
            slot = pool_hits[code]
            slot["name"] = slot["name"] or it.get("name") or ""
            slot["pools"].append({
                "strategy_id": strategy_id,
                "label": label,
            })
            ev_keys = [k for k in it.keys()
                       if k not in ("symbol", "ts_code", "name")][:3]
            slot["evidence"][strategy_id] = {k: it.get(k) for k in ev_keys}

    # 按命中池数排序
    ranked = sorted(pool_hits.items(),
                    key=lambda kv: (-len(kv[1]["pools"]), kv[0]))
    out_items = []
    for code, info in ranked[:top_n]:
        hits = len(info["pools"])
        if hits < 2:
            # 单源不算共振 — 节省返回体积
            break
        out_items.append({
            "code": code,
            "name": info["name"],
            "resonance": hits,
            "pools": [p["label"] for p in info["pools"]],
            "evidence_per_pool": info["evidence"],
        })

    return {
        "date": date_str,
        "pools_queried": pools_queried,
        "pools_ok": pools_ok,
        "candidates_total": len(pool_hits),
        "resonance_count": len(out_items),
        "items": out_items,
        "_source": "strategies/* GROUP BY ts_code",
        "_hint": "resonance ≥ 2 = 至少 2 个观察池同时点名，LLM 自行综合",
    }


async def _fetch_sector_top() -> dict[str, Any]:
    """申万一级行业当日 top5 涨幅。"""
    td = _today_yyyymmdd()
    data = await fetch_json("/api/v1/tushare/index/sector/sw",
                            {"trade_date": td, "level": "L1"})
    items = (data or {}).get("items") or []
    if not items:
        # 回退一天
        d = datetime.now() - timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        td = d.strftime("%Y%m%d")
        data = await fetch_json("/api/v1/tushare/index/sector/sw",
                                {"trade_date": td, "level": "L1"})
        items = (data or {}).get("items") or []
    if not items:
        return {"error": "no_sector_data", "_source": "tushare/index/sector/sw"}
    valid = [it for it in items if it.get("pct_change") is not None]
    valid.sort(key=lambda x: -(x.get("pct_change") or 0))
    return {
        "trade_date": td,
        "top5_up": [{"name": it.get("name"), "code": it.get("ts_code"),
                     "pct": it.get("pct_change")} for it in valid[:5]],
        "top5_down": [{"name": it.get("name"), "code": it.get("ts_code"),
                       "pct": it.get("pct_change")} for it in valid[-5:][::-1]],
        "_source": "tushare/index/sector/sw (申万一级)",
    }


async def _fetch_flash() -> dict[str, Any]:
    data = await fetch_json("/api/v1/sources/ths_flash/latest", {"limit": 8})
    items = (data or {}).get("items") or data or []
    if not isinstance(items, list):
        items = []
    def _fmt(v):
        if isinstance(v, (int, float)):
            try:
                return datetime.fromtimestamp(v).strftime("%H:%M:%S")
            except Exception:
                return str(v)
        return str(v)[:19]
    return {
        "count": len(items),
        "items": [
            {"time": _fmt(it.get("create_time")),
             "title": it.get("title"),
             "summary": (it.get("summary") or "")[:120]}
            for it in items
        ],
        "_source": "sources/ths_flash/latest",
    }


_FETCHER_MAP: dict[str, tuple[Any, str]] = {
    "sentiment":  (_fetch_sentiment, "sentiment/analysis"),
    "resonance":  (None,             "strategies/* GROUP BY"),  # 特殊：需 date+top_n
    "sector_top": (_fetch_sector_top, "tushare/index/sector/sw"),
    "flash":      (_fetch_flash,     "sources/ths_flash"),
}


def _resolve_fields(preset: str, include: str) -> tuple[list[str], JSONResponse | None]:
    if include:
        fields = [f.strip() for f in include.split(",") if f.strip()]
        bad = [f for f in fields if f not in VALID_FIELDS]
        if bad:
            return [], JSONResponse(
                status_code=400,
                content={"error": "bad_include", "detail": f"未知字段: {bad}",
                         "valid": sorted(VALID_FIELDS)},
            )
        return fields, None
    if preset not in PRESETS:
        return [], JSONResponse(
            status_code=400,
            content={"error": "bad_preset",
                     "valid": sorted(PRESETS.keys())},
        )
    return list(PRESETS[preset]), None


@router.get("/market-strategy")
async def market_strategy(
    date: str = Query("", description="日期 YYYY-MM-DD，默认今天"),
    top_n: int = Query(20, ge=5, le=50, description="共振池输出 top N"),
    preset: str = Query("basic"),
    include: str = Query("", description="逗号分隔字段；空 = 走 preset"),
):
    """A 股市场策略综述 — 情绪 + 共振池 + 板块 + 快讯。

    用法：
        GET /api/v1/composite/market-strategy
        GET /api/v1/composite/market-strategy?date=2026-06-06&top_n=15
        GET /api/v1/composite/market-strategy?preset=minimal
        GET /api/v1/composite/market-strategy?include=sentiment,resonance
    """
    date_str = date or _today_str()

    fields, err = _resolve_fields(preset, include)
    if err:
        return err

    plan: dict[str, tuple[Any, str]] = {}
    for f in fields:
        if f == "resonance":
            plan["resonance"] = (functools.partial(_fetch_resonance, date_str, top_n),
                                  "strategies/* GROUP BY")
        else:
            fn, src = _FETCHER_MAP[f]
            plan[f] = (functools.partial(fn), src)

    results, meta = await gather_fields(plan, timeout=10.0)

    return {
        "scope": "A 股市场策略综述",
        "date": date_str,
        "top_n": top_n,
        "preset": preset if not include else "(include-override)",
        **results,
        "_meta": meta,
        "_hint": "fin-data 只给事实矩阵；resonance ≥ 2 = 多源共振，LLM 自行综合",
    }
