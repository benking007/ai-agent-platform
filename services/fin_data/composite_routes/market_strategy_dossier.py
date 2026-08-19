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
import copy
import os
import time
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

VALID_FIELDS = {"sentiment", "resonance", "sector_top", "flash", "etf_national"}
# 注意：basic 保持原 4 字段（默认调用不依赖 Resonance 8002）；
# etf_national 是"国家队资金面"增强维度，仅在 include=etf_national 或
# include=etf_national,... 时拉取（8002 未启动时字段降级，整体仍 200）。
PRESETS = {
    "basic": ["sentiment", "resonance", "sector_top", "flash"],
    "minimal": ["sentiment", "resonance"],
    "national": ["sentiment", "resonance", "etf_national"],
}
RESONANCE_CACHE_TTL = 60
_resonance_cache: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}
MARKET_STRATEGY_CACHE_TTL = 30
_market_strategy_cache: dict[tuple[str, int, str, str], tuple[float, dict[str, Any]]] = {}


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
    advice = data.get("advice") if isinstance(data.get("advice"), dict) else {}
    meta = data.get("_meta") if isinstance(data.get("_meta"), dict) else {}
    return {
        "score": data.get("composite_score"),
        "level": data.get("level"),
        "action": advice.get("action"),
        "direction": advice.get("direction"),
        "verdict": advice.get("reasoning") or advice.get("action"),
        "advice": advice,
        "factors": data.get("factors") or {},
        "as_of": meta.get("generated_at"),
        "warning": meta.get("warning"),
        "_source": "sentiment/analysis (本地五因子)",
    }


