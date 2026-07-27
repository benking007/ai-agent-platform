# -*- coding: utf-8 -*-
"""
美股牛熊判定引擎。

基于 200 日均线 + 回撤阈值的三态分类：
  - BULL:  收盘价 > SMA200 且从52周滚动高点回撤 < 20%
  - BEAR:  收盘价 < SMA200 且从52周滚动高点回撤 > 20%
  - RANGE: 夹在中间——震荡调整。

输入：list[dict]，每条含 trade_date(str) + close(float)
输出：包含每日标签、周期分段、汇总统计的 dict。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

# 200 日均线默认窗口
_SMA_WINDOW = 200

# 滚动回撤窗口（52 周 ≈ 252 个交易日）
_ROLLING_WINDOW = 252

# 阈值
_BULL_DRAWDOWN_MAX = 0.20   # 回撤 < 20% → BULL
_BEAR_DRAWDOWN_MIN = 0.20   # 回撤 > 20% → BEAR


def _sma(values: list[float], window: int) -> list[float]:
    """简单移动平均。不足 window 的点返回 None。"""
    result: list[float | None] = []
    for i in range(len(values)):
        if i + 1 < window:
            result.append(None)
        else:
            result.append(sum(values[i - window + 1 : i + 1]) / window)
    return result


def classify_regime(
    daily_data: list[dict],
    sma_window: int = _SMA_WINDOW,
    bull_drawdown_max: float = _BULL_DRAWDOWN_MAX,
    bear_drawdown_min: float = _BEAR_DRAWDOWN_MIN,
) -> dict[str, Any]:
    """对日线数据逐日做牛熊判定。

    参数:
        daily_data: 按 trade_date 升序的日线 list[dict]（data_mirror 返回 desc，本函数自动 revers）。
                   每条必须含 trade_date(str) + close(float)。
        sma_window: 均线窗口，默认 200。
        bull_drawdown_max: BULL 最大回撤阈值，默认 0.20。
        bear_drawdown_min: BEAR 最小回撤阈值，默认 0.20。

    返回:
        {
            "regime_periods": [
                {"start": "20200102", "end": "20200315", "regime": "BULL", "days": 50},
                ...
            ],
            "summary": {
                "sma_window": 200,
                "bull_days": 800, "bear_days": 200, "range_days": 250,
                "bull_pct": 64.0, "bear_pct": 16.0, "range_pct": 20.0,
                "current_regime": "BULL",
                "data_start": "20180102", "data_end": "20251231",
                "total_trading_days": 1250
            },
            "daily": [  # 每日明细（可选，limit 场景截断）
                {"trade_date": "20200102", "close": 150.0, "sma200": 148.5, "regime": "BULL"},
                ...
            ]
        }
    """
    if not daily_data:
        return {"error": "empty_data", "regime_periods": [], "summary": {}, "daily": []}

    # 确保升序
    rows = list(daily_data)
    if rows and rows[0].get("trade_date", "") > rows[-1].get("trade_date", ""):
        rows.reverse()

    # 提取 close 序列
    closes = [float(r["close"]) for r in rows]
    dates = [r["trade_date"] for r in rows if "trade_date" in r]
    sma_vals = _sma(closes, sma_window)

    # ── 逐日判定 ──
    lookback = _ROLLING_WINDOW
    daily_labels = []

    for i, (d, c, sma_v) in enumerate(zip(dates, closes, sma_vals)):
        # 追踪滚动 252 日窗口内高点
        window_start = max(0, i - lookback + 1)
        peak = max(closes[window_start : i + 1])

        if peak <= 0:
            drawdown = 0.0
        else:
            drawdown = (peak - c) / peak

        if sma_v is None:
            regime = "UNKNOWN"
        elif c >= sma_v and drawdown < bull_drawdown_max:
            regime = "BULL"
        elif c < sma_v and drawdown > bear_drawdown_min:
            regime = "BEAR"
        else:
            regime = "RANGE"

        daily_labels.append({
            "trade_date": d,
            "close": round(c, 2) if isinstance(c, float) else c,
            "sma200": round(sma_v, 2) if sma_v is not None and isinstance(sma_v, float) else sma_v,
            "regime": regime,
        })

    # ── 合并连续同 regime → periods ──
    regime_periods: list[dict] = []
    if daily_labels:
        cur = {
            "start": daily_labels[0]["trade_date"],
            "end": daily_labels[0]["trade_date"],
            "regime": daily_labels[0]["regime"],
        }
        for entry in daily_labels[1:]:
            if entry["regime"] == cur["regime"]:
                cur["end"] = entry["trade_date"]
            else:
                cur["days"] = _count_trading_days(rows, cur["start"], cur["end"])
                regime_periods.append(cur)
                cur = {
                    "start": entry["trade_date"],
                    "end": entry["trade_date"],
                    "regime": entry["regime"],
                }
        cur["days"] = _count_trading_days(rows, cur["start"], cur["end"])
        regime_periods.append(cur)

    # ── 汇总统计 ──
    bull_days = sum(p["days"] for p in regime_periods if p["regime"] == "BULL")
    bear_days = sum(p["days"] for p in regime_periods if p["regime"] == "BEAR")
    range_days = sum(p["days"] for p in regime_periods if p["regime"] == "RANGE")
    total = bull_days + bear_days + range_days

    summary = {
        "sma_window": sma_window,
        "bull_days": bull_days,
        "bear_days": bear_days,
        "range_days": range_days,
        "bull_pct": round(bull_days / total * 100, 1) if total else 0,
        "bear_pct": round(bear_days / total * 100, 1) if total else 0,
        "range_pct": round(range_days / total * 100, 1) if total else 0,
        "current_regime": daily_labels[-1]["regime"] if daily_labels else "UNKNOWN",
        "data_start": dates[0] if dates else None,
        "data_end": dates[-1] if dates else None,
        "total_trading_days": total,
    }

    return {
        "regime_periods": regime_periods,
        "summary": summary,
        "daily": daily_labels,
    }


def _count_trading_days(rows: list[dict], start: str, end: str) -> int:
    """统计 rows 中 trade_date 在 [start, end] 的天数。"""
    return sum(1 for r in rows if start <= r.get("trade_date", "") <= end)
