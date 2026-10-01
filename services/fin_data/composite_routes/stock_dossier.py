"""/api/v1/composite/stock-dossier — A 股个股综述。

一次拉 4-8 个维度合一返回，对标 mx_data 但走本地 fin-data 数据栈：

  Basic preset (默认, 4 项)：
    quote          实时报价（腾讯）
    fundamentals   PE/PB/换手/市值 (stock_daily_basic) + ROE/营收同比 (fina_indicator)
    moneyflow_5d   最近 5 个交易日主力净流入累计 (aspd_moneyflow)
    announcements  最近 5 条巨潮公告 (aspd_announcements)

  扩展字段 (include=...)：
    research       最近 3 条研报 + 评级分布 (aspd_research)
    eps_forecast   未来 1-3 年一致预期 EPS (aspd_eps_forecast)
    f10_summary    通达信"公司概况"前 800 字 (aspd_f10，慢)
    financials     最新一期三大表关键 12 字段 (fina/income + balancesheet + cashflow)

成本：basic preset 4 字段并发 ~1-2 秒；full preset 8 字段并发 ~3-5 秒（受 f10/mootdx 限制）。
失败：字段级降级——任一上游 503 该字段 {error}，dossier 整体仍 200。
"""

from __future__ import annotations

import asyncio
import functools
import time
from typing import Any

import httpx
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.dossier_identity import enrich_subject

from ._fetchers import fetch_json, gather_fields, wrap_failure  # noqa: F401

router = APIRouter()

VALID_FIELDS = {
    "quote", "fundamentals", "moneyflow_5d", "announcements",
    "research", "eps_forecast", "f10_summary", "financials", "shareholders",
}
PRESETS = {
    "basic":         ["quote", "fundamentals", "moneyflow_5d", "announcements"],
    "fundamentals":  ["quote", "fundamentals", "financials", "eps_forecast", "research", "shareholders"],
    "trading":       ["quote", "fundamentals", "moneyflow_5d", "research"],
    "full":          sorted(VALID_FIELDS),
}

MONEYFLOW_FIELD_TIMEOUT = 2.25
MONEYFLOW_CACHE_TTL = 120.0
MONEYFLOW_CACHE_MAXSIZE = 512
_moneyflow_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _moneyflow_failure(
    error: str,
    detail: str,
    *,
    status_code: int | None = None,
) -> dict[str, Any]:
    """Represent unavailable data explicitly so callers never infer a real zero."""
    return {
        "error": error,
        "detail": detail,
        "source": "aspd/moneyflow/daily120",
        "status_code": status_code,
        "available": False,
        "zero_filled": False,
    }


