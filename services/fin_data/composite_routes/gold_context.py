"""/api/v1/composite/gold-context — 黄金中长期分析论据聚合。

设计目标：为价值投资视角的黄金跟踪提供 5 层论据，避开日内技术指标。

层 1：跨市场比价（金银比）
  - 金银比 < 50 = 牛市顶峰预警；> 80 = 衰退预期 / 工业需求疲软
层 2：金价历史分位（3 年滚动 percentile）
层 3：实际利率（美 10Y TIPS，与金价负相关 0.7+）
层 4：持仓基金跟踪质量（001302 NAV vs hf_XAU 相关性）
层 5：CFTC COT 周报（COMEX 黄金非商业净多 + 周度变化 + 历史分位）
  - 数据源：CFTC publicreporting Socrata API（公开免 key，每周五更新）
  - 信号：净多极高位 = 多头拥挤；极低位 = 资金回避，反向值博率

输入：?window_years=3（历史窗口年数，默认 3）
输出：含 5 层论据 + 中文解读
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Query

from ._fetchers import fetch_json

router = APIRouter()

CFTC_API = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"

BJ_TZ = timezone(timedelta(hours=8))

# 解读阈值
GS_RATIO_LOW = 50       # 金银比 < 50 = 牛市顶
GS_RATIO_HIGH = 80      # 金银比 > 80 = 工业需求弱 / 衰退预期
PCT_HIGH = 80           # 分位 > 80 = 高位
PCT_LOW = 20            # 分位 < 20 = 低位


def _today_yyyymmdd() -> str:
    return datetime.now(BJ_TZ).strftime("%Y%m%d")


def _back_yyyymmdd(years: int = 3) -> str:
    return (datetime.now(BJ_TZ) - timedelta(days=365 * years)).strftime("%Y%m%d")


def _percentile_of(value: float, series: list[float]) -> float | None:
    """value 在 series 中的百分位（0-100，越大越靠上）。"""
    if not series or value is None:
        return None
    below = sum(1 for x in series if x <= value)
    return round(below / len(series) * 100, 1)


async def _fetch_spot_pair() -> tuple[float | None, float | None]:
    """取当前 hf_XAU 和 hf_XAG。"""
    try:
        d = await fetch_json(
            "/api/v1/realtime/precious-metals",
            {"products": "hf_XAU,hf_XAG"},
        )
    except Exception:
        return None, None
    xau = xag = None
    for it in (d or {}).get("items") or []:
        k = it.get("product_key")
        p = it.get("current_price")
        if not isinstance(p, (int, float)) or p <= 0:
            continue
        if k == "hf_XAU":
            xau = float(p)
        elif k == "hf_XAG":
            xag = float(p)
    return xau, xag


async def _fetch_fx_closes(ts_code: str, start: str, end: str, limit: int = 1000) -> list[float]:
    """拉 fx/daily bid_close 序列。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/fx/daily",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": limit},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    return [it["bid_close"] for it in items if it.get("bid_close")]


