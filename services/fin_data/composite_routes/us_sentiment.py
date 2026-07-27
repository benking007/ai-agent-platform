"""/api/v1/composite/us-sentiment — 美股情绪 + QDII 风险因子。

设计目标：弥补五因子情绪分析只看 A 股的盲区，为 QDII 持仓提供前置风险预警。

信号维度：
  1. US 指数动能：SPX + IXIC 近 5/20 日涨跌幅 + 趋势判断
  2. US 波动率：IXIC 5 日收益率标准差（替代 VIX）
  3. QDII 基金压力：024239.OF NAV vs IXIC 日涨跌幅 5 日相关 + 累积偏离
  4. 中美联动：SPX vs 上证 5/20 日涨跌幅相关
  5. 综合 US 情绪分（0-100）+ QDII 风险等级

告警阈值：
  - IXIC 5日波动 > 3% → 高波动（QDII 风险升）
  - QDII 基金 5 日相关 < 0.3 → 跟踪失效（基金偏离指数）
  - SPX 5 日跌幅 > 5% → 美股急跌

输入：?window=30（历史窗口天数）
输出：US 情绪分 + QDII 风险评估 + 中文解读
"""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query

from ._fetchers import fetch_json

router = APIRouter()

BJ_TZ = timezone(timedelta(hours=8))

# QDII 基金监控列表
QDII_FUNDS = [
    {"code": "024239.OF", "name": "华夏全球科技先锋", "benchmark": "IXIC"},
    {"code": "013309.OF", "name": "易方达恒生科技联接", "benchmark": "HSI"},
    {"code": "022184.OF", "name": "富国全球科技互联网", "benchmark": "IXIC"},
]

# 阈值
VOL_HIGH = 3.0        # IXIC 5 日波动 > 3% = 高波动
CORR_FAIL = 0.3       # 5 日相关 < 0.3 = 跟踪失效
DROP_ALERT = -5.0     # 5 日跌幅 < -5% = 急跌告警


def _today_str() -> str:
    return datetime.now(BJ_TZ).strftime("%Y%m%d")


def _back_str(days: int) -> str:
    return (datetime.now(BJ_TZ) - timedelta(days=days)).strftime("%Y%m%d")


def _pct_change_series(prices: list[float]) -> list[float]:
    if len(prices) < 2:
        return []
    return [
        (prices[i] - prices[i - 1]) / prices[i - 1]
        for i in range(1, len(prices))
        if prices[i - 1] != 0
    ]


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if not xs or not ys or len(xs) != len(ys) or len(xs) < 3:
        return None
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = (sum((x - mx) ** 2 for x in xs)) ** 0.5
    dy = (sum((y - my) ** 2 for y in ys)) ** 0.5
    if dx == 0 or dy == 0:
        return None
    return round(num / (dx * dy), 4)


async def _fetch_global_index(ts_code: str, start: str, end: str) -> list[dict]:
    """拉国际指数日线。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/index/quote/global",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": 100},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    items.sort(key=lambda x: x.get("trade_date", ""))
    return items


async def _fetch_fund_nav(ts_code: str, start: str, end: str) -> list[dict]:
    """拉基金净值（含日期）。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/fund/nav",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": 100},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    items.sort(key=lambda x: x.get("nav_date", ""))
    return items