def _ts_code(code: str) -> str:
    """6 位 → Tushare ts_code (600519.SH / 000001.SZ / 920118.BJ)。"""
    if code.startswith("6"):
        return f"{code}.SH"
    if code.startswith(("4", "8", "9")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def _qq_symbol(code: str) -> str:
    """6 位 → 腾讯行情 symbol (sh600519 / sz000001)。"""
    if code.startswith("6"):
        return f"sh{code}"
    if code.startswith(("4", "8", "9")):
        return f"bj{code}"
    return f"sz{code}"


# ─── 字段 fetchers ──────────────────────────────────────────────────────────


async def _fetch_quote(code: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/realtime/quotes", {"symbols": _qq_symbol(code)})
    items = (data or {}).get("items") or data or []
    if not items:
        return {"error": "no_quote", "source": "realtime/quotes"}
    item = items[0] if isinstance(items, list) else items
    # 抽核心字段，扔掉冗余
    return {
        "name": item.get("name"),
        "price": item.get("last") or item.get("price"),
        "change": item.get("change"),
        "change_percent": item.get("change_percent") or item.get("changePercent"),
        "open": item.get("open"),
        "high": item.get("high"),
        "low": item.get("low"),
        "volume": item.get("volume") or item.get("vol"),
        "amount": item.get("amount"),
        "_source": "realtime/quotes (腾讯)",
    }


async def _fetch_fundamentals(code: str) -> dict[str, Any]:
    ts_code = _ts_code(code)
    # 并发两个 sub call：daily_basic（最近）+ fina_indicator（最新一期）
    import asyncio as _aio
    basic_task = fetch_json("/api/v1/tushare/stock/daily-basic", {"ts_code": ts_code, "limit": 1})
    fina_task = fetch_json("/api/v1/tushare/fina/indicator", {"ts_code": ts_code, "limit": 1})
    basic_res, fina_res = await _aio.gather(basic_task, fina_task, return_exceptions=True)

    out: dict[str, Any] = {"_source": "tushare/stock_daily_basic + fina/indicator"}
    if isinstance(basic_res, dict):
        items = basic_res.get("items") or []
        if items:
            b = items[0]
            out.update({
                "trade_date": b.get("trade_date"),
                "pe": b.get("pe"),
                "pe_ttm": b.get("pe_ttm"),
                "pb": b.get("pb"),
                "turnover_rate": b.get("turnover_rate"),
                "total_mv": b.get("total_mv"),  # 总市值（万元）
                "circ_mv": b.get("circ_mv"),    # 流通市值
            })
    if isinstance(fina_res, dict):
        items = fina_res.get("items") or []
        if items:
            f = items[0]
            out.update({
                "report_period": f.get("end_date"),
                "roe": f.get("roe"),
                "roa": f.get("roa"),
                "gross_margin": f.get("grossprofit_margin"),
                "net_margin": f.get("netprofit_margin"),
                "debt_to_assets": f.get("debt_to_assets"),
                "tr_yoy": f.get("tr_yoy"),               # 营收同比
                "netprofit_yoy": f.get("netprofit_yoy"), # 净利同比
            })
    return out


async def _fetch_moneyflow_5d(code: str) -> dict[str, Any]:
    now = time.monotonic()
    cached = _moneyflow_cache.get(code)
    if cached is not None:
        expires_at, payload = cached
        if expires_at > now:
            result = dict(payload)
            result["_cache"] = {"hit": True, "ttl_seconds": MONEYFLOW_CACHE_TTL}
            return result
        _moneyflow_cache.pop(code, None)

    try:
        data = await asyncio.wait_for(
            fetch_json(
                "/api/v1/aspd/moneyflow/daily120",
                {"code": code, "quick": "true"},
            ),
            timeout=MONEYFLOW_FIELD_TIMEOUT,
        )
    except asyncio.TimeoutError:
        return _moneyflow_failure(
            "upstream_timeout",
            (
                "aspd/moneyflow/daily120 quick request exceeded "
                f"{MONEYFLOW_FIELD_TIMEOUT}s; values were not zero-filled"
            ),
            status_code=504,
        )
    except httpx.HTTPStatusError as exc:
        detail = str(exc)
        try:
            body = exc.response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            detail = str(body.get("detail") or body.get("error") or detail)
        return _moneyflow_failure(
            "upstream_unavailable",
            detail[:300],
            status_code=exc.response.status_code,
        )
    records = (data or {}).get("records") or []
    if not records:
        return _moneyflow_failure("no_records", "upstream returned no records")
    last5 = sorted(records, key=lambda row: str(row.get("time") or ""))[-5:]
    main_sum = sum(r.get("main_net", 0) for r in last5)
    super_sum = sum(r.get("super_net", 0) for r in last5)
    large_sum = sum(r.get("large_net", 0) for r in last5)
    result = {
        "available": True,
        "days": len(last5),
        "date_range": f"{last5[0]['time']} ~ {last5[-1]['time']}",
        "main_net_5d_yuan": round(main_sum, 2),
        "main_net_5d_wan": round(main_sum / 10000, 1),
        "super_net_5d_wan": round(super_sum / 10000, 1),
        "large_net_5d_wan": round(large_sum / 10000, 1),
        "daily": [
            {"date": r["time"], "main_wan": round(r.get("main_net", 0) / 10000, 1)}
            for r in last5
        ],
        "_source": "aspd/moneyflow/daily120 (东财 push2his)",
    }
    # Only successful payloads are cached: failures must stay visible in failed_fields.
    expired = [key for key, (deadline, _) in _moneyflow_cache.items() if deadline <= now]
    for key in expired:
        _moneyflow_cache.pop(key, None)
    if len(_moneyflow_cache) >= MONEYFLOW_CACHE_MAXSIZE:
        _moneyflow_cache.pop(next(iter(_moneyflow_cache)))
    _moneyflow_cache[code] = (now + MONEYFLOW_CACHE_TTL, dict(result))
    result["_cache"] = {"hit": False, "ttl_seconds": MONEYFLOW_CACHE_TTL}
    return result


async def _fetch_shareholders(code: str) -> dict[str, Any]:
    """读取已停更的股东户数 / 十大股东 / 十大流通股东 / 股本历史快照。"""
    data = await fetch_json("/api/v1/xtick/fundamental", {"symbol": code, "limit": 6})
    if not data or not isinstance(data, dict):
        return {
            "error": "no_data",
            "available": False,
            "degraded": True,
            "source": "fundamental_* historical tables",
            "data_as_of": None,
            "stale": True,
            "collection_stopped_on": "2026-09-04",
        }
    if data.get("symbol") is None and data.get("shareholder_count") is None:
        return {
            "error": "no_data",
            "available": False,
            "degraded": True,
            "source": "fundamental_* historical tables",
            "data_as_of": data.get("data_as_of"),
            "stale": True,
            "collection_stopped_on": "2026-09-04",
        }
    counts = data.get("shareholder_count") or []
    capital = data.get("share_capital") or []
    latest_count = counts[0] if counts else None
    latest_capital = capital[0] if capital else None
    return {
        "available": bool(counts or capital or data.get("top_holder") or data.get("top_flow_holder")),
        "holder_count_latest": latest_count,
        "holder_count_trend": [
            {"report_date": c.get("report_date"), "holder": c.get("holder")} for c in counts
        ],
        "share_capital_latest": latest_capital,
        "top_holder_latest": (data.get("top_holder") or [])[:10],
        "top_flow_holder_latest": (data.get("top_flow_holder") or [])[:10],
        "data_as_of": data.get("data_as_of"),
        "stale": True,
        "collection_stopped_on": data.get("collection_stopped_on") or "2026-09-04",
        "note": data.get("note"),
        "_source": "fundamental_* (历史快照，采集已停)",
    }


async def _fetch_announcements(code: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/aspd/announcements",
                            {"code": code, "page_size": 5, "page_num": 1})
    records = (data or {}).get("records") or []
    return {
        "count": len(records),
        "items": [
            {"date": r.get("date"), "title": r.get("title"), "url": r.get("url")}
            for r in records
        ],
        "_source": "aspd/announcements (cninfo)",
    }


async def _fetch_research(code: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/aspd/research/reports",
                            {"code": code, "max_pages": 1})
    records = (data or {}).get("records") or []
    top3 = records[:3]
    # 统计最近 30 天评级分布
    from datetime import datetime, timedelta
    cutoff = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    recent_30d = [r for r in records if (r.get("publishDate") or "")[:10] >= cutoff]
    rating_count: dict[str, int] = {}
    for r in recent_30d:
        rating = (r.get("emRatingName") or "未评级").strip()
        rating_count[rating] = rating_count.get(rating, 0) + 1
    return {
        "total": data.get("total", len(records)) if data else len(records),
        "recent_30d_count": len(recent_30d),
        "recent_30d_rating_distribution": rating_count,
        "top3": [
            {
                "date": (r.get("publishDate") or "")[:10],
                "org": r.get("orgSName"),
                "title": r.get("title"),
                "rating": r.get("emRatingName"),
                "this_year_eps": r.get("predictThisYearEps"),
                "next_year_eps": r.get("predictNextYearEps"),
            }
            for r in top3
        ],
        "_source": "aspd/research/reports (东财)",
    }


async def _fetch_eps_forecast(code: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/aspd/eps-forecast", {"code": code})
    records = (data or {}).get("records") or []
    return {
        "count": len(records),
        "items": records,
        "_source": "aspd/eps-forecast (同花顺)",
    }


async def _fetch_f10_summary(code: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/aspd/f10",
                            {"code": code, "categories": "公司概况", "truncate": 800})
    sections = (data or {}).get("sections") or {}
    text = sections.get("公司概况", "")
    return {
        "company_overview": text,
        "truncated": "公司概况" in (data.get("truncated_keys") or []) if data else False,
        "_source": "aspd/f10 (通达信 TCP)",
    }


async def _fetch_financials(code: str) -> dict[str, Any]:
    ts_code = _ts_code(code)
    import asyncio as _aio
    income_task = fetch_json("/api/v1/tushare/fina/income", {"ts_code": ts_code, "limit": 1})
    bs_task = fetch_json("/api/v1/tushare/fina/balancesheet", {"ts_code": ts_code, "limit": 1})
    cf_task = fetch_json("/api/v1/tushare/fina/cashflow", {"ts_code": ts_code, "limit": 1})
    inc, bs, cf = await _aio.gather(income_task, bs_task, cf_task, return_exceptions=True)

    def _first_item(res):
        if isinstance(res, dict):
            items = res.get("items") or []
            return items[0] if items else {}
        return {}

    inc_i, bs_i, cf_i = _first_item(inc), _first_item(bs), _first_item(cf)
    return {
        "report_period": inc_i.get("end_date") or bs_i.get("end_date") or cf_i.get("end_date"),
        "income": {
            "total_revenue": inc_i.get("total_revenue"),
            "revenue": inc_i.get("revenue"),
            "operate_profit": inc_i.get("operate_profit"),
            "n_income": inc_i.get("n_income"),
            "n_income_attr_p": inc_i.get("n_income_attr_p"),
        },
        "balance": {
            "total_assets": bs_i.get("total_assets"),
            "total_liab": bs_i.get("total_liab"),
            "total_hldr_eqy_inc_min_int": bs_i.get("total_hldr_eqy_inc_min_int"),
            "money_cap": bs_i.get("money_cap"),
        },
        "cashflow": {
            "n_cashflow_act": cf_i.get("n_cashflow_act"),
            "n_cashflow_inv_act": cf_i.get("n_cashflow_inv_act"),
            "n_cash_flows_fnc_act": cf_i.get("n_cash_flows_fnc_act"),
        },
        "_source": "tushare/fina/income+balancesheet+cashflow",
    }


# ─── 路由 ──────────────────────────────────────────────────────────────────


_FETCHER_MAP: dict[str, tuple[Any, str]] = {
    "quote":         (_fetch_quote, "realtime/quotes"),
    "fundamentals":  (_fetch_fundamentals, "tushare/daily-basic+fina/indicator"),
    "moneyflow_5d":  (_fetch_moneyflow_5d, "aspd/moneyflow/daily120"),
    "announcements": (_fetch_announcements, "aspd/announcements"),
    "research":      (_fetch_research, "aspd/research/reports"),
    "eps_forecast":  (_fetch_eps_forecast, "aspd/eps-forecast"),
    "f10_summary":   (_fetch_f10_summary, "aspd/f10 (mootdx)"),
    "financials":    (_fetch_financials, "tushare/fina/income+bs+cf"),
    "shareholders":  (_fetch_shareholders, "fundamental_* (historical)"),
}


def _resolve_includes(preset: str, include: str) -> tuple[list[str], JSONResponse | None]:
    """preset + include 解析为字段列表。返回 (fields, error_response_if_invalid)。"""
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


@router.get("/stock-dossier")
async def stock_dossier(
    code: str = Query(..., description="A 股代码 6 位（如 600519）"),
    preset: str = Query("basic", description=f"预设组合：{'/'.join(PRESETS.keys())}"),
    include: str = Query("", description="逗号分隔字段，覆盖 preset；合法值见 VALID_FIELDS"),
):
    """A 股个股综述（对标 mx_data 但走 fin-data 本地数据栈）。

    用法：
        GET /api/v1/composite/stock-dossier?code=600519                  # basic preset
        GET /api/v1/composite/stock-dossier?code=600519&preset=full      # 全部 8 字段
        GET /api/v1/composite/stock-dossier?code=600519&include=quote,research

    返回：{ code, ts_code, ...fields..., _meta }
    任一字段失败 → 该字段 {error, source, ...}，dossier 整体仍 200。
    """
    code = (code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": "code 必须是 6 位数字"},
        )

    fields, err = _resolve_includes(preset, include)
    if err:
        return err

    # 构造 functools.partial 提前绑定 code 给每个 fetcher
    plan = {
        f: (functools.partial(_FETCHER_MAP[f][0], code), _FETCHER_MAP[f][1])
        for f in fields
    }
    results, meta = await gather_fields(plan)

    out = {
        "code": code,
        "ts_code": _ts_code(code),
        "preset": preset if not include else "(include-override)",
        **results,
        "_meta": meta,
    }
    return enrich_subject(out, code=code, symbol=out["ts_code"], market="A")