async def _fetch_tips_10y(start: str, end: str) -> list[tuple[str, float]]:
    """美 10Y TIPS 实际利率（含日期）。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/rate/us-trycr",
            {"start_date": start, "end_date": end, "limit": 1500},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    return [(it["date"], it["y10"]) for it in items if it.get("date") and it.get("y10") is not None]


async def _fetch_cftc_cot_gold(years: int = 3) -> list[dict[str, Any]]:
    """CFTC COMEX gold 周持仓数据，按 report_date 倒序。

    返回字段：report_date / noncomm_long / noncomm_short / noncomm_net / open_interest
    优先读 gold_pm_daily_snapshot 最新非空 cftc_gold_net；未命中才打 Socrata。
    """
    try:
        from core.gold_pm_db import get_latest_cftc

        cached = get_latest_cftc()
        if cached and cached.get("cftc_gold_net") is not None:
            return [{
                "report_date": (cached.get("cftc_as_of") or "")[:10],
                "noncomm_long": 0,
                "noncomm_short": 0,
                "noncomm_net": int(cached["cftc_gold_net"]),
                "open_interest": 0,
                "source": "db:gold_pm_daily_snapshot",
            }]
    except Exception:
        pass

    # cftc_contract_market_code='088691' = COMEX GOLD 主合约（与 MICRO GOLD '088695' 区分）
    params = {
        "$where": (
            f"cftc_contract_market_code='088691' "
            f"AND report_date_as_yyyy_mm_dd > '{(datetime.now() - timedelta(days=365*years)).strftime('%Y-%m-%d')}'"
        ),
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": 200,
    }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(CFTC_API, params=params)
            r.raise_for_status()
            data = r.json()
    except Exception:
        return []
    out = []
    for it in data:
        try:
            nl = int(it.get("noncomm_positions_long_all") or 0)
            ns = int(it.get("noncomm_positions_short_all") or 0)
            oi = int(it.get("open_interest_all") or 0)
            out.append({
                "report_date": it.get("report_date_as_yyyy_mm_dd", "")[:10],
                "noncomm_long": nl,
                "noncomm_short": ns,
                "noncomm_net": nl - ns,
                "open_interest": oi,
            })
        except (TypeError, ValueError):
            continue
    if out:
        try:
            from core.gold_pm_db import update_snapshot_cftc

            update_snapshot_cftc(out[0]["noncomm_net"], out[0]["report_date"])
        except Exception:
            pass
    return out


async def _fetch_fund_nav(ts_code: str, limit: int = 250) -> list[tuple[str, float]]:
    """基金净值（含日期）。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/fund/nav",
            {"ts_code": ts_code, "limit": limit},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    return [(it["nav_date"], it["unit_nav"]) for it in items if it.get("nav_date") and it.get("unit_nav") is not None]


def _correlation(xs: list[float], ys: list[float]) -> float | None:
    """简单 Pearson 相关。要求等长且 >= 2."""
    if not xs or len(xs) != len(ys) or len(xs) < 2:
        return None
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs) ** 0.5
    dy = sum((y - my) ** 2 for y in ys) ** 0.5
    if dx == 0 or dy == 0:
        return None
    return round(num / (dx * dy), 4)


def _align_pct_changes(
    a: list[tuple[str, float]],
    b: list[tuple[str, float]],
    window: int = 90,
) -> tuple[list[float], list[float]]:
    """按日期对齐两序列、取最近 window 天的日涨跌幅。"""
    if not a or not b:
        return [], []
    a_dict = dict(a)
    b_dict = dict(b)
    common = sorted(set(a_dict) & set(b_dict), reverse=True)[:window + 1]
    if len(common) < 3:
        return [], []
    common.sort()  # 升序方便算 pct
    a_vals = [a_dict[d] for d in common]
    b_vals = [b_dict[d] for d in common]
    a_pct: list[float] = []
    b_pct: list[float] = []
    for i in range(1, len(a_vals)):
        if a_vals[i - 1] == 0 or b_vals[i - 1] == 0:
            continue
        a_pct.append((a_vals[i] - a_vals[i - 1]) / a_vals[i - 1])
        b_pct.append((b_vals[i] - b_vals[i - 1]) / b_vals[i - 1])
    return a_pct, b_pct


