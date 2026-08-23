"""/api/v1/composite/hk-stock-dossier — 港股个股综述。

Subject 输入：
  ?code=00700           5 位（不足左补 0）
  ?code=700             也接受短写
  ?ts_code=00700.HK     完整代码

字段：
  quote          实时（quote/daily 最新一行 + pre_close 算 pct）
  fundamentals   财务指标最新一期（roe/eps/营收同比/净利同比/毛利率）
  quote_5d       近 5 个交易日
  ggt            是否在最近南向 ggt/top10 上
"""

from __future__ import annotations

import functools
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ._fetchers import fetch_json, gather_fields

router = APIRouter()

VALID_FIELDS = {"quote", "fundamentals", "quote_5d", "ggt"}
PRESETS = {
    "basic": sorted(VALID_FIELDS),
    "minimal": ["quote", "fundamentals"],
}


def _hk_ts_code(raw: str) -> str:
    raw = (raw or "").strip().upper()
    if not raw:
        return ""
    if "." in raw:
        return raw
    # 港股 5 位前补 0
    return f"{raw.zfill(5)}.HK"


def _days_ago(n: int) -> str:
    return (datetime.now() - timedelta(days=n)).strftime("%Y-%m-%d")


def _fmt_ms_utc8(v: Any) -> str | None:
    """毫秒时间戳 → YYYY-MM-DD（东八区）。"""
    try:
        if v is None:
            return None
        return (datetime.fromtimestamp(int(v) / 1000) + timedelta(hours=8)).strftime("%Y-%m-%d")
    except (TypeError, OSError, ValueError, OverflowError):
        return str(v)


async def _fetch_quote_tencent_fallback(ts_code: str) -> dict[str, Any] | None:
    """从腾讯 qt.gtimg.cn 拿港股盘中实时（fallback 用）。

    ts_code 格式 XXXXX.HK -> 腾讯 symbol hkXXXXX。
    """
    code5 = ts_code.split(".", 1)[0].zfill(5)
    sym = f"hk{code5}"
    data = await fetch_json("/api/v1/realtime/quotes", {"symbols": sym})
    items = (data or {}).get("items") or []
    if not items:
        return None
    it = items[0]
    return {
        "ts_code": ts_code,
        "close": it.get("last"),
        "open": it.get("open"),
        "high": it.get("high"),
        "low": it.get("low"),
        "pre_close": it.get("prev_close"),
        "change": it.get("change"),
        "pct_change": it.get("change_percent"),
        "vol": it.get("volume"),
        "amount": None,
        "name": it.get("name"),
        "_currency": "HKD",
        "_source": "tencent qt.gtimg.cn (fallback)",
        "_timestamp": it.get("time"),
    }


async def _fetch_quote(ts_code: str) -> dict[str, Any]:
    """走 hk/quote/realtime 接口（独立限频通道，避免与 quote_5d 撞 1 次/分钟 hk_daily 限频）。

    Tushare 503 时自动 fallback 到腾讯 qt.gtimg.cn 实时接口（稳定可用）。
    pct_change 接口未返回，本地用 (close - pre_close) / pre_close 算。
    """
    try:
        data = await fetch_json("/api/v1/tushare/hk/quote/realtime",
                                {"ts_code": ts_code})
    except Exception:
        data = None
    items = (data or {}).get("items") or []
    if not items:
        # Tushare 失败 → 尝试腾讯 fallback
        try:
            tc = await _fetch_quote_tencent_fallback(ts_code)
            if tc:
                return tc
        except Exception:
            pass
        return {"error": "no_quote", "ts_code": ts_code,
                "_source": "tushare/hk/quote/realtime + tencent fallback both failed"}
    it = items[0]
    pre = it.get("pre_close") or 0
    cl = it.get("close") or 0
    pct = round((cl - pre) / pre * 100, 2) if pre else None
    change = round(cl - pre, 2) if pre else None
    return {
        "ts_code": it.get("ts_code"),
        "close": cl,
        "open": it.get("open"),
        "high": it.get("high"),
        "low": it.get("low"),
        "pre_close": pre,
        "change": change,
        "pct_change": pct,
        "vol": it.get("vol"),
        "amount": it.get("amount"),
        "_currency": "HKD",
        "_source": "tushare/hk/quote/realtime",
    }