@router.get("/us-sentiment")
async def us_sentiment(
    window: int = Query(30, ge=15, le=120, description="历史窗口天数"),
):
    """美股情绪 + QDII 风险因子（弥补五因子只看 A 股的盲区）。"""
    t0 = datetime.now(BJ_TZ)
    start = _back_str(window + 30)
    end = _today_str()

    # 并发拉 SPX / IXIC / DJI
    spx_items, ixic_items, dji_items = await asyncio.gather(
        _fetch_global_index("SPX", start, end),
        _fetch_global_index("IXIC", start, end),
        _fetch_global_index("DJI", start, end),
    )

    spx_close = [it["close"] for it in spx_items if it.get("close")]
    ixic_close = [it["close"] for it in ixic_items if it.get("close")]
    dji_close = [it["close"] for it in dji_items if it.get("close")]

    spx_pct = _pct_change_series(spx_close)
    ixic_pct = _pct_change_series(ixic_close)

    # ─── 1) US 指数动能 ─────────────────────────────────────────
    us_momentum: dict[str, Any] = {"available": False}
    if ixic_close and spx_close:
        spx_5d = (spx_close[-1] / spx_close[-6] - 1) * 100 if len(spx_close) >= 6 else None
        spx_20d = (spx_close[-1] / spx_close[-21] - 1) * 100 if len(spx_close) >= 21 else None
        ixic_5d = (ixic_close[-1] / ixic_close[-6] - 1) * 100 if len(ixic_close) >= 6 else None
        ixic_20d = (ixic_close[-1] / ixic_close[-21] - 1) * 100 if len(ixic_close) >= 21 else None

        # 趋势判断
        if ixic_5d is not None and ixic_20d is not None:
            if ixic_5d > 2 and ixic_20d > 5:
                trend = "STRONG_UP"
            elif ixic_5d > 0:
                trend = "UP"
            elif ixic_5d < -5:
                trend = "SHARP_DOWN"
            elif ixic_5d < 0:
                trend = "DOWN"
            else:
                trend = "FLAT"
        else:
            trend = "UNAVAILABLE"

        us_momentum = {
            "available": True,
            "spx_latest": round(spx_close[-1], 2),
            "ixic_latest": round(ixic_close[-1], 2),
            "dji_latest": round(dji_close[-1], 2) if dji_close else None,
            "spx_5d_pct": round(spx_5d, 2) if spx_5d is not None else None,
            "spx_20d_pct": round(spx_20d, 2) if spx_20d is not None else None,
            "ixic_5d_pct": round(ixic_5d, 2) if ixic_5d is not None else None,
            "ixic_20d_pct": round(ixic_20d, 2) if ixic_20d is not None else None,
            "trend": trend,
            "n_samples": len(ixic_close),
        }

    # ─── 2) US 波动率 ──────────────────────────────────────────
    us_vol: dict[str, Any] = {"available": False}
    if ixic_pct and len(ixic_pct) >= 5:
        recent5 = ixic_pct[-5:]
        avg = sum(recent5) / 5
        var = sum((r - avg) ** 2 for r in recent5) / 5
        vol5 = math.sqrt(var) * 100  # 百分比
        recent20 = ixic_pct[-20:] if len(ixic_pct) >= 20 else ixic_pct
        avg20 = sum(recent20) / len(recent20)
        var20 = sum((r - avg20) ** 2 for r in recent20) / len(recent20)
        vol20 = math.sqrt(var20) * 100

        vol_flag = "HIGH" if vol5 > VOL_HIGH else "NORMAL"
        us_vol = {
            "available": True,
            "ixic_vol_5d_pct": round(vol5, 2),
            "ixic_vol_20d_pct": round(vol20, 2),
            "flag": vol_flag,
            "note": (
                f"纳指 5 日波动 {vol5:.1f}%{'⚠️ 高波动' if vol_flag == 'HIGH' else ' 正常'}"
            ),
        }

    # ─── 3) QDII 基金压力 ─────────────────────────────────────
    qdii_blocks: list[dict] = []
    for fund in QDII_FUNDS:
        nav_items = await _fetch_fund_nav(fund["code"], start, end)
        nav_prices = [it["unit_nav"] for it in nav_items if it.get("unit_nav")]
        nav_dates = [it["nav_date"] for it in nav_items if it.get("unit_nav")]

        blk: dict[str, Any] = {
            "code": fund["code"],
            "name": fund["name"],
            "available": False,
        }

        if nav_prices and len(nav_prices) >= 6 and ixic_pct and len(ixic_pct) >= 6:
            nav_pct = _pct_change_series(nav_prices)
            # 对齐（取较短者）
            n = min(len(nav_pct), len(ixic_pct))
            corr5 = _pearson(nav_pct[-min(5, n):], ixic_pct[-min(5, n):]) if n >= 5 else None
            corr20 = _pearson(nav_pct[-min(20, n):], ixic_pct[-min(20, n):]) if n >= 20 else None

            # 累积偏离 = sum(基金日涨跌幅 - 指数日涨跌幅) * 100
            div = round(sum(
                nav_pct[-n:][i] - ixic_pct[-n:][i] for i in range(n)
            ) * 100, 2)

            track_flag = "OK"
            if corr5 is not None and corr5 < CORR_FAIL:
                track_flag = "FAIL"

            blk = {
                "code": fund["code"],
                "name": fund["name"],
                "available": True,
                "latest_nav": round(nav_prices[-1], 4) if nav_prices else None,
                "latest_nav_date": nav_dates[-1] if nav_dates else None,
                "corr_5d": corr5,
                "corr_20d": corr20,
                "cumulative_divergence_pct": div,
                "track_flag": track_flag,
                "note": (
                    f"{'🔴 跟踪失效' if track_flag == 'FAIL' else '✅ 跟踪正常'}"
                    f"（5日相关 {corr5}，累积偏离 {div:+.1f}%）"
                ),
            }

        qdii_blocks.append(blk)

    # ─── 4) 中美联动 ──────────────────────────────────────────
    cn_us_block: dict[str, Any] = {"available": False}
    try:
        d = await fetch_json(
            "/api/v1/tushare/index/quote/global",
            {"ts_code": "XIN9", "start_date": start, "end_date": end, "limit": 100},
        )
        xin9_items = (d or {}).get("items") or []
        xin9_close = [it["close"] for it in xin9_items if it.get("close")]
        xin9_pct = _pct_change_series(xin9_close)

        if spx_pct and xin9_pct and len(spx_pct) >= 10:
            n = min(len(spx_pct), len(xin9_pct))
            cn_corr5 = _pearson(spx_pct[-min(5, n):], xin9_pct[-min(5, n):]) if n >= 5 else None
            cn_corr20 = _pearson(spx_pct[-min(20, n):], xin9_pct[-min(20, n):]) if n >= 20 else None
            cn_us_block = {
                "available": True,
                "spx_vs_xin9_corr_5d": cn_corr5,
                "spx_vs_xin9_corr_20d": cn_corr20,
                "note": (
                    f"中美 5 日相关 {cn_corr5}："
                    f"{'高度联动' if (cn_corr5 or 0) > 0.7 else '偏独立' if (cn_corr5 or 0) < 0.3 else '弱联动'}"
                ),
            }
    except Exception:
        pass

    # ─── 5) 综合 US 情绪分 + 告警 ────────────────────────────
    score = 50.0
    if us_momentum.get("available"):
        ixic_5d = us_momentum.get("ixic_5d_pct") or 0
        score = min(100, max(0, 50 + ixic_5d * 6))  # -5% → 20, +5% → 80

    # 告警
    alerts: list[str] = []
    alert_level = "OK"

    if us_momentum.get("ixic_5d_pct") is not None and us_momentum["ixic_5d_pct"] < DROP_ALERT:
        alerts.append(f"🔴 纳指 5 日急跌 {us_momentum['ixic_5d_pct']:.1f}%，QDII 风险骤升")
        alert_level = "DANGER"
    if us_vol.get("flag") == "HIGH":
        alerts.append(f"🟡 纳指波动 {us_vol.get('ixic_vol_5d_pct', 0):.1f}% 偏高")
        if alert_level == "OK":
            alert_level = "WARN"
    for qb in qdii_blocks:
        if qb.get("track_flag") == "FAIL":
            alerts.append(f"🔴 {qb['name']}({qb['code']}) 跟踪失效：{qb.get('note', '')}")
            alert_level = "DANGER"

    if not alerts:
        alerts.append("✅ 美股情绪正常，QDII 基金跟踪良好")

    return {
        "scope": "美股情绪 + QDII 风险因子",
        "as_of": datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "window_days": window,
        "us_momentum": us_momentum,
        "us_volatility": us_vol,
        "us_sentiment_score": round(score, 1),
        "qdii_funds": qdii_blocks,
        "cn_us_linkage": cn_us_block,
        "alert": {
            "level": alert_level,
            "messages": alerts,
        },
        "thresholds": {
            "vol_high_pct": VOL_HIGH,
            "corr_fail": CORR_FAIL,
            "drop_alert_pct": DROP_ALERT,
        },
        "_hint": (
            "US 情绪分 0-100（50=中性，纳指 5 日涨跌驱动）；"
            "QDII 5 日相关 < 0.3 = 跟踪失效，基金与指数脱钩；"
            "纳指波动 > 3% = 高波动环境，QDII 风险放大。"
        ),
    }