@router.get("/gold-context")
async def gold_context(
    window_years: int = Query(3, ge=1, le=10, description="历史窗口（年）"),
    fund_code: str = Query("001302.OF", description="对标基金 ts_code（默认前海开源金银珠宝）"),
):
    """黄金中长期分析论据聚合：金银比 + 金价分位 + 实际利率 + 基金跟踪。"""
    start = _back_yyyymmdd(window_years)
    end = _today_yyyymmdd()

    (xau_rt, xag_rt), xau_hist, xag_hist, tips, fund_nav, cot = await asyncio.gather(
        _fetch_spot_pair(),
        _fetch_fx_closes("XAUUSD.FXCM", start, end),
        _fetch_fx_closes("XAGUSD.FXCM", start, end),
        _fetch_tips_10y(start, end),
        _fetch_fund_nav(fund_code, limit=250),
        _fetch_cftc_cot_gold(years=window_years),
    )

    # 层 1：金银比
    gs_block: dict[str, Any] = {"available": False}
    if xau_rt and xag_rt:
        ratio = round(xau_rt / xag_rt, 2)
        ratio_hist = []
        if xau_hist and xag_hist:
            n = min(len(xau_hist), len(xag_hist))
            ratio_hist = [
                xau_hist[i] / xag_hist[i]
                for i in range(n)
                if xag_hist[i] > 0
            ]
        flag = "NORMAL"
        note = "金银比在正常区间（50-80）"
        if ratio < GS_RATIO_LOW:
            flag, note = "BUBBLE_RISK", f"金银比 {ratio} < 50：白银相对超热，常见于牛市末段"
        elif ratio > GS_RATIO_HIGH:
            flag, note = "RECESSION_SIGNAL", f"金银比 {ratio} > 80：白银工业需求弱 / 经济衰退预期"
        gs_block = {
            "available": True,
            "current_ratio": ratio,
            "xau_usd": xau_rt,
            "xag_usd": xag_rt,
            "pct_in_window": _percentile_of(ratio, ratio_hist) if ratio_hist else None,
            "window_samples": len(ratio_hist),
            "flag": flag,
            "note": note,
        }

    # 层 2：金价历史分位
    price_block: dict[str, Any] = {"available": False}
    if xau_rt and xau_hist:
        pct = _percentile_of(xau_rt, xau_hist)
        price_flag = "MID"
        if pct is not None and pct >= PCT_HIGH:
            price_flag = "HIGH"
        elif pct is not None and pct <= PCT_LOW:
            price_flag = "LOW"
        price_block = {
            "available": True,
            "current_usd_per_oz": xau_rt,
            "window_years": window_years,
            "window_samples": len(xau_hist),
            "min": round(min(xau_hist), 2),
            "max": round(max(xau_hist), 2),
            "pct_in_window": pct,
            "flag": price_flag,
            "note": (
                f"价格 ${xau_rt:.0f} 处于 {window_years} 年窗口 {pct}% 分位"
                if pct is not None else "分位计算失败"
            ),
        }

    # 层 3：美 10Y TIPS 实际利率
    rate_block: dict[str, Any] = {"available": False}
    if tips:
        # tips sorted desc by date
        sorted_tips = sorted(tips, key=lambda x: x[0], reverse=True)
        latest_date, latest_y10 = sorted_tips[0]
        series = [v for _, v in tips]
        pct = _percentile_of(latest_y10, series)
        # 实际利率与金价负相关 → 利率高分位 = 金价压力大
        rate_flag = "MID"
        note = f"实际利率 {latest_y10}% 处于 {window_years} 年窗口 {pct}% 分位"
        if pct is not None:
            if pct >= PCT_HIGH:
                rate_flag, note = "BEARISH_FOR_GOLD", f"实际利率 {latest_y10}% 处高位（{pct}%）→ 金价中长期承压"
            elif pct <= PCT_LOW:
                rate_flag, note = "BULLISH_FOR_GOLD", f"实际利率 {latest_y10}% 处低位（{pct}%）→ 金价中长期受益"
        rate_block = {
            "available": True,
            "as_of": latest_date,
            "tips_10y_pct": latest_y10,
            "window_years": window_years,
            "window_samples": len(series),
            "pct_in_window": pct,
            "flag": rate_flag,
            "note": note,
        }

    # 层 4：001302 跟踪质量（NAV vs XAUUSD）
    corr_block: dict[str, Any] = {"available": False}
    if fund_nav and xau_hist:
        # 把 XAUUSD 转成 (date, close) 序列，date 是 trade_date YYYYMMDD
        try:
            d = await fetch_json(
                "/api/v1/tushare/fx/daily",
                {"ts_code": "XAUUSD.FXCM", "start_date": start, "end_date": end, "limit": 1000},
            )
            xau_pairs = [
                (it["trade_date"], it["bid_close"])
                for it in (d or {}).get("items") or []
                if it.get("trade_date") and it.get("bid_close")
            ]
        except Exception:
            xau_pairs = []

        if xau_pairs and fund_nav:
            a30, b30 = _align_pct_changes(fund_nav, xau_pairs, window=30)
            a90, b90 = _align_pct_changes(fund_nav, xau_pairs, window=90)
            c30 = _correlation(a30, b30)
            c90 = _correlation(a90, b90)
            note_lines = []
            if c90 is not None:
                if c90 >= 0.85:
                    track_flag = "TIGHT"
                    note_lines.append(f"90 日相关 {c90}：跟踪紧密，近似纯实物")
                elif c90 >= 0.6:
                    track_flag = "LOOSE"
                    note_lines.append(f"90 日相关 {c90}：跟踪较松，含黄金股暴露")
                else:
                    track_flag = "WEAK"
                    note_lines.append(f"90 日相关 {c90}：跟踪偏弱，主要由其他驱动")
            else:
                track_flag = "UNAVAILABLE"
                note_lines.append("相关计算失败")
            corr_block = {
                "available": True,
                "fund_code": fund_code,
                "corr_30d": c30,
                "corr_90d": c90,
                "n_30d": len(a30),
                "n_90d": len(a90),
                "flag": track_flag,
                "note": "；".join(note_lines),
            }

    # 层 5：CFTC COT COMEX 黄金非商业净多
    cot_block: dict[str, Any] = {"available": False}
    if cot and len(cot) >= 1:
        latest = cot[0]
        prev = cot[1] if len(cot) >= 2 else None
        net_series = [c["noncomm_net"] for c in cot]
        db_only = len(cot) == 1 and (latest.get("source") or "").startswith("db:")
        net_pct = None if db_only else _percentile_of(latest["noncomm_net"], net_series)
        net_chg = (latest["noncomm_net"] - prev["noncomm_net"]) if prev else None
        cot_flag = "MID"
        if net_pct is not None and net_pct >= PCT_HIGH:
            cot_flag = "CROWDED_LONG"
            cot_note = (
                f"COMEX 非商业净多 {latest['noncomm_net']:,} 张处高位（{net_pct}%）"
                f" → 多头拥挤，反向风险升"
            )
        elif net_pct is not None and net_pct <= PCT_LOW:
            cot_flag = "WASHED_OUT"
            cot_note = (
                f"COMEX 非商业净多 {latest['noncomm_net']:,} 张处低位（{net_pct}%）"
                f" → 资金回避，逆向值博"
            )
        elif net_chg is not None:
            cot_note = (
                f"COMEX 非商业净多 {latest['noncomm_net']:,} 张"
                f"（{net_pct}% 分位 / 周变 {net_chg:+,}）"
            )
        else:
            cot_note = f"COMEX 非商业净多 {latest['noncomm_net']:,} 张（快照）"
        cot_block = {
            "available": True,
            "as_of": latest["report_date"],
            "noncomm_long": latest["noncomm_long"],
            "noncomm_short": latest["noncomm_short"],
            "noncomm_net": latest["noncomm_net"],
            "open_interest": latest["open_interest"],
            "weekly_net_change": net_chg,
            "net_pct_in_window": net_pct,
            "window_samples": len(net_series),
            "flag": cot_flag,
            "note": cot_note,
        }

    # 综合 narrative
    bull_count = sum(
        1 for b, key in [(gs_block, "flag"), (rate_block, "flag"), (cot_block, "flag")]
        if b.get("available") and b.get(key) in ("BULLISH_FOR_GOLD", "RECESSION_SIGNAL", "WASHED_OUT")
    )
    bear_count = sum(
        1 for b, key in [(gs_block, "flag"), (rate_block, "flag"), (price_block, "flag"), (cot_block, "flag")]
        if b.get("available") and b.get(key) in ("BEARISH_FOR_GOLD", "BUBBLE_RISK", "HIGH", "CROWDED_LONG")
    )
    if bull_count > bear_count:
        macro = "MACRO_BULLISH"
    elif bear_count > bull_count:
        macro = "MACRO_CAUTIOUS"
    else:
        macro = "MACRO_NEUTRAL"

    interpretation = []
    for blk in (gs_block, price_block, rate_block, cot_block, corr_block):
        if blk.get("available") and blk.get("note"):
            interpretation.append(blk["note"])

    return {
        "scope": "黄金中长期分析论据：金银比 + 金价分位 + 实际利率 + 基金跟踪",
        "window_years": window_years,
        "as_of": end,
        "gold_silver_ratio": gs_block,
        "price_percentile": price_block,
        "real_rate_tips_10y": rate_block,
        "cftc_cot_gold": cot_block,
        "fund_tracking": corr_block,
        "summary": {
            "macro_flag": macro,
            "bull_count": bull_count,
            "bear_count": bear_count,
        },
        "interpretation": interpretation,
        "_hint": (
            "中长期价值投资视角：金银比 50-80 正常 / 价格分位 > 80 高位需谨慎 / "
            "TIPS 10Y 越低越利多金价 / 基金 90d 相关 ≥ 0.85 = 跟踪紧密"
        ),
    }
