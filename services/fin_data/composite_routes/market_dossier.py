"""/api/v1/composite/market-dossier — A 股大盘综述。

字段：
  indices         三大指数实时（上证 / 深证成指 / 创业板指）
  hsgt_north      北向资金（最近 1 个交易日 沪深股通 top10 合计净买）
  sector_top      申万一级行业当日涨跌幅 top 5 + bottom 5
  topics          当日热门题材 5 条（yp_topic latest）
  sentiment       五因子情绪分析快照
  flash           最近 10 条同花快讯（盘前/盘中要闻）

basic preset 默认包含全部 6 字段。
失败：字段级降级，整体仍 200。
"""

from __future__ import annotations

import functools
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ._fetchers import fetch_json, gather_fields

router = APIRouter()

VALID_FIELDS = {"indices", "hsgt_north", "sector_top", "topics", "sentiment", "flash", "breadth"}
PRESETS = {
    "basic": sorted(VALID_FIELDS),       # 默认全拉
    "minimal": ["indices", "sentiment"], # 只看大势和情绪
}


async def _fetch_indices() -> dict[str, Any]:
    """三大指数：上证 / 深证成指 / 创业板指。"""
    data = await fetch_json("/api/v1/realtime/quotes",
                            {"symbols": "sh000001,sz399001,sz399006"})
    items = (data or {}).get("items") or data or []
    return {
        "count": len(items) if isinstance(items, list) else 0,
        "items": [
            {
                "name": it.get("name"),
                "symbol": it.get("symbol") or it.get("code"),
                "price": it.get("last") or it.get("price"),
                "change_percent": it.get("change_percent") or it.get("changePercent"),
            }
            for it in (items if isinstance(items, list) else [])
        ],
        "_source": "realtime/quotes (腾讯)",
    }


async def _latest_trade_date_yyyymmdd(max_lookback: int = 7) -> str:
    """从今天往回试 N 天，找一个有 trade 数据的日期。
    用 stock/daily-basic 上证综指或其它常驻接口的非空响应判定。
    简化版：直接从 today 倒推到周一。
    """
    from datetime import datetime, timedelta
    d = datetime.now()
    for _ in range(max_lookback):
        if d.weekday() < 5:  # 周一到周五
            return d.strftime("%Y%m%d")
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


async def _fetch_hsgt_north() -> dict[str, Any]:
    """北向资金 — 取最近一交易日 hsgt/top10。trade_date 必填，自动取最近交易日。"""
    trade_date = await _latest_trade_date_yyyymmdd()
    data = await fetch_json("/api/v1/tushare/flow/hsgt/top10",
                            {"trade_date": trade_date, "limit": 20})
    items = (data or {}).get("items") or []
    if not items:
        # 再回退 1 天试（防止当前 trade_date 还没数据）
        from datetime import datetime, timedelta
        d = datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        trade_date = d.strftime("%Y%m%d")
        data = await fetch_json("/api/v1/tushare/flow/hsgt/top10",
                                {"trade_date": trade_date, "limit": 20})
        items = (data or {}).get("items") or []
    sh_buy = sum((it.get("amount") or 0) for it in items if it.get("market_type") == 1)
    sz_buy = sum((it.get("amount") or 0) for it in items if it.get("market_type") == 3)
    return {
        "trade_date": items[0].get("trade_date") if items else trade_date,
        "sh_top10_amount": round(sh_buy, 0),
        "sz_top10_amount": round(sz_buy, 0),
        "top10_total_amount": round(sh_buy + sz_buy, 0),
        "top_stocks": [
            {"ts_code": it.get("ts_code"), "name": it.get("name"),
             "amount": it.get("amount"), "market": "沪" if it.get("market_type") == 1 else "深"}
            for it in items[:10]
        ],
        "_source": "tushare/flow/hsgt/top10",
        "_note": "hsgt_top10 是 top10 成交股汇总，非北向资金净买总额；精确净买看 hsgt 汇总接口",
    }


async def _fetch_sector_top() -> dict[str, Any]:
    """申万一级行业当日涨跌幅。trade_date 自动取最近交易日 + 失败回退。"""
    trade_date = await _latest_trade_date_yyyymmdd()
    data = await fetch_json("/api/v1/tushare/index/sector/sw",
                            {"trade_date": trade_date, "level": "L1"})
    items = (data or {}).get("items") or []
    if not items:
        # 周一开市数据延迟时回退一天
        from datetime import datetime, timedelta
        d = datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        trade_date = d.strftime("%Y%m%d")
        data = await fetch_json("/api/v1/tushare/index/sector/sw",
                                {"trade_date": trade_date, "level": "L1"})
        items = (data or {}).get("items") or []
    if not items:
        return {"error": "no_data_after_fallback", "source": "tushare/index/sector/sw",
                "tried_date": trade_date}
    # 按 pct_change 排序
    valid = [it for it in items if it.get("pct_change") is not None]
    valid.sort(key=lambda x: -(x.get("pct_change") or 0))
    return {
        "trade_date": items[0].get("trade_date") if items else trade_date,
        "total_sectors": len(items),
        "top5_up": [
            {"name": it.get("name"), "code": it.get("index_code"),
             "pct": it.get("pct_change"), "close": it.get("close")}
            for it in valid[:5]
        ],
        "top5_down": [
            {"name": it.get("name"), "code": it.get("index_code"),
             "pct": it.get("pct_change"), "close": it.get("close")}
            for it in valid[-5:][::-1]
        ],
        "_source": "tushare/index/sector/sw (申万一级)",
    }


