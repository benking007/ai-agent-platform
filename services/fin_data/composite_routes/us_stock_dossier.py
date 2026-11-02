"""/api/v1/composite/us-stock-dossier — 美股个股综述。

Subject 输入：
  ?symbol=AAPL          ticker（自动 upper）

字段：
  quote          quote/daily 最新一行
  fundamentals   fina/indicator 最新季报
  quote_5d       近 5 个交易日
"""

from __future__ import annotations

import functools
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.dossier_identity import enrich_subject

from ._fetchers import fetch_json, gather_fields

router = APIRouter()

VALID_FIELDS = {"quote", "fundamentals", "quote_5d"}
PRESETS = {
    "basic": sorted(VALID_FIELDS),
    "minimal": ["quote", "fundamentals"],
}


async def _fetch_quote(symbol: str) -> dict[str, Any]:
    # 故意拉 5 行（与 _fetch_quote_5d 完全相同的 params），命中 in-flight 去重，
    # 避免连续打 us_daily 撞 1 次/分钟 限频。只取 items[0] 当今日 quote。
    data = await fetch_json("/api/v1/tushare/us/quote/daily",
                            {"ts_code": symbol, "limit": 5})
    items = (data or {}).get("items") or []
    if not items:
        return {"error": "no_quote", "symbol": symbol,
                "_source": "tushare/us/quote/daily"}
    it = items[0]
    return {
        "symbol": it.get("ts_code"),
        "trade_date": it.get("trade_date"),
        "close": it.get("close"),
        "open": it.get("open"),
        "high": it.get("high"),
        "low": it.get("low"),
        "pre_close": it.get("pre_close"),
        "pct_change": it.get("pct_change"),
        "vol": it.get("vol"),
        "amount": it.get("amount"),
        "vwap": it.get("vwap"),
        "_currency": "USD",
        "_source": "tushare/us/quote/daily",
    }


async def _fetch_fundamentals(symbol: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/tushare/us/fina/indicator",
                            {"ts_code": symbol, "limit": 1})
    items = (data or {}).get("items") or []
    source = (data or {}).get("_source") or "tushare/us/fina/indicator"
    if not items:
        return {"error": "no_fundamentals", "symbol": symbol,
                "_source": source}
    it = items[0]
    return {
        "name": it.get("security_name_abbr"),
        "end_date": it.get("end_date"),
        "report_type": it.get("report_type"),
        "ind_type": it.get("ind_type"),
        "date_type": it.get("date_type"),
        "currency": it.get("currency"),
        "operate_income": it.get("operate_income"),
        "operate_income_yoy": it.get("operate_income_yoy"),
        "gross_profit": it.get("gross_profit"),
        "gross_profit_yoy": it.get("gross_profit_yoy"),
        "parent_holder_netprofit": it.get("parent_holder_netprofit"),
        "parent_holder_netprofit_yoy": it.get("parent_holder_netprofit_yoy"),
        "basic_eps": it.get("basic_eps"),
        "diluted_eps": it.get("diluted_eps"),
        "gross_profit_ratio": it.get("gross_profit_ratio"),
        "net_profit_ratio": it.get("net_profit_ratio"),
        "roe_avg": it.get("roe_avg"),
        "roa": it.get("roa"),
        "_source": it.get("_source") or source,
    }


async def _fetch_quote_5d(symbol: str) -> dict[str, Any]:
    data = await fetch_json("/api/v1/tushare/us/quote/daily",
                            {"ts_code": symbol, "limit": 5})
    items = (data or {}).get("items") or []
    if not items:
        return {"error": "no_data", "symbol": symbol,
                "_source": "tushare/us/quote/daily"}
    return {
        "symbol": symbol,
        "count": len(items),
        "items": [
            {"trade_date": it.get("trade_date"),
             "close": it.get("close"),
             "pct_change": it.get("pct_change"),
             "amount": it.get("amount")}
            for it in items
        ],
        "_source": "tushare/us/quote/daily (近 5 日)",
    }


_FETCHER_MAP: dict[str, tuple[Any, str]] = {
    "quote":        (_fetch_quote,        "tushare/us/quote/daily"),
    "fundamentals": (_fetch_fundamentals, "tushare/us/fina/indicator"),
    "quote_5d":     (_fetch_quote_5d,     "tushare/us/quote/daily"),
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


@router.get("/us-stock-dossier")
async def us_stock_dossier(
    symbol: str = Query("", description="美股 ticker，如 AAPL / TSLA / NVDA"),
    preset: str = Query("basic", description=f"预设组合：{'/'.join(PRESETS.keys())}"),
    include: str = Query("", description="逗号分隔字段，覆盖 preset；合法值：" + "/".join(sorted(VALID_FIELDS))),
):
    """美股个股综述 — quote + fundamentals + 5 日。

    用法：
        GET /api/v1/composite/us-stock-dossier?symbol=AAPL
        GET /api/v1/composite/us-stock-dossier?symbol=tsla&preset=minimal
    """
    sym = symbol.strip().upper()
    if not sym:
        return JSONResponse(status_code=400, content={
            "error": "missing_symbol",
            "detail": "需提供 ?symbol=<TICKER>",
        })

    fields, err = _resolve_includes(preset, include)
    if err:
        return err

    plan = {
        f: (functools.partial(_FETCHER_MAP[f][0], sym), _FETCHER_MAP[f][1])
        for f in fields
    }
    results, meta = await gather_fields(plan)

    return enrich_subject(
        {
            "scope": "美股个股",
            "symbol": sym,
            "preset": preset if not include else "(include-override)",
            **results,
            "_meta": meta,
        },
        code=sym,
        symbol=sym,
        market="US",
    )