async def _fetch_fundamentals_web_fallback(ts_code: str) -> dict[str, Any] | None:
    """从 yfinance 拿基本面 + 分析师共识（fallback 给 Tushare 缺口补）。"""
    try:
        # 港股传 ts_code 给 /api/v1/web/quote，市场默认 auto（5 位数字→HK）
        sym = ts_code.split(".", 1)[0]  # 1357.HK -> 1357
        data = await fetch_json("/api/v1/web/quote", {"symbol": sym, "market": "HK"})
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get("success"):
        return None
    return {
        "name": data.get("longname"),
        "_source": "yfinance (web fallback)",
        "_currency": data.get("currency"),
        "trailing_pe": data.get("trailing_pe"),
        "forward_pe": data.get("forward_pe"),
        "trailing_eps": data.get("trailing_eps"),
        "eps_forward": data.get("eps_forward"),
        "target_mean": data.get("target_mean"),
        "target_low": data.get("target_low"),
        "target_high": data.get("target_high"),
        "n_analysts": data.get("n_analysts"),
        "recommendation": data.get("recommendation"),
        "week52_high": data.get("week52_high"),
        "week52_low": data.get("week52_low"),
        "dividend_yield": data.get("dividend_yield"),
        "beta": data.get("beta"),
        "market_cap": data.get("market_cap"),
        "_cached": data.get("_cached"),
        "_stale": data.get("_stale"),
    }


async def _fetch_fundamentals(ts_code: str) -> dict[str, Any]:
    """fina/indicator 最新一期。Tushare 空/限频时 fallback 到 yfinance。"""
    try:
        data = await fetch_json("/api/v1/tushare/hk/fina/indicator",
                                {"ts_code": ts_code, "limit": 1})
    except Exception:
        data = None
    items = (data or {}).get("items") or []
    if items:
        it = items[0]
        out = {
            "name": it.get("name"),
            "end_date": it.get("end_date"),
            "report_type": it.get("report_type"),
            "operate_income": it.get("operate_income"),
            "operate_income_yoy": it.get("operate_income_yoy"),
            "holder_profit": it.get("holder_profit"),
            "holder_profit_yoy": it.get("holder_profit_yoy"),
            "gross_profit_ratio": it.get("gross_profit_ratio"),
            "basic_eps": it.get("basic_eps"),
            "diluted_eps": it.get("diluted_eps"),
            "eps_ttm": it.get("eps_ttm"),
            "bps": it.get("bps"),
            "per_oi": it.get("per_oi"),
            "per_netcash_operate": it.get("per_netcash_operate"),
            "_source": "tushare/hk/fina/indicator",
        }
        # 补充：Tushare 字段全为 None 时也走 fallback（有 row 但内容空）
        if any(out.get(k) is not None for k in ["operate_income", "holder_profit", "eps_ttm", "basic_eps"]):
            return out

    # Fallback to yfinance
    yf_data = await _fetch_fundamentals_web_fallback(ts_code)
    if yf_data:
        return yf_data
    return {"error": "no_fundamentals", "ts_code": ts_code,
            "_source": "tushare/hk/fina/indicator + yfinance fallback both empty"}


async def _fetch_quote_5d(ts_code: str) -> dict[str, Any]:
    """近 5 个交易日日线。Tushare 优先，XTick 兜底（hk_daily 1 次/分钟限频时）。"""
    data = await fetch_json("/api/v1/tushare/hk/quote/daily",
                            {"ts_code": ts_code, "limit": 5})
    items = (data or {}).get("items") or []
    if items:
        return {
            "ts_code": ts_code,
            "count": len(items),
            "items": [
                {"trade_date": it.get("trade_date"),
                 "close": it.get("close"),
                 "pct_change": it.get("pct_chg"),
                 "amount": it.get("amount")}
                for it in items
            ],
            "_source": "tushare/hk/quote/daily (近 5 日)",
        }
    # XTick 兜底：kline-market type=3（港股），近 5 天
    code5 = ts_code.split(".")[0]
    try:
        xdata = await fetch_json("/api/v1/xtick/kline-market", {
            "symbol": code5, "period": "1d", "fq": 1,
            "start_date": _days_ago(10), "end_date": _days_ago(0),
        })
        xitems = (xdata or {}).get("rows") or []
        if xitems:
            return {
                "ts_code": ts_code,
                "count": len(xitems),
                "items": [
                    {"trade_date": _fmt_ms_utc8(it.get("time")),
                     "close": it.get("close"),
                     "pct_change": None,
                     "amount": it.get("amount")}
                    for it in xitems[-5:]
                ],
                "_source": "xtick/kline-market (兜底)",
                "_note": "Tushare hk_daily 限频降级，XTick 补齐",
            }
    except Exception:  # noqa: BLE001
        pass
    return {"error": "no_data", "ts_code": ts_code,
            "_source": "tushare/hk/quote/daily; xtick/kline-market"}