async def _fetch_resonance(date_str: str, top_n: int) -> dict[str, Any]:
    """5 池跨观察 GROUP BY ts_code，按命中池数排序输出 top N。"""
    import asyncio
    cache_key = (date_str, top_n)
    now = time.time()
    cached = _resonance_cache.get(cache_key)
    if cached and now - cached[0] < RESONANCE_CACHE_TTL:
        out = dict(cached[1])
        out["_cached"] = "market_strategy_resonance_ttl60s"
        out["_cache_age_sec"] = round(now - cached[0], 1)
        return out

    pool_hits: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"name": "", "pools": [], "evidence": {}}
    )
    pools_queried = len(RESONANCE_POOLS)
    pools_ok = 0
    fetch_limit = max(50, min(100, top_n * 2))
    params_by_strategy = {
        "popular_org": {"date": date_str, "top_popular": fetch_limit, "top_org": 100},
        "org_consensus": {"date": date_str, "top": fetch_limit},
        "topic_leaders": {"date": date_str, "max_topics": 20, "stocks_per_topic": 3},
        "emo_strength": {"date": date_str, "limit": fetch_limit},
        "industry_leader_consensus": {"date": date_str, "limit": fetch_limit},
    }

    async def _one(strategy_id: str, label: str):
        try:
            data = await asyncio.wait_for(
                fetch_json(
                    f"/api/v1/strategies/{strategy_id}",
                    params_by_strategy[strategy_id],
                ),
                timeout=3.5,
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

    out = {
        "date": date_str,
        "pools_queried": pools_queried,
        "pools_ok": pools_ok,
        "candidates_total": len(pool_hits),
        "resonance_count": len(out_items),
        "items": out_items,
        "_source": "strategies/* GROUP BY ts_code",
        "_hint": "resonance ≥ 2 = 至少 2 个观察池同时点名，LLM 自行综合",
    }
    _resonance_cache[cache_key] = (now, out)
    return out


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

    cache_key = (date_str, top_n, preset, include)
    now = time.time()
    cached = _market_strategy_cache.get(cache_key)
    if cached and now - cached[0] < MARKET_STRATEGY_CACHE_TTL:
        out = copy.deepcopy(cached[1])
        out.setdefault("_meta", {})["_cached"] = "market_strategy_ttl30s"
        out["_meta"]["_cache_age_sec"] = round(now - cached[0], 1)
        return out

    plan: dict[str, tuple[Any, str]] = {}
    for f in fields:
        if f == "resonance":
            plan["resonance"] = (functools.partial(_fetch_resonance, date_str, top_n),
                                  "strategies/* GROUP BY")
        else:
            fn, src = _FETCHER_MAP[f]
            plan[f] = (functools.partial(fn), src)

    results, meta = await gather_fields(plan, timeout=3.8)

    out = {
        "scope": "A 股市场策略综述",
        "date": date_str,
        "top_n": top_n,
        "preset": preset if not include else "(include-override)",
        **results,
        "_meta": meta,
        "_hint": "fin-data 只给事实矩阵；resonance ≥ 2 = 多源共振，LLM 自行综合",
    }
    _market_strategy_cache[cache_key] = (time.time(), copy.deepcopy(out))
    return out


# ─── etf_national：国家队 ETF 五灯共振全景（Resonance 8002）───────────────
# 投资学逻辑：国家队（中央汇金等）护盘/出货通常经由宽基 ETF 系统性进出。
# 单只 ETF 的信号噪声大，多只宽基同时亮同色灯 = 系统性资金行为的可信观测。
# 聚合 13 只宽基 ETF 的五灯判定（价格位置/份额流向/交易方向/成交额热度/融资杠杆），
# 输出"此刻国家队大概率在买还是卖、信号多强"的市场层判断素材。
RESONANCE_BASE_URL = os.getenv("RESONANCE_BASE_URL", "http://127.0.0.1:8002")
_ETF_NATIONAL_CACHE_TTL = 60.0
_etf_national_cache: dict[str, tuple[float, dict[str, Any]]] = {}

_RESONANCE_VERDICT_MAP = {
    "机会共振": "opportunity",
    "危险共振": "danger",
}


def _resonance_verdict_class(verdict: str) -> str:
    """中文判定 → 机器可聚合的类别。未知判定归中性。"""
    return _RESONANCE_VERDICT_MAP.get(verdict, "neutral")


async def _fetch_etf_national() -> dict[str, Any]:
    """拉全部 Resonance ETF 的 overview，聚合五灯共振全景。"""
    import asyncio
    import httpx

    now = time.time()
    cached = _etf_national_cache.get("all")
    if cached and now - cached[0] < _ETF_NATIONAL_CACHE_TTL:
        out = dict(cached[1])
        out["_cached"] = "etf_national_ttl60s"
        out["_cache_age_sec"] = round(now - cached[0], 1)
        return out

    async with httpx.AsyncClient(base_url=RESONANCE_BASE_URL, timeout=8.0) as client:
        try:
            r = await client.get("/api/etf/list")
            r.raise_for_status()
            etfs = r.json()
        except Exception as e:  # noqa: BLE001
            return {
                "error": f"resonance etf/list 失败: {e}",
                "source": "resonance:8002/api/etf/list",
                "_source": "resonance:8002",
            }

        async def _one(etf: dict) -> dict[str, Any] | None:
            try:
                r = await client.get("/api/resonance/overview", params={"code": etf["code"]})
                r.raise_for_status()
                return r.json()
            except Exception:  # noqa: BLE001
                return None

        rows = await asyncio.gather(*[_one(e) for e in etfs])
        # 按 code 对齐 etf/list 顺序，overview 失败者保留占位
        detail = []
        for etf, row in zip(etfs, rows):
            if not row:
                detail.append({"code": etf["code"], "name": etf["name"], "idx": etf.get("idx"),
                               "verdict": None, "verdict_class": "unavailable",
                               "error": "overview 拉取失败"})
                continue
            lights = {}
            for it in row.get("indicators") or []:
                lights[it["key"]] = {"state": it.get("state"), "value": it.get("value"),
                                     "display": it.get("display"), "note": it.get("note")}
            detail.append({
                "code": etf["code"],
                "name": etf["name"],
                "idx": etf.get("idx"),
                "verdict": row.get("verdict"),
                "verdict_class": _resonance_verdict_class(row.get("verdict") or ""),
                "red_count": row.get("red_count"),
                "green_count": row.get("green_count"),
                "composite_prob": row.get("composite_prob"),
                "composite_signal": row.get("composite_signal"),
                "lights": lights,
                "as_of": row.get("date"),
            })

    # 市场级灯（成交额热度/融资杠杆）跨 ETF 应一致，取第一只有数据的
    market_lights: dict[str, Any] = {}
    for d in detail:
        if d.get("lights") and "turnover" in d["lights"]:
            market_lights = {
                k: d["lights"].get(k) for k in ("turnover", "margin")
                if d["lights"].get(k)
            }
            break

    # 类别聚合
    classes: dict[str, int] = {"opportunity": 0, "danger": 0, "neutral": 0, "unavailable": 0}
    for d in detail:
        classes[d["verdict_class"]] = classes.get(d["verdict_class"], 0) + 1

    # 最强烈信号：按绿灯数（机会）或红灯数（危险）排序取 top3
    def _score(d: dict) -> tuple[int, float]:
        return ((d.get("green_count") or 0), (d.get("composite_prob") or 0.0))

    opp = sorted([d for d in detail if d["verdict_class"] == "opportunity"],
                 key=_score, reverse=True)[:3]
    danger = sorted([d for d in detail if d["verdict_class"] == "danger"],
                    key=lambda d: ((d.get("red_count") or 0), -(d.get("composite_prob") or 0.0)),
                    reverse=True)[:3]

    out = {
        "as_of": next((d["as_of"] for d in detail if d.get("as_of")), None),
        "etf_count": len(detail),
        "verdict_distribution": classes,
        "market_lights": market_lights,
        "top_opportunity": opp,
        "top_danger": danger,
        "detail": detail,
        "_source": "resonance:8002 (五灯共振 overview 聚合)",
        "_hint": ("国家队资金行为观测：多只宽基 ETF 同时机会共振(绿灯≥3)≈系统性吸筹/护盘，"
                  "同时危险共振(红灯≥3)≈系统性出货/过热；单只信号噪声大，看分布不看单只。"
                  "fin-data 只给事实矩阵，LLM 自行综合"),
    }
    _etf_national_cache["all"] = (time.time(), out)
    return out

# 函数定义完成后注册（Python 执行到此时 _fetch_etf_national 已定义）
_FETCHER_MAP["etf_national"] = (_fetch_etf_national, "resonance:8002 overview 聚合")
