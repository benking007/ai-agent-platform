"""/api/v1/composite/industry-dossier — A 股行业 / 板块综述（申万体系）。

Subject 输入（二选一）：
  ?keyword=半导体        在申万 sector 列表里子串匹配，自动取最相关 1 个
  ?ind=801081.SI         申万 ts_code 精准查询（.SI 可省略）

字段：
  resolution    解析过程：keyword 匹配到哪个 ts_code/name，匹配方式
  overview      当日行业基础（pct/close/pe/pb/mv/vol/amount）
  trend_5d      近 5 个交易日走势
  leaders       industry-leaders 池里能否匹配（按 name 模糊）
  topics        近期 yp_topic 中含 keyword 的 5 条

basic preset 默认包含 4 数据字段（resolution 始终返回）。
"""

from __future__ import annotations

import functools
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ._fetchers import fetch_json, gather_fields

router = APIRouter()

VALID_FIELDS = {"overview", "trend_5d", "leaders", "topics"}
PRESETS = {
    "basic": sorted(VALID_FIELDS),
    "minimal": ["overview", "trend_5d"],
}


def _normalize_ind(raw: str) -> str:
    raw = (raw or "").strip().upper()
    if not raw:
        return ""
    if "." in raw:
        return raw
    return f"{raw}.SI"


async def _resolve_subject(keyword: str, ind: str) -> dict[str, Any]:
    """解析行业入参。返回 {ts_code, name, matched_via, candidates?}。"""
    # 优先精准 ind
    if ind:
        ts = _normalize_ind(ind)
        # 直接拿当日数据验证存在
        end = datetime.now()
        start = end - timedelta(days=14)
        data = await fetch_json("/api/v1/tushare/index/sector/sw",
                                {"ts_code": ts,
                                 "start_date": start.strftime("%Y%m%d"),
                                 "end_date": end.strftime("%Y%m%d")})
        items = (data or {}).get("items") or []
        if items:
            return {"ts_code": ts, "name": items[0].get("name"),
                    "matched_via": "ind_exact", "input": ind}
        return {"error": "ind_not_found", "input": ind, "tried_ts_code": ts}

    if not keyword:
        return {"error": "missing_subject",
                "detail": "需提供 ?keyword=<行业名> 或 ?ind=<申万代码>"}

    # keyword 子串匹配：拉最近一交易日全 sector，按 name 包含关键词过滤
    end = datetime.now()
    for back in range(7):
        d = end - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        td = d.strftime("%Y%m%d")
        data = await fetch_json("/api/v1/tushare/index/sector/sw",
                                {"trade_date": td, "level": "L1"})
        items = (data or {}).get("items") or []
        if items:
            break
    else:
        return {"error": "no_sector_data_available", "keyword": keyword}

    kw = keyword.strip()
    hits = [it for it in items if kw in (it.get("name") or "")]
    if not hits:
        return {"error": "keyword_no_match", "keyword": kw,
                "_hint": "尝试更短的关键词或换用 ?ind=<申万代码>"}

    # 优先级：完全匹配 > 801* SW 主行业 > 850* SW 三级
    def _rank(it: dict[str, Any]) -> tuple[int, int, int]:
        nm = it.get("name") or ""
        code = it.get("ts_code") or ""
        return (
            0 if nm == kw else 1,                              # 完全匹配优先
            0 if code.startswith("801") else 1,                # 801* L1/L2 优先于 850* L3
            len(nm),                                           # 同等优先级下更短的名字更通用
        )
    hits.sort(key=_rank)
    pick = hits[0]
    return {
        "ts_code": pick.get("ts_code"),
        "name": pick.get("name"),
        "matched_via": "keyword_substr",
        "input": kw,
        "candidates": [{"ts_code": h.get("ts_code"), "name": h.get("name"),
                        "pct_change": h.get("pct_change")} for h in hits[:5]],
    }


async def _fetch_overview(ts_code: str) -> dict[str, Any]:
    """行业基础 — 当日 sector 一条。"""
    end = datetime.now()
    start = end - timedelta(days=7)
    data = await fetch_json("/api/v1/tushare/index/sector/sw",
                            {"ts_code": ts_code,
                             "start_date": start.strftime("%Y%m%d"),
                             "end_date": end.strftime("%Y%m%d")})
    items = (data or {}).get("items") or []
    if not items:
        return {"error": "no_data", "ts_code": ts_code,
                "_source": "tushare/index/sector/sw"}
    it = items[0]
    return {
        "ts_code": it.get("ts_code"),
        "name": it.get("name"),
        "trade_date": it.get("trade_date"),
        "close": it.get("close"),
        "open": it.get("open"),
        "high": it.get("high"),
        "low": it.get("low"),
        "pct_change": it.get("pct_change"),
        "vol": it.get("vol"),
        "amount": it.get("amount"),
        "pe": it.get("pe"),
        "pb": it.get("pb"),
        "float_mv": it.get("float_mv"),
        "total_mv": it.get("total_mv"),
        "_source": "tushare/index/sector/sw (申万)",
    }


