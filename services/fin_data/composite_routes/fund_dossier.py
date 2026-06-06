"""/api/v1/composite/fund-dossier — ETF / 公募基金综述。

Subject 输入：
  ?code=510300         6 位代码，自动猜 ETF 后缀（.SH/.SZ）和 OF 后缀
  ?ts_code=001186.OF   完整代码

字段：
  info         基础信息（管理人/跟踪指数/规模），ETF 优先 etf/basic，OF 跳过
  nav_5d       最近 5 个净值
  portfolio    最近一期持仓 top 12（按 stk_mkv_ratio 排）
  manager      当前在任经理（end_date 为空的）
"""

from __future__ import annotations

import functools
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ._fetchers import fetch_json, gather_fields

router = APIRouter()

VALID_FIELDS = {"info", "nav_5d", "portfolio", "manager"}
PRESETS = {
    "basic": sorted(VALID_FIELDS),
    "minimal": ["info", "nav_5d"],
}


def _guess_ts_codes(code: str) -> list[str]:
    """6 位 code → 可能的 ts_code 列表（按优先级）。"""
    code = (code or "").strip().upper()
    if not code:
        return []
    if "." in code:
        return [code]
    # 510/511/512/513/515/516/518/588 等 SH ETF
    if code.startswith(("5", "588")):
        return [f"{code}.SH", f"{code}.OF"]
    # 159/160/161/162/163/164/165/167/168 SZ ETF/LOF
    if code.startswith(("15", "16")):
        return [f"{code}.SZ", f"{code}.OF"]
    # 其它默认场外
    return [f"{code}.OF"]


async def _resolve_ts_code(code: str, ts_code: str) -> dict[str, Any]:
    """决定真实 ts_code。优先 ts_code 参数；否则按 code 猜并试探。"""
    if ts_code:
        return {"ts_code": ts_code.strip().upper(), "matched_via": "ts_code_exact"}
    candidates = _guess_ts_codes(code)
    if not candidates:
        return {"error": "missing_subject",
                "detail": "需提供 ?code=<6位> 或 ?ts_code=<完整代码>"}
    # 试探：拉每个候选的 fund/nav limit=1，谁返回数据用谁
    for cand in candidates:
        data = await fetch_json("/api/v1/tushare/fund/nav",
                                {"ts_code": cand, "limit": 1})
        items = (data or {}).get("items") or []
        if items:
            return {"ts_code": cand, "matched_via": "nav_probe",
                    "tried": candidates}
    return {"error": "ts_code_not_found",
            "detail": f"code={code} 在 fund/nav 表里查不到，尝试过 {candidates}"}


async def _fetch_info(ts_code: str) -> dict[str, Any]:
    """ETF 优先用 etf/basic 拿信息；OF 暂无精确 basic 接口（fund/basic 不支持 ts_code 过滤）。"""
    if ts_code.endswith(".SH") or ts_code.endswith(".SZ"):
        data = await fetch_json("/api/v1/tushare/etf/basic", {"ts_code": ts_code})
        items = (data or {}).get("items") or []
        if items:
            it = items[0]
            return {
                "type": "ETF",
                "ts_code": ts_code,
                "name": it.get("extname") or it.get("csname"),
                "full_name": it.get("cname"),
                "index_code": it.get("index_code"),
                "index_name": it.get("index_name"),
                "mgr_name": it.get("mgr_name"),
                "custod_name": it.get("custod_name"),
                "exchange": it.get("exchange"),
                "list_date": it.get("list_date"),
                "list_status": it.get("list_status"),
                "mgt_fee": it.get("mgt_fee"),
                "_source": "tushare/etf/basic",
            }
    return {
        "type": "OF" if ts_code.endswith(".OF") else "unknown",
        "ts_code": ts_code,
        "_note": "OF/非 ETF basic 接口无 ts_code 过滤；name/经理见 manager 字段，持仓见 portfolio",
        "_source": "tushare/etf/basic (跳过)",
    }


