# -*- coding: utf-8 -*-
"""
美股牛熊回测 API 路由：/api/v1/us-backtest

3 个端点：
  GET  /regime    牛熊阶段划分
  GET  /run       完整回测
  GET  /summary   当前周期快览

数据来源：data_mirror → Tushare us_daily → 日线 close / trade_date。
Tushare 数据不足（<200行）时自动 fallback 到 /tmp/{symbol}_5y_daily.json（yfinance 拉取的5年日线）。
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from data_mirror import MIRROR_ENABLED, get_or_fetch
from us_backtest.regime import classify_regime
from us_backtest.backtest import run_backtest

log = logging.getLogger("fin-data.us-backtest")

router = APIRouter(prefix="/api/v1/us-backtest", tags=["us-backtest"])

_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.-]{0,14}$")
_DATE_RE = re.compile(r"^\d{8}$")


# ── 辅助函数 ────────────────────────────────────────────────────────────────


def _yesterday_yyyymmdd() -> str:
    """返回最近一个工作日（排除周末），格式 YYYYMMDD。"""
    d = datetime.now() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def _fallback_from_json(symbol: str, start_date: str | None,
                        end_date: str | None) -> list[dict]:
    """从 /tmp/{symbol}_5y_daily.json 加载 yfinance 拉取的数据作为 fallback。

    返回按 trade_date 排序的日线列表，按 start_date / end_date 过滤。
    文件不存在或解析失败返回空 list。
    """
    symbol = symbol.strip().upper()
    if not _SYMBOL_RE.fullmatch(symbol):
        log.warning("fallback JSON skipped for invalid symbol: %s", symbol)
        return []
    json_path = f"/tmp/{symbol}_5y_daily.json"
    if not os.path.exists(json_path):
        log.warning("fallback JSON not found: %s", json_path)
        return []

    try:
        with open(json_path, "r") as f:
            rows = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("fallback JSON read failed for %s: %s", symbol, exc)
        return []

    # 按日期过滤
    rows = [r for r in rows if isinstance(r, dict)]
    if start_date:
        rows = [r for r in rows if str(r.get("trade_date") or "") >= start_date]
    if end_date:
        rows = [r for r in rows if str(r.get("trade_date") or "") <= end_date]

    # 确保 close 字段存在（yfinance 导出的格式）
    rows = [r for r in rows if r.get("close") is not None]

    if rows:
        log.info("fallback JSON used for %s: %d rows (%s ~ %s)",
                 symbol, len(rows), rows[0]["trade_date"], rows[-1]["trade_date"])
    return rows


def _fetch_daily(symbol: str, start_date: str | None,
                 end_date: str | None, limit: int | None = None) -> list[dict]:
    """通过 data_mirror 获取美股日线（ts_code 无后缀，如 AAPL）。

    Tushare 数据不足（< 200 行）时自动 fallback 到本地 JSON 文件。
    失败返回空 list，由调用方处理。
    """
    if not MIRROR_ENABLED:
        return []

    rows: list[dict] = []
    try:
        rows = get_or_fetch(
            "us_daily",
            symbol,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
        )
    except Exception as exc:
        log.warning("data_mirror fetch failed for %s: %s", symbol, exc)

    # Tushare us_daily 缓存不足时 fallback 到 yfinance JSON
    MIN_ROWS_FOR_MA200 = 300  # 200 日均线需要足够预热
    if len(rows) < MIN_ROWS_FOR_MA200:
        log.info("Tushare returned only %d rows for %s, trying JSON fallback", len(rows), symbol)
        fallback_rows = _fallback_from_json(symbol, start_date, end_date)
        if fallback_rows and len(fallback_rows) > len(rows):
            rows = fallback_rows

    return rows


def _error(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": msg})


def _clean_symbol(symbol: str) -> str | JSONResponse:
    sym = (symbol or "").strip().upper()
    if not _SYMBOL_RE.fullmatch(sym):
        return _error("symbol 必须是 1-15 位美股 ticker（字母开头，可含数字、点、短横线）", status=400)
    return sym


def _validate_dates(start_date: str | None, end_date: str | None) -> JSONResponse | None:
    for label, value in (("start_date", start_date), ("end_date", end_date)):
        if value and not _DATE_RE.fullmatch(value):
            return _error(f"{label} 必须是 YYYYMMDD", status=400)
    if start_date and end_date and start_date > end_date:
        return _error("start_date 不能晚于 end_date", status=400)
    return None


# ── /regime ────────────────────────────────────────────────────────────────


@router.get("/regime")
def us_backtest_regime(
    symbol: str = Query(..., description="美股代码，如 AAPL / MSFT / SPY"),
    start_date: Optional[str] = Query(None, description="起始日期 YYYYMMDD，默认 = end_date - 5年"),
    end_date: Optional[str] = Query(None, description="结束日期 YYYYMMDD，默认 T-1 工作日"),
):
    """牛熊阶段划分。

    基于 200 日均线 + 回撤阈值，将每一交易日标记为 BULL / BEAR / RANGE。
    返回周期分段 + 汇总统计 + 每日明细。
    """
    sym = _clean_symbol(symbol)
    if isinstance(sym, JSONResponse):
        return sym
    if err := _validate_dates(start_date, end_date):
        return err
    if not end_date:
        end_date = _yesterday_yyyymmdd()
    if not start_date:
        # 默认 5 年 + sma200 预热余量
        s = datetime.strptime(end_date, "%Y%m%d") - timedelta(days=5 * 365 + 300)
        start_date = s.strftime("%Y%m%d")

    rows = _fetch_daily(sym, start_date, end_date)
    if not rows:
        return _error(
            f"无法获取 {sym} 的日线数据 (mirror_enabled={MIRROR_ENABLED})。"
            "请确认代码正确且 data_mirror 已缓存。",
            status=503,
        )

    try:
        result = classify_regime(rows)
    except Exception as exc:
        log.exception("classify_regime failed for %s", sym)
        return _error(f"牛熊判定失败: {exc}", status=500)

    return {
        "symbol": sym,
        "regime_periods": result["regime_periods"],
        "summary": result["summary"],
        "_meta": {
            "start_date": start_date,
            "end_date": end_date,
            "rows": len(rows),
            "mirror_enabled": MIRROR_ENABLED,
        },
    }


# ── /run ───────────────────────────────────────────────────────────────────


@router.get("/run")
def us_backtest_run(
    symbol: str = Query(..., description="美股代码，如 AAPL / MSFT / SPY"),
    start_date: Optional[str] = Query(None, description="起始日期 YYYYMMDD"),
    end_date: Optional[str] = Query(None, description="结束日期 YYYYMMDD，默认 T-1"),
    initial_capital: float = Query(100000.0, ge=1000, description="初始资金"),
    bull_weight: float = Query(1.0, ge=0.0, le=2.0, description="BULL 市仓位权重"),
    bear_weight: float = Query(0.3, ge=0.0, le=2.0, description="BEAR 市仓位权重"),
    range_weight: float = Query(0.6, ge=0.0, le=2.0, description="RANGE 市仓位权重"),
):
    """完整策略回测。

    基于牛熊判定动态调仓，对比 buy-and-hold 基准，输出总收益、年化、
    最大回撤、夏普比率等指标。
    """
    sym = _clean_symbol(symbol)
    if isinstance(sym, JSONResponse):
        return sym
    if err := _validate_dates(start_date, end_date):
        return err
    if not end_date:
        end_date = _yesterday_yyyymmdd()
    if not start_date:
        s = datetime.strptime(end_date, "%Y%m%d") - timedelta(days=5 * 365 + 300)
        start_date = s.strftime("%Y%m%d")

    rows = _fetch_daily(sym, start_date, end_date)
    if not rows:
        return _error(
            f"无法获取 {sym} 的日线数据。",
            status=503,
        )

    try:
        regime_result = classify_regime(rows)
        daily_labels = regime_result["daily"]
    except Exception as exc:
        log.exception("classify_regime failed for %s", sym)
        return _error(f"牛熊判定失败: {exc}", status=500)

    try:
        bt = run_backtest(
            rows,
            daily_labels,
            initial_capital=initial_capital,
            bull_weight=bull_weight,
            bear_weight=bear_weight,
            range_weight=range_weight,
        )
    except Exception as exc:
        log.exception("run_backtest failed for %s", sym)
        return _error(f"回测失败: {exc}", status=500)

    return {
        "symbol": sym,
        "total_return": bt["total_return"],
        "annual_return": bt["annual_return"],
        "max_drawdown": bt["max_drawdown"],
        "sharpe": bt["sharpe"],
        "buyhold_total_return": bt["buyhold_total_return"],
        "buyhold_annual_return": bt["buyhold_annual_return"],
        "buyhold_max_drawdown": bt["buyhold_max_drawdown"],
        "buyhold_sharpe": bt["buyhold_sharpe"],
        "vs_buyhold": bt["vs_buyhold"],
        "_meta": {
            "start_date": start_date,
            "end_date": end_date,
            "rows": len(rows),
            "mirror_enabled": MIRROR_ENABLED,
            "current_regime": regime_result["summary"]["current_regime"],
            **bt.get("_meta", {}),
        },
    }


# ── /summary ───────────────────────────────────────────────────────────────


@router.get("/summary")
def us_backtest_summary(
    symbol: str = Query(..., description="美股代码，如 AAPL / MSFT / SPY"),
):
    """当前周期快览。

    获取最近 5 年数据做牛熊判定，返回当前 regime + 5 年分布统计。
    """
    sym = _clean_symbol(symbol)
    if isinstance(sym, JSONResponse):
        return sym
    end_date = _yesterday_yyyymmdd()
    s = datetime.strptime(end_date, "%Y%m%d") - timedelta(days=5 * 365 + 300)
    start_date = s.strftime("%Y%m%d")

    rows = _fetch_daily(sym, start_date, end_date)
    if not rows:
        return _error(
            f"无法获取 {sym} 的日线数据。",
            status=503,
        )

    try:
        result = classify_regime(rows)
    except Exception as exc:
        log.exception("classify_regime failed for %s", sym)
        return _error(f"牛熊判定失败: {exc}", status=500)

    summary = result["summary"]

    # 最近一段 regime
    current_period = None
    if result["regime_periods"]:
        current_period = result["regime_periods"][-1]

    return {
        "symbol": sym,
        "current_regime": summary["current_regime"],
        "current_period": current_period,
        "data_start": summary["data_start"],
        "data_end": summary["data_end"],
        "total_trading_days": summary["total_trading_days"],
        "distribution": {
            "bull": {"days": summary["bull_days"], "pct": summary["bull_pct"]},
            "bear": {"days": summary["bear_days"], "pct": summary["bear_pct"]},
            "range": {"days": summary["range_days"], "pct": summary["range_pct"]},
        },
        "_meta": {
            "sma_window": summary["sma_window"],
            "mirror_enabled": MIRROR_ENABLED,
        },
    }