async def _fetch_trend_5d(ts_code: str) -> dict[str, Any]:
    """近 5 个交易日走势。"""
    end = datetime.now()
    start = end - timedelta(days=14)
    data = await fetch_json("/api/v1/tushare/index/sector/sw",
                            {"ts_code": ts_code,
                             "start_date": start.strftime("%Y%m%d"),
                             "end_date": end.strftime("%Y%m%d")})
    items = ((data or {}).get("items") or [])[:5]
    if not items:
        return {"error": "no_trend_data", "ts_code": ts_code,
                "_source": "tushare/index/sector/sw"}
    return {
        "ts_code": ts_code,
        "count": len(items),
        "items": [
            {"trade_date": it.get("trade_date"),
             "close": it.get("close"),
             "pct_change": it.get("pct_change"),
             "amount": it.get("amount")}
            for it in items
        ],
        "_source": "tushare/index/sector/sw (申万 5 日)",
    }


async def _fetch_leaders(name: str) -> dict[str, Any]:
    """在 industry-leaders 池里按行业 name 模糊匹配 → 拉 top leaders。"""
    if not name:
        return {"error": "no_industry_name"}
    # 1) 拉 categories（全量，本地数据小）
    cats_data = await fetch_json("/api/v1/industry-leaders/categories", {})
    cats = (cats_data or {}).get("industries") or []
    # 关键词在 category name 子串匹配
    matched_cats = [c for c in cats if name in (c.get("name") or "")
                    or (c.get("name") or "") in name][:3]
    if not matched_cats:
        return {"matched_categories": [], "leaders": [],
                "_note": f"industry-leaders 池暂无『{name}』对应分类",
                "_source": "industry-leaders/categories"}
    leaders_acc: list[dict[str, Any]] = []
    for cat in matched_cats:
        ld_data = await fetch_json("/api/v1/industry-leaders/leaders",
                                   {"industry_code": cat.get("code"), "limit": 5})
        ld_items = (ld_data or {}).get("items") or []
        for it in ld_items[:5]:
            leaders_acc.append({
                "category": cat.get("name"),
                "category_code": cat.get("code"),
                "stock_code": it.get("stock_code"),
                "stock_name": it.get("stock_name"),
                "tier": it.get("tier"),
                "tag": it.get("tag"),
            })
    return {
        "matched_categories": [{"code": c.get("code"), "name": c.get("name")} for c in matched_cats],
        "count": len(leaders_acc),
        "leaders": leaders_acc[:10],
        "_source": "industry-leaders/categories + /leaders",
    }


async def _fetch_topics(name: str) -> dict[str, Any]:
    """yp_topic 最近 30 条里子串匹配。"""
    if not name:
        return {"error": "no_industry_name"}
    data = await fetch_json("/api/v1/sources/yp_topic/latest", {"limit": 30})
    items = (data or {}).get("items") or []
    hits = [it for it in items
            if name in (it.get("plate_name") or "")
            or name in (it.get("parent_name") or "")][:5]
    return {
        "count": len(hits),
        "items": [
            {
                "date": it.get("date"),
                "plate_name": it.get("plate_name"),
                "parent": it.get("parent_name"),
                "level": it.get("level"),
                "drive_logic": (it.get("drive_logic") or "")[:200],
            }
            for it in hits
        ],
        "_source": "sources/yp_topic/latest (子串过滤)",
    }


_FETCHER_MAP_TS: dict[str, tuple[Any, str]] = {
    "overview": (_fetch_overview, "tushare/index/sector/sw"),
    "trend_5d": (_fetch_trend_5d, "tushare/index/sector/sw"),
}
_FETCHER_MAP_NAME: dict[str, tuple[Any, str]] = {
    "leaders": (_fetch_leaders, "industry-leaders/categories"),
    "topics":  (_fetch_topics,  "sources/yp_topic"),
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


@router.get("/industry-dossier")
async def industry_dossier(
    keyword: str = Query("", description="行业关键词（如『半导体』『白酒』），与 ind 二选一"),
    ind: str = Query("", description="申万 ts_code（如 801081 或 801081.SI），与 keyword 二选一"),
    preset: str = Query("basic", description=f"预设组合：{'/'.join(PRESETS.keys())}"),
    include: str = Query("", description="逗号分隔字段，覆盖 preset；合法值：" + "/".join(sorted(VALID_FIELDS))),
):
    """A 股行业综述 — 申万行业，keyword/ind 解析 + 4 字段。

    用法：
        GET /api/v1/composite/industry-dossier?keyword=半导体
        GET /api/v1/composite/industry-dossier?ind=801081
        GET /api/v1/composite/industry-dossier?keyword=白酒&preset=minimal
    """
    resolution = await _resolve_subject(keyword, ind)
    if resolution.get("error"):
        return JSONResponse(status_code=400, content={
            "error": resolution.get("error"),
            "detail": resolution.get("detail") or resolution.get("_hint"),
            "input": resolution.get("input"),
        })

    ts_code = resolution["ts_code"]
    name = resolution["name"]

    fields, err = _resolve_includes(preset, include)
    if err:
        return err

    plan: dict[str, tuple[Any, str]] = {}
    for f in fields:
        if f in _FETCHER_MAP_TS:
            fn, src = _FETCHER_MAP_TS[f]
            plan[f] = (functools.partial(fn, ts_code), src)
        else:
            fn, src = _FETCHER_MAP_NAME[f]
            plan[f] = (functools.partial(fn, name), src)
    results, meta = await gather_fields(plan)

    return {
        "subject": "申万行业",
        "resolution": resolution,
        "preset": preset if not include else "(include-override)",
        **results,
        "_meta": meta,
    }