async def _latest_trade_date_yyyymmdd() -> str:
    d = datetime.now()
    for _ in range(7):
        if d.weekday() < 5:
            return d.strftime("%Y%m%d")
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


async def _fetch_ggt(ts_code: str) -> dict[str, Any]:
    """是否在最近交易日的南向 ggt/top10 上榜（聚合沪深两个市场）。"""
    trade_date = await _latest_trade_date_yyyymmdd()
    data = await fetch_json("/api/v1/tushare/hk/ggt/top10",
                            {"trade_date": trade_date})
    items = (data or {}).get("items") or []
    if not items:
        # 回退一天
        d = datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        trade_date = d.strftime("%Y%m%d")
        data = await fetch_json("/api/v1/tushare/hk/ggt/top10",
                                {"trade_date": trade_date})
        items = (data or {}).get("items") or []
    hits = [it for it in items if it.get("ts_code") == ts_code]
    if not hits:
        return {"on_top10": False, "trade_date": trade_date,
                "_source": "tushare/hk/ggt/top10",
                "_note": f"{ts_code} 不在 {trade_date} 南向 top10"}
    sh_net = sum((it.get("sh_net_amount") or 0) for it in hits)
    sz_net = sum((it.get("sz_net_amount") or 0) for it in hits)
    return {
        "on_top10": True,
        "trade_date": trade_date,
        "ts_code": ts_code,
        "name": hits[0].get("name"),
        "rank_sh": next((it.get("rank") for it in hits if it.get("market_type") == 2), None),
        "rank_sz": next((it.get("rank") for it in hits if it.get("market_type") == 4), None),
        "sh_net_amount": sh_net,
        "sz_net_amount": sz_net,
        "total_net_amount": sh_net + sz_net,
        "_source": "tushare/hk/ggt/top10",
        "_unit": "港币",
    }


_FETCHER_MAP: dict[str, tuple[Any, str]] = {
    "quote":        (_fetch_quote,        "tushare/hk/quote/daily"),
    "fundamentals": (_fetch_fundamentals, "tushare/hk/fina/indicator"),
    "quote_5d":     (_fetch_quote_5d,     "tushare/hk/quote/daily"),
    "ggt":          (_fetch_ggt,          "tushare/hk/ggt/top10"),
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


@router.get("/hk-stock-dossier")
async def hk_stock_dossier(
    code: str = Query("", description="港股代码（5 位，不足补 0）；与 ts_code 二选一"),
    ts_code: str = Query("", description="完整代码（如 00700.HK）"),
    preset: str = Query("basic", description=f"预设组合：{'/'.join(PRESETS.keys())}"),
    include: str = Query("", description="逗号分隔字段，覆盖 preset；合法值：" + "/".join(sorted(VALID_FIELDS))),
):
    """港股个股综述 — quote + fundamentals + 5 日 + 南向 ggt。

    用法：
        GET /api/v1/composite/hk-stock-dossier?code=00700
        GET /api/v1/composite/hk-stock-dossier?ts_code=00700.HK
        GET /api/v1/composite/hk-stock-dossier?code=00700&preset=minimal
    """
    ts = ts_code.strip().upper() if ts_code else _hk_ts_code(code)
    if not ts:
        return JSONResponse(status_code=400, content={
            "error": "missing_subject",
            "detail": "需提供 ?code=<5位> 或 ?ts_code=<完整代码>",
        })

    fields, err = _resolve_includes(preset, include)
    if err:
        return err

    plan = {
        f: (functools.partial(_FETCHER_MAP[f][0], ts), _FETCHER_MAP[f][1])
        for f in fields
    }
    results, meta = await gather_fields(plan)

    return {
        "scope": "港股个股",
        "ts_code": ts,
        "preset": preset if not include else "(include-override)",
        **results,
        "_meta": meta,
    }
