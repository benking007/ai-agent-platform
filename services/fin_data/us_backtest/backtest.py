# -*- coding: utf-8 -*-
"""
美股牛熊策略回测引擎。

基于 classify_regime() 的每日标签，动态调整持仓权重：
  - BULL  → 满仓（bull_weight，默认 1.0）
  - BEAR  → 轻仓（bear_weight，默认 0.3）
  - RANGE → 半仓（range_weight，默认 0.6）

始终与 buy-and-hold 基准对比，计算总收益、年化、最大回撤、夏普比率。
"""

from __future__ import annotations

import math
from typing import Any


def run_backtest(
    daily_data: list[dict],
    regimes: list[dict],
    initial_capital: float = 100000.0,
    bull_weight: float = 1.0,
    bear_weight: float = 0.3,
    range_weight: float = 0.6,
    rf_annual: float = 0.03,
) -> dict[str, Any]:
    """基于牛熊标签的仓位管理回测。

    参数:
        daily_data: 按 trade_date 升序的日线 list[dict]，必须含 close(float)。
        regimes: classify_regime() 返回的 daily 数组（含 regime 字段）。
                与 daily_data 按 trade_date 对齐。
        initial_capital: 初始资金，默认 100000。
        bull_weight: BULL 市仓位，默认 1.0（满仓）。
        bear_weight: BEAR 市仓位，默认 0.3（三成仓）。
        range_weight: RANGE 市仓位，默认 0.6（六成仓）。
        rf_annual: 年化无风险利率，默认 3%。

    返回:
        {
            "total_return": 0.856,       # 策略总收益率
            "annual_return": 0.142,      # 策略年化
            "max_drawdown": -0.25,       # 策略最大回撤
            "sharpe": 0.85,              # 策略夏普比率
            "buyhold_total_return": 0.92,
            "buyhold_annual_return": 0.15,
            "buyhold_max_drawdown": -0.35,
            "buyhold_sharpe": 0.62,
            "vs_buyhold": {
                "return_alpha": -0.064,   # 策略年化 − 基准年化
                "drawdown_reduction": 0.10, # buyhold_max_dd − strategy_max_dd（正值=改善）
                "sharpe_improvement": 0.23,
            },
            "equity_curve": [
                {"date": "20200102", "nav": 100000.0, "weight": 1.0, "regime": "BULL"},
                ...
            ]
        }
    """
    if not daily_data or not regimes:
        return {"error": "empty_data"}

    # 按 trade_date 建索引
    regime_map = {r["trade_date"]: r["regime"] for r in regimes if r.get("regime") != "UNKNOWN"}

    # 确保升序
    rows = list(daily_data)
    if rows and rows[0].get("trade_date", "") > rows[-1].get("trade_date", ""):
        rows.reverse()

    weight_map = {"BULL": bull_weight, "BEAR": bear_weight, "RANGE": range_weight}

    # ── 逐日模拟 ──
    strategy_nav = initial_capital
    buyhold_nav = initial_capital
    strategy_daily_returns: list[float] = []
    buyhold_daily_returns: list[float] = []
    equity_curve: list[dict] = []
    peak_nav = initial_capital
    max_dd = 0.0

    prev_close: float | None = None

    for i, row in enumerate(rows):
        dt = row.get("trade_date", "")
        close = float(row["close"])
        regime = regime_map.get(dt, "UNKNOWN")
        weight = weight_map.get(regime, range_weight)

        if i == 0:
            prev_close = close
            equity_curve.append({
                "date": dt, "nav": round(strategy_nav, 2),
                "weight": weight, "regime": regime,
            })
            continue

        # 当日收益率
        daily_ret = (close - prev_close) / prev_close if prev_close and prev_close > 0 else 0.0

        # 策略：权重 × 日收益率
        strategy_ret = daily_ret * weight
        strategy_nav *= (1 + strategy_ret)
        strategy_daily_returns.append(strategy_ret)

        # 基准（buy-and-hold）：满仓全收益
        buyhold_ret = daily_ret
        buyhold_nav *= (1 + buyhold_ret)
        buyhold_daily_returns.append(buyhold_ret)

        # 追踪最大回撤
        if strategy_nav > peak_nav:
            peak_nav = strategy_nav
        dd = (strategy_nav - peak_nav) / peak_nav if peak_nav > 0 else 0.0
        if dd < max_dd:
            max_dd = dd

        equity_curve.append({
            "date": dt, "nav": round(strategy_nav, 2),
            "weight": weight, "regime": regime,
        })
        prev_close = close

    # ── 基准最大回撤 ──
    buyhold_peak = initial_capital
    buyhold_max_dd = 0.0
    for nav_val in [initial_capital] + [
        initial_capital * math.prod([1 + r for r in buyhold_daily_returns[: k + 1]])
        for k in range(len(buyhold_daily_returns))
    ]:
        if nav_val > buyhold_peak:
            buyhold_peak = nav_val
        dd = (nav_val - buyhold_peak) / buyhold_peak if buyhold_peak > 0 else 0.0
        if dd < buyhold_max_dd:
            buyhold_max_dd = dd

    # ── 指标计算 ──
    total_return = (strategy_nav / initial_capital - 1) if initial_capital > 0 else 0.0
    buyhold_total_return = (buyhold_nav / initial_capital - 1) if initial_capital > 0 else 0.0

    trading_days = len(strategy_daily_returns)
    years = trading_days / 252.0 if trading_days > 0 else 0.0

    annual_return = (1 + total_return) ** (1 / years) - 1 if years > 0 and total_return > -1 else total_return
    buyhold_annual_return = ((1 + buyhold_total_return) ** (1 / years) - 1
                             if years > 0 and buyhold_total_return > -1
                             else buyhold_total_return)

    sharpe = _calc_sharpe(strategy_daily_returns, rf_annual) if strategy_daily_returns else 0.0
    buyhold_sharpe = _calc_sharpe(buyhold_daily_returns, rf_annual) if buyhold_daily_returns else 0.0

    return {
        "total_return": round(total_return, 4),
        "annual_return": round(annual_return, 4),
        "max_drawdown": round(max_dd, 4),
        "sharpe": round(sharpe, 4),
        "buyhold_total_return": round(buyhold_total_return, 4),
        "buyhold_annual_return": round(buyhold_annual_return, 4),
        "buyhold_max_drawdown": round(buyhold_max_dd, 4),
        "buyhold_sharpe": round(buyhold_sharpe, 4),
        "vs_buyhold": {
            "return_alpha": round(annual_return - buyhold_annual_return, 4),
            "drawdown_reduction": round(buyhold_max_dd - max_dd, 4),
            "sharpe_improvement": round(sharpe - buyhold_sharpe, 4),
        },
        "equity_curve": equity_curve,
        "_meta": {
            "initial_capital": initial_capital,
            "bull_weight": bull_weight,
            "bear_weight": bear_weight,
            "range_weight": range_weight,
            "trading_days": trading_days,
            "years": round(years, 2),
        },
    }


def _calc_sharpe(daily_returns: list[float], rf_annual: float) -> float:
    """年化夏普比率。"""
    if not daily_returns:
        return 0.0
    n = len(daily_returns)
    mean_ret = sum(daily_returns) / n
    rf_daily = (1 + rf_annual) ** (1 / 252) - 1
    excess = [r - rf_daily for r in daily_returns]
    if n < 2:
        return 0.0
    var = sum((e - sum(excess) / n) ** 2 for e in excess) / (n - 1)
    std = math.sqrt(var)
    if std == 0:
        return 0.0
    return (mean_ret - rf_daily) / std * math.sqrt(252)