async def _fetch_nav_5d(ts_code: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/tushare/fund/nav",
                            {"ts_code": ts_code, "limit": 5})
    items = (data or {}).get("items") or []
    if not items:
        return {"error": "no_nav_data", "ts_code": ts_code,
                "_source": "tushare/fund/nav"}
    return {
        "ts_code": ts_code,
        "count": len(items),
        "latest_nav": items[0].get("unit_nav"),
        "latest_date": items[0].get("nav_date"),
        "items": [
            {"nav_date": it.get("nav_date"),
             "unit_nav": it.get("unit_nav"),
             "accum_nav": it.get("accum_nav"),
             "adj_nav": it.get("adj_nav")}
            for it in items
        ],
        "_source": "tushare/fund/nav (近 5 期)",
    }


async def _fetch_portfolio(ts_code: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/tushare/fund/portfolio",
                            {"ts_code": ts_code, "limit": 12})
    items = (data or {}).get("items") or []
    if not items:
        return {"error": "no_portfolio", "ts_code": ts_code,
                "_source": "tushare/fund/portfolio",
                "_note": "纯 ETF / 短期基金 / 货币基金 通常无持仓明细"}
    # 同一期持仓按 stk_mkv_ratio 降序
    end_date = items[0].get("end_date")
    same_period = [it for it in items if it.get("end_date") == end_date]
    same_period.sort(key=lambda x: -(x.get("stk_mkv_ratio") or 0))
    return {
        "ts_code": ts_code,
        "report_period": end_date,
        "ann_date": items[0].get("ann_date"),
        "count": len(same_period),
        "items": [
            {"symbol": it.get("symbol"),
             "mkv": it.get("mkv"),
             "stk_mkv_ratio": it.get("stk_mkv_ratio"),
             "stk_float_ratio": it.get("stk_float_ratio")}
            for it in same_period[:12]
        ],
        "_source": "tushare/fund/portfolio",
    }


async def _fetch_manager(ts_code: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/tushare/fund/manager",
                            {"ts_code": ts_code, "limit": 10})
    items = (data or {}).get("items") or []
    if not items:
        return {"error": "no_manager", "ts_code": ts_code,
                "_source": "tushare/fund/manager"}
    active = [it for it in items if it.get("end_date") in (None, "")]
    return {
        "ts_code": ts_code,
        "active_count": len(active),
        "active": [
            {"name": it.get("name"),
             "gender": it.get("gender"),
             "edu": it.get("edu"),
             "begin_date": it.get("begin_date"),
             "resume_excerpt": (it.get("resume") or "")[:200]}
            for it in active
        ],
        "total_history": len(items),
        "_source": "tushare/fund/manager",
    }


_FETCHER_MAP: dict[str, tuple[Any, str]] = {
    "info":      (_fetch_info,      "tushare/etf/basic"),
    "nav_5d":    (_fetch_nav_5d,    "tushare/fund/nav"),
    "portfolio": (_fetch_portfolio, "tushare/fund/portfolio"),
    "manager":   (_fetch_manager,   "tushare/fund/manager"),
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


@router.get("/fund-dossier")
async def fund_dossier(
    code: str = Query("", description="基金代码（6 位），自动猜后缀；与 ts_code 二选一"),
    ts_code: str = Query("", description="完整代码（如 510300.SH 或 001186.OF）"),
    preset: str = Query("basic", description=f"预设组合：{'/'.join(PRESETS.keys())}"),
    include: str = Query("", description="逗号分隔字段，覆盖 preset；合法值：" + "/".join(sorted(VALID_FIELDS))),
):
    """ETF / 公募基金综述 — info + nav + portfolio + manager。

    用法：
        GET /api/v1/composite/fund-dossier?code=510300            # 自动猜成 510300.SH
        GET /api/v1/composite/fund-dossier?ts_code=001186.OF      # 场外基金
        GET /api/v1/composite/fund-dossier?code=159338            # 自动猜成 159338.SZ
    """
    resolution = await _resolve_ts_code(code, ts_code)
    if resolution.get("error"):
        return JSONResponse(status_code=400, content=resolution)
    ts = resolution["ts_code"]

    fields, err = _resolve_includes(preset, include)
    if err:
        return err

    plan = {
        f: (functools.partial(_FETCHER_MAP[f][0], ts), _FETCHER_MAP[f][1])
        for f in fields
    }
    results, meta = await gather_fields(plan)

    return {
        "scope": "公募基金 / ETF",
        "resolution": resolution,
        "preset": preset if not include else "(include-override)",
        **results,
        "_meta": meta,
    }
