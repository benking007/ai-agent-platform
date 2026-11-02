#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""web_quote_yf — yfinance（Yahoo Finance 非官方 API）股票综合行情/基本面 fallback。

填补 Tushare 港股 / 美股 fina/indicator 偶尔 503 / 限频空数据的缺口。
关键字段：分析师一致目标价 + 评级 + 前向 PE/EPS（Tushare 港股没有这些）。

设计要点（应对 Yahoo 严格限频）：
1. **进程级节流**：最小调用间隔 5s（threading.Lock 保护）
2. **持久缓存**：SQLite，每个 symbol 24h TTL；命中缓存直接返回
3. **失败熔断**：连续 3 次 429 → 30 分钟 cooldown，期间所有请求直接返回过期缓存（stale flag）
4. **降级链**：yfinance 上游 → 旧缓存（stale）→ no_data

返回统一 schema（成功时）：
    {
      success: True, symbol: "1357.HK", source: "yfinance",
      currency: "HKD", longname: "Meitu, Inc.",
      price: 4.72, prev_close: 4.68, change_pct: 0.85,
      market_cap: ..., trailing_pe: 26.5, forward_pe: 17.0,
      trailing_eps: ..., eps_forward: ..., target_mean: 6.8,
      n_analysts: 12, dividend_yield: 0.021, recommendation: "buy",
      week52_high: 12.56, week52_low: 4.10, beta: ...,
      _cached: False, _cache_age_h: 0.0, _stale: False,
      _fetched_at: "..."
    }
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time as _time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

BJ_TZ = timezone(timedelta(hours=8))

# ───────── 配置 ─────────
DB_PATH = os.environ.get(
    "WEB_QUOTE_DB",
    str(Path(__file__).resolve().parent.parent / "data" / "web_quote_cache.db"),
)
CACHE_TTL_HOURS = float(os.environ.get("WEB_QUOTE_TTL_HOURS", "24"))
THROTTLE_SEC = float(os.environ.get("WEB_QUOTE_THROTTLE_SEC", "5"))
FAILURE_THRESHOLD = int(os.environ.get("WEB_QUOTE_FAILURE_THRESHOLD", "3"))
COOLDOWN_SEC = int(os.environ.get("WEB_QUOTE_COOLDOWN_SEC", "1800"))
HTTP_TIMEOUT = float(os.environ.get("WEB_QUOTE_HTTP_TIMEOUT", "10"))

# ───────── 全局状态 ─────────
_LOCK = threading.Lock()
_last_call_ts: float = 0.0
_consec_failures: int = 0
_cooldown_until_ts: float = 0.0


# ───────── SQLite 缓存 ─────────
def _ensure_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS quote_cache ("
        "symbol TEXT PRIMARY KEY, "
        "data TEXT NOT NULL, "
        "fetched_at REAL NOT NULL)"
    )
    conn.commit()
    return conn


def _cache_get(symbol: str) -> Optional[Dict[str, Any]]:
    import json as _json
    try:
        conn = _ensure_db()
        cur = conn.execute(
            "SELECT data, fetched_at FROM quote_cache WHERE symbol=?", (symbol,)
        )
        row = cur.fetchone()
        conn.close()
        if not row:
            return None
        data, fetched_at = row
        return {"_data": _json.loads(data), "_fetched_at": float(fetched_at)}
    except Exception:
        return None


def _cache_put(symbol: str, data: Dict[str, Any]) -> None:
    import json as _json
    try:
        conn = _ensure_db()
        conn.execute(
            "INSERT OR REPLACE INTO quote_cache (symbol, data, fetched_at) VALUES (?, ?, ?)",
            (symbol, _json.dumps(data, ensure_ascii=False), _time.time()),
        )
        conn.commit()
        conn.close()
    except Exception as exc:
        print(f"[web_quote_yf] cache_put failed: {exc}", flush=True)


# ───────── 符号归一化 ─────────
def normalize_symbol(symbol: str, market: str = "auto") -> str:
    """归一化到 yfinance 期望的格式。

    HK: 1357 / 01357 / 1357.HK / 01357.HK → 1357.HK（yfinance 不要前导 0）
    US: AAPL / AAPL.US / AAPL.NASDAQ → AAPL
    """
    s = (symbol or "").strip().upper()
    if not s:
        raise ValueError("empty symbol")

    market_norm = (market or "auto").upper()
    if market_norm == "AUTO":
        if s.replace(".HK", "").isdigit():
            market_norm = "HK"
        else:
            market_norm = "US"

    if market_norm == "HK":
        # yfinance 港股需要至少 4 位数字（0700.HK 不是 700.HK），与 Google Finance 一致
        core = s.replace(".HK", "").lstrip("0") or "0"
        if len(core) < 4:
            core = core.zfill(4)
        return f"{core}.HK"
    if market_norm == "US":
        # Keep share classes. Yahoo uses BRK-B / BF-B rather than BRK.B / BF.B.
        s = re.sub(r"\.(US|NASDAQ|NYSE|AMEX)$", "", s)
        return s.replace(".", "-")
    return s


