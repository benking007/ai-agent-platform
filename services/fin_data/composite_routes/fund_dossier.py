"""/api/v1/composite/fund-dossier — ETF / 公募基金综述。

Subject 输入：
  ?code=510300         6 位代码，自动猜 ETF 后缀（.SH/.SZ）和 OF 后缀
  ?ts_code=001186.OF   完整代码

字段：
  info         基础信息（管理人/跟踪指数/规模），ETF 优先 etf/basic，OF 跳过
  nav_5d       最近 5 个净值
  portfolio    最近一期持仓 top 12（按 stk_mkv_ratio 排）
  manager      当前在任经理（end_date 为空的）
  resonance    [ETF only] 国家队五灯共振 + stable 买卖点（Resonance 8002，仅 6 位场内 ETF 适用）
"""

from __future__ import annotations

import functools
import time
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.dossier_identity import enrich_subject

from ._fetchers import fetch_json, gather_fields
from ._resonance_client import (
    RESONANCE_BASE_URL,
    RESONANCE_UPSTREAM_TIP,
    composite_fields_from_overview,
    lights_from_indicators,
    resonance_get,
)

router = APIRouter()

VALID_FIELDS = {"info", "nav_5d", "portfolio", "manager", "resonance"}
PRESETS = {
    "basic": sorted(VALID_FIELDS),
    "minimal": ["info", "nav_5d"],
    "signal": ["info", "resonance"],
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



# ─── resonance：国家队 ETF 五灯共振（Resonance 8002）────────────────────────
# 投资学逻辑：国家队经由宽基 ETF 进出，份额流向/交易方向/价格位置是其动作的
# 高信噪比观测窗口。单只 ETF 的五灯判定（红=风险/出货, 绿=机会/吸筹）+ 综合概率
# + 历史买卖点，构成"此刻国家队对该 ETF 在买还是卖"的事实信号矩阵。
# 仅 6 位场内 ETF 适用（OF/场外无对应共振数据）。
_RESONANCE_CACHE_TTL = 60.0
_resonance_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _latest_regime(trades_payload: dict[str, Any] | None) -> str | None:
    regimes = (trades_payload or {}).get("regimes") or []
    if not regimes:
        return None
    last = regimes[-1]
    if isinstance(last, dict):
        return last.get("regime")
    return None


async def _fetch_resonance(ts_code: str) -> dict[str, Any]:
    """单 ETF 共振信号：overview（五灯）+ trades stable 买卖点 + 可用策略版本。"""
    import asyncio
    import httpx

    code6 = ts_code.split(".")[0]
    if not (ts_code.endswith(".SH") or ts_code.endswith(".SZ")):
        return {"applicable": False, "reason": "非场内 ETF，无国家队共振数据",
                "_source": "resonance:8002"}

    now = time.time()
    cached = _resonance_cache.get(code6)
    if cached and now - cached[0] < _RESONANCE_CACHE_TTL:
        out = dict(cached[1])
        out["_cached"] = "resonance_ttl60s"
        out["_cache_age_sec"] = round(now - cached[0], 1)
        return out

    async with httpx.AsyncClient(base_url=RESONANCE_BASE_URL, timeout=8.0) as client:
        overview_raw, trades_raw, versions_raw = await asyncio.gather(
            resonance_get(client, "/api/resonance/overview", params={"code": code6}),
            resonance_get(client, "/api/resonance/trades", params={"code": code6, "version": "stable"}),
            resonance_get(client, "/api/resonance/trades/versions"),
        )

    overview = overview_raw if isinstance(overview_raw, dict) else None
    trades = trades_raw if isinstance(trades_raw, dict) else None
    versions_map = versions_raw if isinstance(versions_raw, dict) else {}

    if not overview:
        return {"applicable": True, "error": "overview 拉取失败（Resonance 8002 不可用或代码不在监控池）",
                "_source": "resonance:8002"}

    lights = lights_from_indicators(overview.get("indicators"))
    composite_prob, composite_signal = composite_fields_from_overview(overview, lights)

    recent_trades = []
    if trades and trades.get("trades"):
        recent_trades = trades["trades"][-3:]

    strategy_versions = versions_map.get(code6) or ["stable"]

    out = {
        "applicable": True,
        "code": code6,
        "name": overview.get("name"),
        "as_of": overview.get("date"),
        "safe_end": overview.get("safe_end"),
        "verdict": overview.get("verdict"),
        "red_count": overview.get("red_count"),
        "green_count": overview.get("green_count"),
        "composite_prob": composite_prob,
        "composite_signal": composite_signal,
        "lights": lights,
        "recent_trades": recent_trades,
        "strategy_version": (trades or {}).get("version") or "stable",
        "strategy_versions": strategy_versions,
        "latest_regime": _latest_regime(trades),
        "resonance_upstream_tip": RESONANCE_UPSTREAM_TIP,
        "_source": "resonance:8002 (overview+trades stable)",
        "_hint": ("五灯判定：红=风险/出货、绿=机会/吸筹；同色灯≥3 即共振。"
                  "第 3 盏灯 upstream 口径为 composite_signal（综合吸筹/出货概率）。"
                  "recent_trades 为策略层历史买卖点(事实，非建议)。fin-data 只给信号矩阵，LLM 自行综合"),
    }
    _resonance_cache[code6] = (time.time(), out)
    return out


_FETCHER_MAP: dict[str, tuple[Any, str]] = {
    "info":      (_fetch_info,      "tushare/etf/basic"),
    "nav_5d":    (_fetch_nav_5d,    "tushare/fund/nav"),
    "portfolio": (_fetch_portfolio, "tushare/fund/portfolio"),
    "manager":   (_fetch_manager,   "tushare/fund/manager"),
    "resonance": (_fetch_resonance, "resonance:8002"),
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

    suffix = ts.rsplit(".", 1)[-1] if "." in ts else ""
    market = suffix if suffix in {"SH", "SZ", "BJ", "HK", "US"} else "A"
    return enrich_subject(
        {
            "scope": "公募基金 / ETF",
            "resolution": resolution,
            "preset": preset if not include else "(include-override)",
            **results,
            "_meta": meta,
        },
        symbol=ts,
        market=market,
    )