async def _fetch_topics() -> dict[str, Any]:
    """当日热门题材 — yp_topic 最近 5 条。
    实际字段名（实测）：plate_name / drive_logic / cons_total / level / parent_name"""
    data = await fetch_json("/api/v1/sources/yp_topic/latest", {"limit": 5})
    items = (data or {}).get("items") or data or []
    return {
        "count": len(items) if isinstance(items, list) else 0,
        "items": [
            {
                "date": it.get("date"),
                "plate_code": it.get("plate_code"),
                "plate_name": it.get("plate_name"),
                "parent": it.get("parent_name"),
                "level": it.get("level"),
                "constituents": it.get("cons_total"),
                "drive_logic": (it.get("drive_logic") or "")[:200],
            }
            for it in (items if isinstance(items, list) else [])
        ],
        "_source": "sources/yp_topic/latest",
    }


async def _fetch_sentiment() -> dict[str, Any]:
    """五因子情绪分析快照。"""
    data = await fetch_json("/api/v1/sentiment/analysis")
    # sentiment 接口返回是个相对复杂结构，只摘核心
    if not data:
        return {"error": "no_data", "source": "sentiment/analysis"}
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


async def _fetch_flash() -> dict[str, Any]:
    """最近 10 条同花快讯。create_time 是 unix 时间戳（int），转可读。"""
    from datetime import datetime
    data = await fetch_json("/api/v1/sources/ths_flash/latest", {"limit": 10})
    items = (data or {}).get("items") or data or []

    def _fmt_ts(v: Any) -> str | None:
        if v is None:
            return None
        if isinstance(v, (int, float)):
            try:
                return datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M:%S")
            except (OSError, ValueError, OverflowError):
                return str(v)
        return str(v)[:19]

    return {
        "count": len(items) if isinstance(items, list) else 0,
        "items": [
            {
                "time": _fmt_ts(it.get("create_time")),
                "title": it.get("title"),
                "summary": (it.get("summary") or "")[:200],
                "url": it.get("url"),
            }
            for it in (items if isinstance(items, list) else [])
        ],
        "_source": "sources/ths_flash/latest",
    }


async def _fetch_breadth() -> dict[str, Any]:
    """已停更的全市场成交额/涨跌家数历史快照。"""
    data = await fetch_json("/api/v1/xtick/amount", {})
    if not data or not data.get("found"):
        return {
            "error": "no_data",
            "available": False,
            "degraded": True,
            "reason": "historical_market_amount_stat_empty",
            "source": "market_amount_stat",
            "data_as_of": (data or {}).get("data_as_of"),
            "stale": True,
            "collection_stopped_on": "2026-09-04",
        }
    return {
        "available": True,
        "trade_date": data.get("trade_date"),
        "szcje": data.get("szcje"),
        "shcje": data.get("shcje"),
        "bjcje": data.get("bjcje"),
        "hscje": data.get("hscje"),
        "hsjcje": data.get("hsjcje"),
        "up": data.get("up"),
        "down": data.get("down"),
        "fair": data.get("fair"),
        "up_down_ratio": round((data.get("up") or 0) / max((data.get("down") or 1), 1), 2),
        "data_as_of": data.get("data_as_of") or data.get("trade_date"),
        "stale": True,
        "collection_stopped_on": data.get("collection_stopped_on") or "2026-09-04",
        "note": data.get("note"),
        "_source": "market_amount_stat (历史快照，采集已停)",
    }


_FETCHER_MAP: dict[str, tuple[Any, str]] = {
    "indices":    (_fetch_indices, "realtime/quotes"),
    "hsgt_north": (_fetch_hsgt_north, "tushare/flow/hsgt/top10"),
    "sector_top": (_fetch_sector_top, "tushare/index/sector/sw"),
    "topics":     (_fetch_topics, "sources/yp_topic"),
    "sentiment":  (_fetch_sentiment, "sentiment/analysis"),
    "flash":      (_fetch_flash, "sources/ths_flash"),
    "breadth":    (_fetch_breadth, "market_amount_stat (historical)"),
}


def _resolve_includes(preset: str, include: str) -> tuple[list[str], JSONResponse | None]:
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
            content={"error": "bad_preset", "detail": f"未知 preset: {preset!r}",
                     "valid": sorted(PRESETS.keys())},
        )
    return list(PRESETS[preset]), None


@router.get("/market-dossier")
async def market_dossier(
    preset: str = Query("basic", description=f"预设组合：{'/'.join(PRESETS.keys())}"),
    include: str = Query("", description="逗号分隔字段，覆盖 preset；合法值：" + "/".join(sorted(VALID_FIELDS))),
):
    """A 股大盘综述 — 三大指数 + 北向 + 板块 + 题材 + 情绪 + 快讯。

    用法：
        GET /api/v1/composite/market-dossier                  # basic preset (全 6 字段)
        GET /api/v1/composite/market-dossier?preset=minimal   # 只看 indices+sentiment
        GET /api/v1/composite/market-dossier?include=indices,sector_top
    """
    fields, err = _resolve_includes(preset, include)
    if err:
        return err

    plan = {
        f: (functools.partial(_FETCHER_MAP[f][0]), _FETCHER_MAP[f][1])
        for f in fields
    }
    results, meta = await gather_fields(plan)

    return {
        "scope": "A 股全市场",
        "preset": preset if not include else "(include-override)",
        **results,
        "_meta": meta,
    }
