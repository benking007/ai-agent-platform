"""/api/v1/composite/gold-spread — 沪金 AU 主力 vs COMEX GC 跨市场价差 + 持仓 OI Δ。

设计灵感：参考 aihangzhou56/gold-market-mcp-analysis-application 项目对沪金 / COMEX 双市场监控，
但走本地 fin-data 数据栈（免 Alpha Vantage、免 yfinance 限频）。

价差信号（"沪金溢价"）：
  等效美元金价 = AU 主力 close (¥/g) × 31.1035 / 汇率
  汇率腿：腾讯 whUSDCNY 实时优先，日频 USDCNH.FXCM 作 fallback
  spread_usd   = au_in_usd_per_oz - gc_usd_per_oz
  - > +10 USD/oz：国内需求强劲（实物买盘 / 央行 / 进口配额紧）—— 通常利多金价
  - < -5 USD/oz：套利窗口或国内疲软
  - 正常区间约 ±3 美元

持仓 OI Δ 信号：
  fut_holding 按 broker top20，汇总 long_hld / short_hld / long_chg / short_chg
  - long_chg > 0 且 short_chg < 0 → 多头加仓 + 空头减仓 = 强看涨共识
  - long_chg > 0 且 short_chg > 0 → 分歧加大（双增）
  - net_long / net_short 比例 > 1.5 → 多头优势

输入：?trade_date=YYYYMMDD（默认最近交易日；周末 / 假日往前推）
输出：
  - au_mainland   AU 主力合约日线 + OI
  - gc_intl       纽约金（hf_GC 实时；fallback Tushare /fut/）
  - usdcnh        离岸人民币汇率
  - spread        等效美元 + 美元价差 + 百分比
  - oi_summary    多空持仓 top20 汇总 + 信号
  - flags         spread_flag / oi_flag
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ._fetchers import fetch_json

router = APIRouter()

BJ_TZ = timezone(timedelta(hours=8))
TROY_OZ_PER_G = 31.1034768

PREMIUM_HIGH = 10.0
DISCOUNT_LOW = -5.0
OI_BULLISH_RATIO = 1.5
REALTIME_LEG_TIMEOUT = 3.0
_DATE_RE = re.compile(r"^\d{8}$")


def _today_yyyymmdd() -> str:
    return datetime.now(BJ_TZ).strftime("%Y%m%d")


def _back_days_yyyymmdd(yyyymmdd: str, days: int) -> str:
    d = datetime.strptime(yyyymmdd, "%Y%m%d")
    return (d - timedelta(days=days)).strftime("%Y%m%d")


async def _fetch_au_main_mapping() -> str | None:
    """AU 主力合约（如 AU2608.SHF）。"""
    try:
        d = await fetch_json("/api/v1/tushare/fut/mapping", {"ts_code": "AU.SHF", "limit": 1})
    except Exception:
        return None
    items = (d or {}).get("items") or []
    return items[0].get("mapping_ts_code") if items else None


async def _fetch_au_daily(au_ts: str, trade_date: str | None) -> dict[str, Any] | None:
    """AU 主力日线。先按 trade_date 拉，未命中往前回退 7 天。"""
    if trade_date:
        try:
            d = await fetch_json(
                "/api/v1/tushare/fut/daily",
                {"ts_code": au_ts, "trade_date": trade_date, "limit": 1},
            )
            items = (d or {}).get("items") or []
            if items:
                return items[0]
        except Exception:
            pass
    end = trade_date or _today_yyyymmdd()
    start = _back_days_yyyymmdd(end, 14)
    try:
        d = await fetch_json(
            "/api/v1/tushare/fut/daily",
            {"ts_code": au_ts, "start_date": start, "end_date": end, "limit": 5},
        )
    except Exception:
        return None
    items = (d or {}).get("items") or []
    return items[0] if items else None


async def _fetch_usdcny_live() -> dict[str, Any] | None:
    """腾讯 whUSDCNY 实时汇率；失败返回 None，由日频 USDCNH 兜底。"""
    try:
        d = await fetch_json("/api/v1/realtime/quotes", {"symbols": "whUSDCNY"})
    except Exception:
        return None
    items = (d or {}).get("items") or []
    it = None
    if isinstance(items, dict):
        it = items.get("whUSDCNY")
    elif isinstance(items, list):
        for cand in items:
            if isinstance(cand, dict) and str(cand.get("symbol") or "") == "whUSDCNY":
                it = cand
                break
        if it is None and items and isinstance(items[0], dict):
            it = items[0]
    if not isinstance(it, dict):
        return None
    try:
        last = float(it.get("last") or it.get("price") or 0)
    except (TypeError, ValueError):
        return None
    if last <= 0:
        return None
    chg = it.get("change_percent") or it.get("change_pct")
    try:
        change_pct = float(chg) if chg is not None else None
    except (TypeError, ValueError):
        change_pct = None
    return {
        "available": True,
        "rate": last,
        "change_pct": change_pct,
        "source": "tencent:whUSDCNY",
        "time": it.get("time") or "",
    }


def _fx_rate(live: dict[str, Any] | None, daily: dict[str, Any] | None) -> tuple[float | None, str]:
    if live and live.get("rate"):
        return float(live["rate"]), "tencent:whUSDCNY"
    if daily:
        bid = daily.get("bid_close") or daily.get("ask_close") or daily.get("close")
        try:
            n = float(bid) if bid is not None else 0.0
        except (TypeError, ValueError):
            n = 0.0
        if n > 0:
            return n, "tushare:USDCNH"
    return None, ""


async def _fetch_usdcnh(trade_date: str | None) -> dict[str, Any] | None:
    end = trade_date or _today_yyyymmdd()
    start = _back_days_yyyymmdd(end, 14)
    try:
        d = await fetch_json(
            "/api/v1/tushare/fx/daily",
            {"ts_code": "USDCNH.FXCM", "start_date": start, "end_date": end, "limit": 5},
        )
    except Exception:
        return None
    items = (d or {}).get("items") or []
    return items[0] if items else None


async def _fetch_realtime_price(api_path: str, key: str, key_field: str = "product_key") -> float | None:
    """从 /api/v1/realtime/* 抓一个产品的 current_price。"""
    try:
        d = await asyncio.wait_for(
            fetch_json(api_path, {"products": key}),
            timeout=REALTIME_LEG_TIMEOUT,
        )
    except Exception:
        return None
    for it in (d or {}).get("items") or []:
        if it.get(key_field) == key:
            p = it.get("current_price")
            if isinstance(p, (int, float)) and p > 0:
                return float(p)
    return None


async def _fetch_xau_usd() -> float | None:
    """伦敦金 hf_XAU spot USD/oz。"""
    return await _fetch_realtime_price("/api/v1/realtime/precious-metals", "hf_XAU")


async def _fetch_au9999() -> float | None:
    """上金所 Au99.99 spot ¥/g（盘中走 EM push2）。"""
    return await _fetch_realtime_price("/api/v1/realtime/sge", "AU9999", key_field="product_key")


async def _fetch_gc_realtime() -> float | None:
    """纽约金 hf_GC（COMEX 期货）USD/oz，作为辅助参考。"""
    return await _fetch_realtime_price("/api/v1/realtime/precious-metals", "hf_GC")


async def _fetch_holding_top20(trade_date: str | None) -> list[dict[str, Any]]:
    """AU 持仓排名（top20 broker），按 trade_date；未命中向前回退 7 天。"""
    end = trade_date or _today_yyyymmdd()
    start = _back_days_yyyymmdd(end, 14)
    try:
        d = await fetch_json(
            "/api/v1/tushare/fut/holding",
            {"symbol": "AU", "start_date": start, "end_date": end, "limit": 200},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    if not items:
        return []
    items.sort(key=lambda x: x.get("trade_date") or "", reverse=True)
    latest_date = items[0].get("trade_date")
    return [it for it in items if it.get("trade_date") == latest_date]


def _summarize_holdings(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """从 broker 明细汇总：净多 / 净多变化 / 信号。"""
    if not rows:
        return {"available": False}
    trade_date = rows[0].get("trade_date")
    long_hld = sum((r.get("long_hld") or 0) for r in rows)
    short_hld = sum((r.get("short_hld") or 0) for r in rows)
    long_chg = sum((r.get("long_chg") or 0) for r in rows)
    short_chg = sum((r.get("short_chg") or 0) for r in rows)
    net_long = long_hld - short_hld
    net_long_chg = long_chg - short_chg
    ratio = round(long_hld / short_hld, 3) if short_hld else None

    flag = "NEUTRAL"
    note = "无明显信号"
    if long_chg > 0 and short_chg < 0:
        flag, note = "BULLISH", "多头加仓 + 空头减仓 → 强看涨共识"
    elif long_chg < 0 and short_chg > 0:
        flag, note = "BEARISH", "多头减仓 + 空头加仓 → 强看跌共识"
    elif long_chg > 0 and short_chg > 0:
        flag, note = "DIVERGENT", "多空双增 → 分歧加大、波动率上行"
    elif long_chg < 0 and short_chg < 0:
        flag, note = "DELEVERAGING", "多空双减 → 持仓出清"
    elif ratio and ratio >= OI_BULLISH_RATIO:
        flag, note = "BULLISH_BIAS", f"多头持仓显著 (比率 {ratio})"

    top3_long = sorted(rows, key=lambda r: -(r.get("long_hld") or 0))[:3]
    top3_short = sorted(rows, key=lambda r: -(r.get("short_hld") or 0))[:3]
    return {
        "available": True,
        "trade_date": trade_date,
        "broker_count": len(rows),
        "long_hld": long_hld,
        "short_hld": short_hld,
        "net_long": net_long,
        "long_chg": long_chg,
        "short_chg": short_chg,
        "net_long_chg": net_long_chg,
        "long_short_ratio": ratio,
        "flag": flag,
        "note": note,
        "top3_long": [
            {"broker": r.get("broker"), "long_hld": r.get("long_hld"), "long_chg": r.get("long_chg")}
            for r in top3_long
        ],
        "top3_short": [
            {"broker": r.get("broker"), "short_hld": r.get("short_hld"), "short_chg": r.get("short_chg")}
            for r in top3_short
        ],
    }


def _spread_flag(spread_usd: float) -> str:
    if spread_usd >= PREMIUM_HIGH:
        return "HIGH_PREMIUM"
    if spread_usd <= DISCOUNT_LOW:
        return "DISCOUNT"
    return "NORMAL"


@router.get("/gold-spread")
async def gold_spread(
    trade_date: str | None = Query(
        None,
        description="交易日 YYYYMMDD；默认最近交易日（周末/假日自动回退）",
    ),
):
    """沪金 AU 主力 vs COMEX GC 跨市场价差 + 持仓 OI Δ 综述。"""
    if trade_date and not _DATE_RE.fullmatch(trade_date):
        return JSONResponse(status_code=400, content={
            "error": "bad_trade_date",
            "detail": "trade_date 必须是 YYYYMMDD",
        })
    au_main = await _fetch_au_main_mapping()
    if not au_main:
        return {
            "scope": "沪金 AU vs COMEX GC 跨市场",
            "error": "no_au_mapping",
            "detail": "无法解析 AU 主力合约",
        }

    au_daily, fx_live, fx_daily, gc_rt, xau_rt, au9999_rt, holdings = await asyncio.gather(
        _fetch_au_daily(au_main, trade_date),
        _fetch_usdcny_live(),
        _fetch_usdcnh(trade_date),
        _fetch_gc_realtime(),
        _fetch_xau_usd(),
        _fetch_au9999(),
        _fetch_holding_top20(trade_date),
    )
    fx_rate, fx_src = _fx_rate(fx_live, fx_daily)

    # 主信号：Au99.99 现货 vs hf_XAU 伦敦金 spot（真"沪金溢价"，无 contango）
    spread_block: dict[str, Any] = {
        "available": False,
        "degraded": True,
        "reason": "missing_spot_leg",
        "missing_legs": [
            name
            for name, value in (
                ("AU9999", au9999_rt),
                ("hf_XAU", xau_rt),
                ("USDCNY", fx_rate),
            )
            if not value
        ],
        "basis": "AU9999 SGE spot vs hf_XAU spot",
    }
    if au9999_rt and xau_rt and fx_rate:
        au_spot_in_usd_per_oz = round(au9999_rt * TROY_OZ_PER_G / fx_rate, 2)
        spread_usd = round(au_spot_in_usd_per_oz - xau_rt, 2)
        spread_pct = round(spread_usd / xau_rt * 100, 3)
        spread_block = {
            "available": True,
            "degraded": False,
            "basis": "Au99.99 spot ¥/g vs hf_XAU spot USD/oz (real premium, no contango)",
            "au9999_cny_per_g": au9999_rt,
            "usdcnh": fx_rate,
            "fx_rate": fx_rate,
            "fx_source": fx_src,
            "au_equiv_usd_per_oz": au_spot_in_usd_per_oz,
            "xau_usd_per_oz": xau_rt,
            "spread_usd_per_oz": spread_usd,
            "spread_pct": spread_pct,
            "flag": _spread_flag(spread_usd),
            "thresholds": {
                "high_premium": PREMIUM_HIGH,
                "discount_low": DISCOUNT_LOW,
            },
        }

    # 辅助：AU 主力期货 vs GC（含 contango，仅作参考）
    fut_spread_block: dict[str, Any] = {"available": False}
    if au_daily and fx_rate and gc_rt:
        au_close = au_daily.get("close")
        if au_close:
            au_fut_in_usd = round(au_close * TROY_OZ_PER_G / fx_rate, 2)
            fut_spread = round(au_fut_in_usd - gc_rt, 2)
            fut_spread_block = {
                "available": True,
                "basis": f"AU 主力 {au_main} 期货收盘 vs GC 现价（含远期 contango，仅作参考）",
                "au_close_cny_per_g": au_close,
                "au_fut_equiv_usd_per_oz": au_fut_in_usd,
                "gc_usd_per_oz": gc_rt,
                "fut_spread_usd_per_oz": fut_spread,
                "fx_source": fx_src,
            }

    oi_summary = _summarize_holdings(holdings)

    interpretation_lines: list[str] = []
    if spread_block.get("available"):
        f = spread_block["flag"]
        s = spread_block["spread_usd_per_oz"]
        interpretation_lines.append(
            {"HIGH_PREMIUM": f"沪金溢价 +{s} USD/oz → 国内需求强劲（实物 / 央行 / 进口配额紧）",
             "DISCOUNT":    f"沪金折价 {s} USD/oz → 国内疲软或套利窗口开启",
             "NORMAL":      f"沪金价差 {s:+} USD/oz → 在正常区间"}[f]
        )
    if oi_summary.get("available"):
        interpretation_lines.append(
            f"AU 主力持仓：{oi_summary['note']}"
            f"（净多 {oi_summary['net_long']:+,} / 周度净变化 {oi_summary['net_long_chg']:+,}）"
        )

    return {
        "scope": "沪金 vs 伦敦金 跨市场价差 + AU 持仓 OI Δ",
        "as_of": datetime.now(BJ_TZ).isoformat(),
        "au_main_ts": au_main,
        "au_mainland_fut": au_daily or {"available": False, "_note": "未取到 AU 日线"},
        "au9999_spot_cny_per_g": au9999_rt,
        "xau_spot_usd_per_oz": xau_rt,
        "gc_fut_usd_per_oz": gc_rt,
        "usdcny": fx_live or {"available": False, "_note": "whUSDCNY 未取到"},
        "usdcnh": fx_daily or {"available": False, "_note": "未取到 USDCNH"},
        "fx_source": fx_src or "unavailable",
        "spread": spread_block,
        "fut_spread_ref": fut_spread_block,
        "oi_summary": oi_summary,
        "interpretation": interpretation_lines,
        "summary": {
            "spread_flag": spread_block.get("flag", "UNAVAILABLE"),
            "oi_flag": oi_summary.get("flag", "UNAVAILABLE"),
        },
        "_hint": (
            "主信号 spread: Au99.99 现货 vs hf_XAU 现货（无 contango）。"
            "> +10 USD/oz = 高溢价（国内需求强 / 看涨）；< -5 USD/oz = 折价（套利窗口）。"
            "OI 信号：fut_holding 在 SHFE 黄金上只有期货公司 / 非期货公司两类聚合，"
            "DELEVERAGING 多空双减反映 oi_chg < 0，本质是持仓出清。"
        ),
    }