# ───────── 核心抓取 ─────────
def _fetch_from_yfinance(symbol: str) -> Dict[str, Any]:
    """单次调用 yfinance，无任何节流/缓存。可能抛 YFRateLimitError。"""
    import yfinance as yf
    t = yf.Ticker(symbol)
    info = t.info or {}

    # 字段映射（None 安全）
    out: Dict[str, Any] = {
        "success": True,
        "symbol": symbol,
        "source": "yfinance",
        "currency": info.get("currency"),
        "longname": info.get("longName") or info.get("shortName"),
        "price": info.get("currentPrice") or info.get("regularMarketPrice"),
        "prev_close": info.get("previousClose") or info.get("regularMarketPreviousClose"),
        "market_cap": info.get("marketCap"),
        "trailing_pe": info.get("trailingPE"),
        "forward_pe": info.get("forwardPE"),
        "trailing_eps": info.get("trailingEps"),
        "eps_forward": info.get("epsForward"),
        "target_mean": info.get("targetMeanPrice"),
        "target_low": info.get("targetLowPrice"),
        "target_high": info.get("targetHighPrice"),
        "n_analysts": info.get("numberOfAnalystOpinions"),
        "dividend_yield": info.get("dividendYield"),
        "week52_high": info.get("fiftyTwoWeekHigh"),
        "week52_low": info.get("fiftyTwoWeekLow"),
        "beta": info.get("beta"),
        "recommendation": info.get("recommendationKey"),
        "quote_type": info.get("quoteType"),
        "price_to_book": info.get("priceToBook"),
        "enterprise_value": info.get("enterpriseValue"),
        "total_revenue": info.get("totalRevenue"),
        "free_cashflow": info.get("freeCashflow"),
        "financial_currency": info.get("financialCurrency"),
        "industry": info.get("industry"),
        "business_summary": info.get("longBusinessSummary"),
        "roe_ratio": info.get("returnOnEquity"),
        "gross_margin_ratio": info.get("grossMargins"),
        "net_margin_ratio": info.get("profitMargins"),
        "revenue_growth_ratio": info.get("revenueGrowth"),
        "annual_dividend_rate": info.get("trailingAnnualDividendRate"),
        # Provider observation time is distinct from our cache insertion time.
        "quote_time_epoch": info.get("regularMarketTime"),
    }
    # change_pct 自算
    if out["price"] and out["prev_close"]:
        try:
            out["change_pct"] = round(
                (out["price"] - out["prev_close"]) / out["prev_close"] * 100, 4
            )
        except Exception:
            out["change_pct"] = None
    return out


def fetch_web_quote(symbol: str, market: str = "auto") -> Dict[str, Any]:
    """统一入口：缓存优先 → 节流 + 调 yfinance → 写回缓存 / fallback 到 stale 缓存。

    返回总是 dict，不会抛。失败时 success=False + error 字段。
    """
    global _last_call_ts, _consec_failures, _cooldown_until_ts

    try:
        norm_sym = normalize_symbol(symbol, market)
    except Exception as exc:
        return {"success": False, "error": f"bad_symbol: {exc}"}

    # 1) 缓存命中检查（新鲜）
    cached = _cache_get(norm_sym)
    now = _time.time()
    if cached:
        age_h = (now - cached["_fetched_at"]) / 3600
        if age_h <= CACHE_TTL_HOURS:
            out = dict(cached["_data"])
            out["_cached"] = True
            out["_cache_age_h"] = round(age_h, 2)
            out["_stale"] = False
            return out

    # 2) 节流 + 熔断检查（写共享状态前持锁）
    with _LOCK:
        if now < _cooldown_until_ts:
            # 在熔断窗口里：直接返回 stale 缓存
            if cached:
                out = dict(cached["_data"])
                out["_cached"] = True
                out["_cache_age_h"] = round((now - cached["_fetched_at"]) / 3600, 2)
                out["_stale"] = True
                out["_note"] = f"cooldown until {datetime.fromtimestamp(_cooldown_until_ts, BJ_TZ).strftime('%H:%M:%S')}"
                return out
            return {
                "success": False,
                "symbol": norm_sym,
                "error": "rate_limited_cooldown",
                "_note": "consecutive Yahoo 429s triggered cooldown, no stale cache available",
            }

        # 强制最小调用间隔
        wait_for = THROTTLE_SEC - (now - _last_call_ts)
        if wait_for > 0:
            _time.sleep(wait_for)
        _last_call_ts = _time.time()

    # 3) 调 yfinance
    try:
        data = _fetch_from_yfinance(norm_sym)
        if data.get("price") is None and data.get("trailing_pe") is None:
            # yfinance 返回空壳（symbol 不存在 / 已退市）— 不算 429 失败
            data["success"] = False
            data["error"] = "no_data_from_yahoo"
            return data
        # Persist fetch provenance as well, including when read back from cache.
        data["_fetched_at"] = datetime.now(BJ_TZ).isoformat()
        _cache_put(norm_sym, data)
        with _LOCK:
            _consec_failures = 0
        data["_cached"] = False
        data["_cache_age_h"] = 0.0
        data["_stale"] = False
        return data
    except Exception as exc:
        exc_name = type(exc).__name__
        is_rate_limit = "RateLimit" in exc_name or "429" in str(exc) or "TooManyRequests" in str(exc)
        if is_rate_limit:
            with _LOCK:
                _consec_failures += 1
                if _consec_failures >= FAILURE_THRESHOLD:
                    _cooldown_until_ts = _time.time() + COOLDOWN_SEC
                    print(
                        f"[web_quote_yf] cooldown until {datetime.fromtimestamp(_cooldown_until_ts, BJ_TZ).strftime('%H:%M:%S')} "
                        f"after {_consec_failures} consecutive 429s",
                        flush=True,
                    )
        # 上游失败：尝试 stale 缓存
        if cached:
            out = dict(cached["_data"])
            out["_cached"] = True
            out["_cache_age_h"] = round((_time.time() - cached["_fetched_at"]) / 3600, 2)
            out["_stale"] = True
            out["_note"] = f"upstream failed ({exc_name}), returning stale cache"
            return out
        return {
            "success": False,
            "symbol": norm_sym,
            "error": f"{exc_name}: {str(exc)[:200]}",
        }


__all__ = ["fetch_web_quote", "normalize_symbol"]
