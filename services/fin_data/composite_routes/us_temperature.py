from __future__ import annotations

import asyncio
import csv
import io
import json
import math
import re
import time
from datetime import date as dt_date
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Sequence

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from clients.cboe_pcr_client import fetch_latest_pcr, pcr_to_temperature_score
from clients.fred_client import fetch_credit_spreads, fetch_fred_series_observations
from clients.spy_holdings_client import fetch_spy_holdings, fetch_spy_ma200_data, spy_components_to_width
from clients.yahoo_finance_client import fetch_quote

try:
    import numpy as np
except Exception:  # noqa: BLE001
    np = None  # type: ignore[assignment]

router = APIRouter(
    prefix="/api/v1/composite/us-temperature",
    tags=["us-temperature"],
)

BJ_TZ = timezone(timedelta(hours=8))

INDEXES = {
    "SPX": {"symbol": "^GSPC", "name": "S&P 500"},
    "NDX": {"symbol": "^NDX", "name": "Nasdaq 100"},
}
# 指数点位仍以 Yahoo 10 年日线为主。该序列停在旧交易日时，用 mirror_us_daily
# 里跟踪同一指数的 ETF 日收益把序列接到最新交易日，不把 ETF 价格当成指数点位。
INDEX_HISTORY_PROXY = {"SPX": "SPY", "NDX": "QQQ"}
_MIRROR_ANCHOR_LOOKBACK_DAYS = 7
VIX_SYMBOL = "^VIX"
VIX_FRED_SERIES_ID = "VIXCLS"
SAFE_ASSET_FRED_SERIES = {
    "yield_curve": "T10Y2Y",
    "tips_real_yield": "DFII10",
}
METHOD_VERSION = "1.0.0"
SNAPSHOT_QUALITY_GRADE = "A-"

WEIGHTS = {
    "valuation": 0.60,
    "trend": 0.15,
    "breadth": 0.10,
    "volatility": 0.10,
    "drawdown": 0.05,
}
BREADTH_TARGET_SIZES = {"SPX": 500, "NDX": 100}
BREADTH_TOP_N_SPX = 100
BREADTH_TOP_N_NDX = 100
BREADTH_YAHOO_MAX_CONCURRENCY = 4
BREADTH_YAHOO_TIMEOUT_SEC = 8.0
BREADTH_YAHOO_MAX_ATTEMPTS = 1
# 整批 Yahoo 补洞的墙钟上限。cron 15 分钟会被超时杀掉，这里留在数分钟内。
BREADTH_YAHOO_BUDGET_SEC = 150.0
BREADTH_BACKFILL_BUDGET_SEC = 240.0
BREADTH_LOCAL_LOOKBACK_DAYS = 450
BREADTH_MA200_BARS = 200
BREADTH_NDX_MIN_SAMPLE = 30
BREADTH_NDX_NOTE = "Nasdaq 100 宽度——使用 QQQ ETF 持仓 MA200 比例"
QQQ_HOLDINGS_URL = (
    "https://www.invesco.com/us/financial-products/etfs/holdings/main/holdings/0"
    "?audienceType=Advisor&action=download&ticker=QQQ"
)
SPY_PRODUCT_PAGE_URL = "https://www.ssga.com/us/en/intermediary/etfs/spdr-sp-500-etf-trust-spy"
QQQ_PRODUCT_PAGE_URL = "https://www.ssga.com/us/en/intermediary/etfs/invesco-qqq-trust-qqq"
QQQ_YAHOO_SUMMARY_URL = "https://query1.finance.yahoo.com/v10/finance/quoteSummary/QQQ"
QQQ_MULTPL_PE_HISTORY_URL = "https://www.multpl.com/nasdaq-100-pe-ratio/table/by-month"
QQQ_NASDAQ_HISTORY_URL = "https://api.nasdaq.com/api/quote/QQQ/historical"
NDX_VALUATION_VERSION = 6
DANJUAN_BASE_URL = "https://danjuanfunds.com"
DANJUAN_VALUATION_PAGE_URL = f"{DANJUAN_BASE_URL}/dj-valuation-table-detail"
DANJUAN_INDEX_EVA_DETAIL_URL = f"{DANJUAN_BASE_URL}/djapi/index_eva/detail"
DANJUAN_INDEX_EVA_PE_HISTORY_URL = f"{DANJUAN_BASE_URL}/djapi/index_eva/pe_history"
DANJUAN_PE_TTL_DAYS = 30
INDEX_TO_DANJUAN_CODE = {"SPX": "SP500", "NDX": "NDX"}
MACROMICRO_FORWARD_PE = {
    "NDX": {
        "value": 24.52,
        "as_of": "2026-06",
        "source": "macromicro:series:23955",
        "source_url": "https://en.macromicro.me/series/23955/nasdaq-100-pe",
    },
    "SPX": {
        "value": 20.79,
        "as_of": "2026-06-23",
        "source": "macromicro:series:20052",
        "source_url": "https://en.macromicro.me/series/20052/sp500-forward-pe-ratio",
    },
}
QQQ_VERIFIED_TRAILING_PE = 29.36
QQQ_VERIFIED_TRAILING_PE_AS_OF = "2026-07-29"
QQQ_VERIFIED_TRAILING_PE_SOURCE = "verified_snapshot:yahoo_finance:QQQ_quote_summary"
NASDAQ100_MANUAL_AS_OF = "2026-07-30"
NASDAQ100_MANUAL_TICKERS = (
    "NVDA", "MSFT", "AAPL", "AMZN", "META", "AVGO", "GOOGL", "GOOG", "TSLA", "COST",
    "NFLX", "PLTR", "AMD", "CSCO", "TMUS", "LIN", "ISRG", "INTU", "BKNG", "PEP",
    "TXN", "QCOM", "AMGN", "AMAT", "HON", "ADP", "GILD", "PANW", "APP", "MELI",
    "MU", "CEG", "LRCX", "CMCSA", "SBUX", "VRTX", "CRWD", "MAR", "KLAC", "MDLZ",
    "CTAS", "DASH", "ORLY", "ABNB", "CDNS", "SNPS", "REGN", "FTNT", "MSTR", "ASML",
    "MRVL", "PYPL", "CSX", "ADI", "NXPI", "PCAR", "ROST", "MNST", "AEP", "CPRT",
    "FANG", "TEAM", "FAST", "ODFL", "KDP", "CHTR", "EXC", "GEHC", "IDXX", "EA",
    "BKR", "XEL", "CTSH", "MCHP", "AZN", "WBD", "DDOG", "TTD", "VRSK", "DXCM",
    "KHC", "TTWO", "ZS", "BIIB", "ON", "MDB", "ARM", "GFS", "LULU", "ILMN",
    "INSM", "CCL", "SHOP", "WDAY", "ALNY", "CSGP", "PAYX", "ROP", "ADSK", "PDD",
)

FORMULA_DISCLOSURE = {
    "formula": "Temperature = Σ(weight_i × score_i), i ∈ {valuation, trend, market_breadth, volatility, drawdown}",
    "weights": {
        "valuation": 0.60,
        "trend": 0.15,
        "market_breadth": 0.10,
        "volatility": 0.10,
        "drawdown": 0.05,
    },
    "normalization": (
        "Each factor score ∈ [0,100]. SPX and NDX valuation use Danjuan Funds index PE(TTM) "
        "and its published 10-year PE percentile, refreshed monthly into MySQL. "
        "SPX falls back to Yahoo index price / maintained S&P 500 TTM EPS, while NDX falls back "
        "to a clearly labeled QQQ price-percentile proxy, only when Danjuan is unavailable. "
        "Breadth uses % above 200-day MA. Volatility uses VIX 5-year percentile inversion. "
        "Drawdown uses all-time peak drawdown. Trend uses 125-day EMA deviation. "
        "market_breadth: SPX uses SPY ETF top-100 weighted holdings (SSGA daily xlsx); "
        "NDX uses QQQ ETF holdings (Invesco download, with a maintained Nasdaq-100 ticker fallback). "
        "200-day MA prefers mirror_us_daily closes and calls Yahoo only for names still missing. "
        "Coverage rate is displayed in factor.raw.coveragePct."
    ),
    "bands": [
        {"label": "极寒", "range": "[0,20)", "color": "#1a73e8"},
        {"label": "偏冷", "range": "[20,40)", "color": "#0d9488"},
        {"label": "中性", "range": "[40,60)", "color": "#6b7280"},
        {"label": "偏热", "range": "[60,80)", "color": "#f97316"},
        {"label": "过热", "range": "[80,100]", "color": "#dc2626"},
    ],
}

ZONES = [
    {"key": "VERY_COLD", "label": "极寒", "color": "#1a73e8", "min": 0, "max": 20},
    {"key": "COLD", "label": "偏冷", "color": "#0d9488", "min": 20, "max": 40},
    {"key": "NEUTRAL", "label": "中性", "color": "#6b7280", "min": 40, "max": 60},
    {"key": "WARM", "label": "偏热", "color": "#f97316", "min": 60, "max": 80},
    {"key": "HOT", "label": "过热", "color": "#dc2626", "min": 80, "max": 100},
]

VIX_BANDS = [
    {"key": "CALM", "label": "平静乐观", "min": None, "max": 15.0, "description": "隐含波动处于较低区间"},
    {"key": "NEUTRAL", "label": "中性", "min": 15.0, "max": 20.0, "description": "市场波动预期温和"},
    {"key": "TENSE", "label": "开始紧张", "min": 20.0, "max": 30.0, "description": "波动预期抬升"},
    {"key": "VOLATILE", "label": "剧烈波动", "min": 30.0, "max": 40.0, "description": "风险事件或快速重定价概率上升"},
    {"key": "PANIC", "label": "罕见恐慌", "min": 40.0, "max": 60.0, "description": "极端波动环境"},
    {"key": "SHOCK", "label": "极端冲击", "min": 60.0, "max": None, "description": "历史罕见水平；需突出数据有效性"},
]

SENTIMENT_WEIGHTS = {
    "market_momentum": 0.25,
    "market_breadth": 0.20,
    "volatility": 0.20,
    "options_sentiment": 0.15,
    "credit_risk": 0.10,
    "safe_asset_preference": 0.10,
}

SENTIMENT_ZONES = [
    {"key": "EXTREME_FEAR", "label": "极端恐惧", "min": 0, "max": 24},
    {"key": "FEAR", "label": "恐惧", "min": 25, "max": 44},
    {"key": "NEUTRAL", "label": "中性", "min": 45, "max": 55},
    {"key": "GREED", "label": "贪婪", "min": 56, "max": 75},
    {"key": "EXTREME_GREED", "label": "极端贪婪", "min": 76, "max": 100},
]

# Maintained S&P 500 TTM EPS table used to derive a production SPX/SPY PE proxy
# from Yahoo Finance index price. Values are from Multpl's S&P 500 Earnings
# table, which cites Standard & Poor's for current earnings and Robert Shiller
# for historical data. Refresh cadence should match the upstream quarterly
# reported earnings updates.
SP500_TTM_EPS_SOURCE = "manual_sp500_eps:multpl_sp500_earnings_by_year"
SP500_TTM_EPS_SOURCE_URL = "https://www.multpl.com/s-p-500-earnings/table/by-year"
SP500_TTM_EPS_TABLE = [
    {"date": "2008-12-31", "eps": 23.64},
    {"date": "2009-12-31", "eps": 78.82},
    {"date": "2010-12-31", "eps": 117.85},
    {"date": "2011-12-31", "eps": 128.67},
    {"date": "2012-12-31", "eps": 125.83},
    {"date": "2013-12-31", "eps": 143.58},
    {"date": "2014-12-31", "eps": 145.51},
    {"date": "2015-12-31", "eps": 122.17},
    {"date": "2016-12-31", "eps": 130.78},
    {"date": "2017-12-31", "eps": 148.85},
    {"date": "2018-12-31", "eps": 175.98},
    {"date": "2019-12-31", "eps": 181.25},
    {"date": "2020-12-31", "eps": 120.68},
    {"date": "2021-12-31", "eps": 237.01},
    {"date": "2022-12-31", "eps": 194.38},
    {"date": "2023-12-31", "eps": 209.50},
    {"date": "2024-12-31", "eps": 222.39},
    {"date": "2025-12-31", "eps": 247.98},
    {"date": "2026-03-31", "eps": 264.69},
]

DEV_BREADTH_INPUTS = {
    "SPX": {"above_200dma_pct": 68.0, "source": "dev_sample:index_constituent_breadth"},
    "NDX": {"above_200dma_pct": 58.0, "source": "dev_sample:index_constituent_breadth"},
}

DEV_SENTIMENT_INPUTS = {
    "options_sentiment": {
        "score": 54.0,
        "raw": "股票 Put/Call 五年分位开发样例反向分",
        "source": "dev_sample:options_sentiment",
    },
    "credit_risk": {
        "score": 62.0,
        "raw": "美国高收益债利差五年分位开发样例反向分",
        "source": "dev_sample:credit_risk",
    },
}

HISTORY_TTL_SEC = 30 * 60
SNAPSHOT_TTL_SEC = 60
FACTOR_TTL_SEC = 60
CREDIT_SPREAD_TTL_SEC = 6 * 60 * 60
SPY_BREADTH_TTL_SEC = 30 * 60
PCR_TTL_SEC = 6 * 60 * 60
VIX_FRED_TTL_SEC = 6 * 60 * 60
SAFE_ASSET_FRED_TTL_SEC = 6 * 60 * 60

_HISTORY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SNAPSHOT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_FACTOR_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CREDIT_SPREAD_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SPY_BREADTH_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SPY_FORWARD_PE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_QQQ_PE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_PCR_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_VIX_FRED_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SAFE_ASSET_FRED_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_DB_SNAPSHOT_HOT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

TEMPERATURE_CACHE_LOOKBACK_DAYS = 3

TEMPERATURE_CACHE_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS us_temperature_snapshots (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    index_code VARCHAR(10) NOT NULL COMMENT 'SPX or NDX',
    `date` DATE NOT NULL,
    temperature DECIMAL(5,1) NOT NULL,
    zone_label VARCHAR(10) NOT NULL,
    quality_grade VARCHAR(5) NOT NULL,
    is_stale TINYINT NOT NULL DEFAULT 0,
    factors JSON NOT NULL COMMENT '5 factor scores/source/quality',
    sentiment JSON COMMENT '6 sentiment items',
    source_as_of_map JSON COMMENT 'per-source dates',
    generated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_idx_date (index_code, `date`),
    INDEX idx_date (`date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS us_breadth_snapshots (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    index_code VARCHAR(10) NOT NULL DEFAULT 'SPX',
    `date` DATE NOT NULL,
    breadth_score DECIMAL(5,1) NOT NULL,
    sample_size INT NOT NULL,
    target_size INT NOT NULL,
    coverage_pct DECIMAL(5,1) NOT NULL,
    source VARCHAR(100) NOT NULL,
    quality VARCHAR(5) NOT NULL DEFAULT 'A-',
    generated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_idx_date (index_code, `date`),
    INDEX idx_date (`date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS us_breadth_members (
    index_code VARCHAR(10) NOT NULL,
    ticker VARCHAR(32) NOT NULL,
    as_of DATE NOT NULL,
    current_price DECIMAL(18,6) NOT NULL,
    ma200 DECIMAL(18,6) NOT NULL,
    source VARCHAR(64) NOT NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (index_code, ticker)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS us_pe_percentile (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    as_of_month DATE NOT NULL COMMENT '月末日期',
    pe_value DECIMAL(8,2) NOT NULL,
    percentile_10y DECIMAL(5,1) NOT NULL COMMENT '10年分位',
    eps_value DECIMAL(8,2) COMMENT 'TTM EPS',
    source VARCHAR(100) NOT NULL DEFAULT 'multpl+yahoo',
    generated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_month (as_of_month)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS index_valuation_danjuan (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    index_code VARCHAR(20) NOT NULL COMMENT 'NDX or SP500',
    pe_ttm DECIMAL(8,2) NOT NULL,
    pe_percentile DECIMAL(5,1) NOT NULL COMMENT '10年PE分位(0-100)',
    pe_median DECIMAL(8,2),
    pe_opportunity DECIMAL(8,2) COMMENT '机会值',
    pe_danger DECIMAL(8,2) COMMENT '危险值',
    pe_history JSON COMMENT '10年周频PE序列',
    fetched_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_idx (index_code),
    INDEX idx_fetched (fetched_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS us_vix_percentile (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    `date` DATE NOT NULL,
    vix_value DECIMAL(8,2) NOT NULL,
    percentile_5y DECIMAL(5,1) NOT NULL COMMENT '5年分位',
    source VARCHAR(100) NOT NULL DEFAULT 'fred+yahoo',
    generated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_date (`date`),
    INDEX idx_date (`date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

TEMPERATURE_CACHE_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS us_temperature_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    index_code TEXT NOT NULL,
    date TEXT NOT NULL,
    temperature REAL NOT NULL,
    zone_label TEXT NOT NULL,
    quality_grade TEXT NOT NULL,
    is_stale INTEGER NOT NULL DEFAULT 0,
    factors TEXT NOT NULL,
    sentiment TEXT,
    source_as_of_map TEXT,
    generated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(index_code, date)
);
CREATE INDEX IF NOT EXISTS idx_us_temperature_snapshots_date ON us_temperature_snapshots(date);

CREATE TABLE IF NOT EXISTS us_breadth_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    index_code TEXT NOT NULL DEFAULT 'SPX',
    date TEXT NOT NULL,
    breadth_score REAL NOT NULL,
    sample_size INTEGER NOT NULL,
    target_size INTEGER NOT NULL,
    coverage_pct REAL NOT NULL,
    source TEXT NOT NULL,
    quality TEXT NOT NULL DEFAULT 'A-',
    generated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(index_code, date)
);
CREATE INDEX IF NOT EXISTS idx_us_breadth_snapshots_date ON us_breadth_snapshots(date);

CREATE TABLE IF NOT EXISTS us_breadth_members (
    index_code TEXT NOT NULL,
    ticker TEXT NOT NULL,
    as_of TEXT NOT NULL,
    current_price REAL NOT NULL,
    ma200 REAL NOT NULL,
    source TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (index_code, ticker)
);

CREATE TABLE IF NOT EXISTS us_pe_percentile (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of_month TEXT NOT NULL,
    pe_value REAL NOT NULL,
    percentile_10y REAL NOT NULL,
    eps_value REAL,
    source TEXT NOT NULL DEFAULT 'multpl+yahoo',
    generated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(as_of_month)
);

CREATE TABLE IF NOT EXISTS index_valuation_danjuan (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    index_code TEXT NOT NULL,
    pe_ttm REAL NOT NULL,
    pe_percentile REAL NOT NULL,
    pe_median REAL,
    pe_opportunity REAL,
    pe_danger REAL,
    pe_history TEXT,
    fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(index_code)
);
CREATE INDEX IF NOT EXISTS idx_index_valuation_danjuan_fetched
    ON index_valuation_danjuan(fetched_at);

CREATE TABLE IF NOT EXISTS us_vix_percentile (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    vix_value REAL NOT NULL,
    percentile_5y REAL NOT NULL,
    source TEXT NOT NULL DEFAULT 'fred+yahoo',
    generated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(date)
);
CREATE INDEX IF NOT EXISTS idx_us_vix_percentile_date ON us_vix_percentile(date);
"""

_TEMPERATURE_CACHE_TABLES_READY = False


def _now_bj() -> datetime:
    return datetime.now(BJ_TZ)


def _cache_get(cache: dict[str, tuple[float, dict[str, Any]]], key: str, ttl_sec: int) -> dict[str, Any] | None:
    item = cache.get(key)
    if not item:
        return None
    fetched_at, payload = item
    age_s = time.time() - fetched_at
    if age_s > ttl_sec:
        return None
    out = dict(payload)
    out["_cache_age_s"] = round(age_s, 2)
    return out


def _cache_put(cache: dict[str, tuple[float, dict[str, Any]]], key: str, payload: dict[str, Any]) -> None:
    if payload.get("success", True):
        cache[key] = (time.time(), dict(payload))


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, dt_date)):
        return value.isoformat()
    return str(value)


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_json_default, separators=(",", ":"))


def _json_loads(value: Any, fallback: Any) -> Any:
    if value is None:
        return fallback
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="replace")
    try:
        return json.loads(str(value))
    except Exception:  # noqa: BLE001
        return fallback


def _date_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, dt_date):
        return value.isoformat()
    return _as_date10(value)


def _iso_timestamp(value: Any, *, default_tz=BJ_TZ) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=default_tz)
    return parsed.isoformat(timespec="seconds")


def _db_datetime_text(value: Any = None) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value or _now_bj().isoformat(timespec="seconds"))
    text = text.replace("T", " ")
    for marker in ("+", "Z"):
        if marker in text:
            text = text.split(marker, 1)[0]
    return text[:19]


def _month_end_text(value: Any) -> str:
    base = _date10_obj(value) or _now_bj().date()
    if base.month == 12:
        next_month = dt_date(base.year + 1, 1, 1)
    else:
        next_month = dt_date(base.year, base.month + 1, 1)
    return (next_month - timedelta(days=1)).isoformat()


def _cache_window_dates() -> tuple[str, str]:
    today = _now_bj().date()
    start = today - timedelta(days=TEMPERATURE_CACHE_LOOKBACK_DAYS)
    return start.isoformat(), today.isoformat()


def _execute_mysql_ddl_raw(conn: Any, ddl: str) -> None:
    raw_conn = getattr(conn, "_conn", None)
    if raw_conn is None:
        raise RuntimeError("raw MySQL connection unavailable")
    cur = raw_conn.cursor()
    for statement in ddl.split(";"):
        statement = statement.strip()
        if statement:
            cur.execute(statement)
    raw_conn.commit()


def _ensure_temperature_cache_tables() -> None:
    global _TEMPERATURE_CACHE_TABLES_READY
    if _TEMPERATURE_CACHE_TABLES_READY:
        return
    from core.db_config import is_mysql
    from core.db_connection import execute_schema, get_connection

    conn = get_connection()
    try:
        if is_mysql():
            _execute_mysql_ddl_raw(conn, TEMPERATURE_CACHE_MYSQL_DDL)
        else:
            execute_schema(conn, TEMPERATURE_CACHE_SQLITE_DDL)
            conn.commit()
        _TEMPERATURE_CACHE_TABLES_READY = True
    finally:
        conn.close()


def _db_fetchone(sql: str, params: Sequence[Any]) -> dict[str, Any] | None:
    from core.db_connection import get_connection

    _ensure_temperature_cache_tables()
    conn = get_connection()
    try:
        row = conn.execute(sql, tuple(params)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _db_fetchall(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
    from core.db_connection import get_connection

    _ensure_temperature_cache_tables()
    conn = get_connection()
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _db_execute(sql: str, params: Sequence[Any]) -> None:
    from core.db_connection import get_connection

    _ensure_temperature_cache_tables()
    conn = get_connection()
    try:
        conn.execute(sql, tuple(params))
        conn.commit()
    finally:
        conn.close()


def _read_temperature_snapshot(index_key: str) -> dict[str, Any] | None:
    start, end = _cache_window_dates()
    row = _db_fetchone(
        """
        SELECT index_code, `date`, temperature, zone_label, quality_grade, is_stale,
               factors, sentiment, source_as_of_map, generated_at
        FROM us_temperature_snapshots
        WHERE index_code = %s AND `date` >= %s AND `date` <= %s
        ORDER BY `date` DESC, generated_at DESC
        LIMIT 1
        """,
        (index_key, start, end),
    )
    if not row:
        return None
    response = _snapshot_response_from_row(index_key, row)
    # Older rows do not contain the Yahoo previous-close fields required to
    # reconstruct an honest daily move. Re-fetch instead of emitting null/0.
    if response.get("valid") is False:
        return None
    sentiment = response.get("sentiment") if isinstance(response.get("sentiment"), dict) else {}
    sentiment_components = (
        sentiment.get("components") if isinstance(sentiment.get("components"), list) else []
    )
    safe_asset_component = next(
        (
            item
            for item in sentiment_components
            if isinstance(item, dict) and item.get("key") == "safe_asset_preference"
        ),
        None,
    )
    if (
        not isinstance(safe_asset_component, dict)
        or safe_asset_component.get("valid") is False
        or "dev_sample" in str(safe_asset_component.get("source") or "")
    ):
        # Force one read-through refresh for rows created before the real FRED
        # safe-asset proxy replaced the development sample.
        return None
    factors = response.get("factors") if isinstance(response.get("factors"), dict) else {}
    breadth_factor = factors.get("market_breadth") if isinstance(factors.get("market_breadth"), dict) else {}
    breadth_source = str(breadth_factor.get("source") or "")
    if index_key == "NDX" and not any(marker in breadth_source for marker in ("qqq_etf", "nasdaq100_manual")):
        return None
    valuation_factor = factors.get("valuation") if isinstance(factors.get("valuation"), dict) else {}
    valuation_raw = valuation_factor.get("raw") if isinstance(valuation_factor.get("raw"), dict) else {}
    valuation_source = str(valuation_factor.get("source") or "")
    forward_pe_source = str(
        valuation_factor.get("forward_pe_source")
        or valuation_raw.get("forward_pe_source")
        or ""
    )
    if not forward_pe_source.startswith("macromicro:series:"):
        return None
    danjuan_storage = valuation_raw.get("danjuan_storage")
    if danjuan_storage not in {
        "mysql_cache",
        "api_refreshed",
        "fallback",
    }:
        return None
    if danjuan_storage != "fallback" and (
        _as_float(valuation_raw.get("pe_percentile_1y")) is None
        or _as_float(valuation_raw.get("pe_percentile_5y")) is None
        or _as_float(valuation_raw.get("pe_percentile_10y")) is None
    ):
        # Force one read-through refresh for snapshots written before
        # multi-horizon Danjuan PE percentiles were added.
        return None
    if danjuan_storage != "fallback" and (
        _as_float(valuation_raw.get("forward_pe_percentile_10y")) is None
        or valuation_factor.get("forward_pe_percentile_quality") != "B"
        or valuation_factor.get("forward_pe_percentile_source")
        != "danjuan:trailing_pe_10y_percentile_proxy_for_forward_pe"
    ):
        return None
    if index_key == "NDX":
        if not any(
            marker in valuation_source
            for marker in (
                "danjuan_funds:index_eva",
                "QQQ_etf_pe_proxy",
                "QQQ_10y_monthly_price_percentile_proxy",
            )
        ):
            return None
        if valuation_raw.get("ndx_valuation_version") != NDX_VALUATION_VERSION:
            return None
    if index_key == "SPX":
        if danjuan_storage != "fallback" and "danjuan_funds:index_eva:SP500" not in valuation_source:
            return None
        if (
            _as_float(valuation_raw.get("forward_pe")) is None
            and _as_float(valuation_raw.get("pe_percentile_10y")) is None
        ):
            return None
    date_gate = response.get("dateGate") if isinstance(response.get("dateGate"), dict) else {}
    vix_gate = date_gate.get("vix") if isinstance(date_gate.get("vix"), dict) else {}
    if vix_gate.get("passed") is False:
        return None
    sample = response.get("sample") if isinstance(response.get("sample"), dict) else {}
    if sample.get("sample_years") is None:
        return None
    return response


def _snapshot_response_from_row(index_key: str, row: dict[str, Any]) -> dict[str, Any]:
    factors = _json_loads(row.get("factors"), {})
    sentiment = _json_loads(row.get("sentiment"), {})
    source_as_of_map = _json_loads(row.get("source_as_of_map"), {})
    if not isinstance(factors, dict):
        factors = {}
    if not isinstance(sentiment, dict):
        sentiment = {}
    if not isinstance(source_as_of_map, dict):
        source_as_of_map = {}

    row_date = _date_text(row.get("date")) or _now_bj().date().isoformat()
    cfg = INDEXES[index_key]
    valuation_raw = factors.get("valuation", {}).get("raw", {}) if isinstance(factors.get("valuation"), dict) else {}
    volatility_raw = factors.get("volatility", {}).get("raw", {}) if isinstance(factors.get("volatility"), dict) else {}
    drawdown_raw = factors.get("drawdown", {}).get("raw", {}) if isinstance(factors.get("drawdown"), dict) else {}
    canonical_factors = {
        "valuation": factors.get("valuation", {}),
        "trend": factors.get("trend", {}),
        "breadth": factors.get("breadth") or factors.get("market_breadth", {}),
        "volatility": factors.get("volatility", {}),
        "drawdown": factors.get("drawdown", {}),
    }
    valuation_factor = canonical_factors["valuation"]
    if (
        index_key == "NDX"
        and isinstance(valuation_factor, dict)
        and "NDX_10y_price_percentile_proxy" in str(valuation_factor.get("source") or "")
    ):
        valuation_factor.update(
            {
                "score": None,
                "valid": False,
                "quality": "F",
                "note": "NDX 缺少真实 PE 数据，价格分位不能替代估值。该因子已禁用。",
            }
        )
    _apply_spx_forward_pe_gate(index_key, canonical_factors["valuation"])
    vix_source_as_of = _as_date10(canonical_factors["volatility"].get("sourceAsOf"))
    vix_date_passed = vix_source_as_of >= row_date
    if not vix_date_passed:
        canonical_factors["volatility"].update(
            {
                "score": None,
                "valid": False,
                "stale": True,
                "note": "VIX 数据日期与快照日期不一致，该因子已短路。",
            }
        )
    _normalize_factor_weights(canonical_factors)
    temperature = _weighted_temperature(canonical_factors)
    _add_contributions(canonical_factors)
    factors = _response_factors(index_key, canonical_factors)

    current_price = _as_float(drawdown_raw.get("current_price"))
    previous_close = _as_float(drawdown_raw.get("previous_close"))
    market_valid = (
        current_price is not None
        and previous_close is not None
        and previous_close != 0
        and drawdown_raw.get("market_change_source") in {
            "yahoo_v8_previous_close",
            "mirror_us_daily:proxy_return",
        }
    )
    daily_change = _round(current_price - previous_close) if market_valid else None
    daily_change_pct = _round(daily_change / previous_close * 100.0) if market_valid and daily_change is not None else None
    current_vix = _as_float(volatility_raw.get("vix_current"))
    data_sources = _collect_snapshot_sources(factors, sentiment)
    source = " + ".join(data_sources)
    quality_grade = _compute_quality_grade(canonical_factors)
    invalid_factors = [key for key, factor in canonical_factors.items() if factor.get("valid") is False]
    valuation_missing = canonical_factors["valuation"].get("valid") is False
    is_stale = bool(row.get("is_stale")) or not vix_date_passed or bool(invalid_factors)
    publishable = market_valid and vix_date_passed and not invalid_factors
    temperature_label = "不可发布——估值因子缺失" if valuation_missing else _zone(temperature).get("label")
    generated_at = _iso_timestamp(row.get("generated_at"))
    trend_raw = canonical_factors["trend"].get("raw")
    sample_years = _as_float(trend_raw.get("sample_years")) if isinstance(trend_raw, dict) else None

    response = {
        "index": index_key,
        "name": cfg["name"],
        "snapshot_id": f"{index_key.lower()}-{row_date}-{METHOD_VERSION.lower()}",
        "method_version": METHOD_VERSION,
        "methodVersion": METHOD_VERSION,
        "source": source,
        "qualityGrade": quality_grade,
        "valid": market_valid,
        "publishable": publishable,
        "temperature": temperature,
        "temperature_label": temperature_label,
        "temperature_detail": {
            "score": f"{temperature:.1f}",
            "display": round(temperature),
            "band": _zone(temperature).get("key"),
        },
        "zone": _zone(temperature),
        "formula_disclosure": FORMULA_DISCLOSURE,
        "factors": factors,
        "level": drawdown_raw.get("current_price"),
        "daily_change": daily_change,
        "daily_change_pct": daily_change_pct,
        "spx_change": daily_change if index_key == "SPX" else None,
        "spx_change_pct": daily_change_pct if index_key == "SPX" else None,
        "ndx_change": daily_change if index_key == "NDX" else None,
        "ndx_change_pct": daily_change_pct if index_key == "NDX" else None,
        "valuation": {
            "pe_ttm": valuation_raw.get("pe_ttm"),
            "forward_pe": valuation_raw.get("forward_pe"),
            "source": valuation_raw.get("source"),
        },
        "percentiles": {
            "1y": valuation_raw.get("pe_ttm_percentiles", {}).get("1y"),
            "5y": valuation_raw.get("pe_ttm_percentiles", {}).get("5y"),
            "10y": valuation_raw.get("pe_ttm_percentiles", {}).get("10y"),
            "forward_pe_10y": valuation_raw.get("forward_pe_percentile_10y"),
        },
        "vix": {
            "value": _round(current_vix),
            "change": None,
            "change_pct": None,
            "band": _vix_band(current_vix) if current_vix is not None else None,
            "date": vix_source_as_of,
            "description": "VIX反映S&P 500期权隐含的未来约30天波动预期，不等于涨跌方向预测。",
        },
        "sentiment": sentiment,
        "date": row_date,
        "generated_at": generated_at,
        "generatedAt": generated_at,
        "validated_at": None,
        "validatedAt": None,
        "validation": {"status": "NOT_VALIDATED", "note": ""},
        "validationStatus": "NOT_VALIDATED",
        "retrievalMode": "db_cache",
        "cacheAsOf": generated_at,
        "data_sources": data_sources,
        "sourceAsOfMap": source_as_of_map,
        "dateGate": {
            "vix": {
                "actual": vix_source_as_of,
                "expected": row_date,
                "passed": vix_date_passed,
            }
        },
        "quality_grade": quality_grade,
        "is_stale": is_stale,
        "isStale": is_stale,
        "sample": {
            "history_rows": None,
            "sample_years": sample_years,
            "vix_history_rows": volatility_raw.get("sample_count"),
        },
        "_from_db": True,
        "_cached": True,
    }
    return response


def _write_temperature_snapshot(response: dict[str, Any]) -> None:
    index_key = str(response.get("index") or "").upper()
    if index_key not in INDEXES or response.get("valid") is False:
        return
    snapshot_date = _as_date10(response.get("date")) or _now_bj().date().isoformat()
    zone = response.get("zone") if isinstance(response.get("zone"), dict) else {}
    _db_execute(
        """
        INSERT INTO us_temperature_snapshots (
            index_code, `date`, temperature, zone_label, quality_grade, is_stale,
            factors, sentiment, source_as_of_map, generated_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT(index_code, `date`) DO UPDATE SET
            temperature = excluded.temperature,
            zone_label = excluded.zone_label,
            quality_grade = excluded.quality_grade,
            is_stale = excluded.is_stale,
            factors = excluded.factors,
            sentiment = excluded.sentiment,
            source_as_of_map = excluded.source_as_of_map,
            generated_at = excluded.generated_at
        """,
        (
            index_key,
            snapshot_date,
            _as_float(response.get("temperature")) or 0.0,
            zone.get("label") or "",
            response.get("quality_grade") or response.get("qualityGrade") or SNAPSHOT_QUALITY_GRADE,
            1 if response.get("is_stale") or response.get("isStale") else 0,
            _json_dumps(response.get("factors") or {}),
            _json_dumps(response.get("sentiment") or {}),
            _json_dumps(response.get("sourceAsOfMap") or {}),
            _db_datetime_text(response.get("generated_at")),
        ),
    )


def _read_breadth_snapshot(index_key: str) -> dict[str, Any] | None:
    start, end = _cache_window_dates()
    return _db_fetchone(
        """
        SELECT index_code, `date`, breadth_score, sample_size, target_size,
               coverage_pct, source, quality, generated_at
        FROM us_breadth_snapshots
        WHERE index_code = %s AND `date` >= %s AND `date` <= %s
        ORDER BY `date` DESC, generated_at DESC
        LIMIT 1
        """,
        (index_key, start, end),
    )


def _breadth_payload_from_row(row: dict[str, Any]) -> dict[str, Any]:
    index_key = str(row.get("index_code") or "SPX").upper()
    score = _as_float(row.get("breadth_score")) or 0.0
    sample_size = int(_as_float(row.get("sample_size")) or 0)
    target_size = int(_as_float(row.get("target_size")) or BREADTH_TARGET_SIZES.get(index_key, 100))
    is_ndx = index_key == "NDX"
    return {
        "success": True,
        "index": index_key,
        "date": _date_text(row.get("date")),
        "breadth": _round(score / 100.0, 4),
        "above_200dma_pct": _round(score),
        "above_count": None,
        "sample_count": sample_size,
        "universe_count": target_size,
        "total_holdings": target_size,
        "source": row.get("source"),
        "quality": row.get("quality") or "A-",
        "method": (
            "QQQ holdings + Yahoo 1y daily closes; cached MA200 breadth"
            if is_ndx
            else "SPY official holdings + Yahoo 1y daily closes; cached top-weight MA200 breadth"
        ),
        "note": "Loaded from us_breadth_snapshots.",
        "_from_db": True,
        "_cached": True,
    }


def _write_breadth_snapshot(index_key: str, payload: dict[str, Any]) -> None:
    if not payload.get("success"):
        return
    snapshot_date = _as_date10(payload.get("date")) or _now_bj().date().isoformat()
    sample_size = int(_as_float(payload.get("sample_count")) or 0)
    target_size = BREADTH_TARGET_SIZES[index_key]
    coverage_pct = _round(sample_size / target_size * 100.0, 1) if target_size else 0.0
    score = _as_float(payload.get("above_200dma_pct"))
    if score is None:
        breadth = _as_float(payload.get("breadth"))
        score = breadth * 100.0 if breadth is not None else None
    if score is None:
        return
    _db_execute(
        """
        INSERT INTO us_breadth_snapshots (
            index_code, `date`, breadth_score, sample_size, target_size,
            coverage_pct, source, quality, generated_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT(index_code, `date`) DO UPDATE SET
            breadth_score = excluded.breadth_score,
            sample_size = excluded.sample_size,
            target_size = excluded.target_size,
            coverage_pct = excluded.coverage_pct,
            source = excluded.source,
            quality = excluded.quality,
            generated_at = excluded.generated_at
        """,
        (
            index_key,
            snapshot_date,
            _round(score, 1),
            sample_size,
            target_size,
            coverage_pct or 0.0,
            str(
                payload.get("source")
                or (
                    "qqq_etf+yahoo_finance:holding_ma200"
                    if index_key == "NDX"
                    else "spy_etf+yahoo_finance:top_weight_ma200"
                )
            )[:100],
            payload.get("quality") or "A-",
            _db_datetime_text(),
        ),
    )


async def _get_breadth_factor_read_through(
    index_key: str,
    *,
    limit: int,
    ttl_sec: int = SPY_BREADTH_TTL_SEC,
) -> dict[str, Any]:
    default_limit = BREADTH_TOP_N_NDX if index_key == "NDX" else BREADTH_TOP_N_SPX
    if limit == default_limit:
        cached = _read_breadth_snapshot(index_key)
        if cached:
            _breadth_log(
                f"{index_key} breadth cache hit date={_date_text(cached.get('date'))} "
                f"score={cached.get('breadth_score')}"
            )
            return _breadth_payload_from_row(cached)
        _breadth_log(f"{index_key} breadth cache miss; incremental refresh")
    if index_key == "NDX":
        payload = await _fetch_qqq_breadth_factor_cached(limit=limit, ttl_sec=ttl_sec)
    else:
        payload = await _fetch_spy_breadth_factor_cached(limit=limit, ttl_sec=ttl_sec)
    if limit == default_limit and payload.get("success"):
        _write_breadth_snapshot(index_key, payload)
    return payload


def _read_pe_percentile(as_of_month: str) -> dict[str, Any] | None:
    return _db_fetchone(
        """
        SELECT as_of_month, pe_value, percentile_10y, eps_value, source, generated_at
        FROM us_pe_percentile
        WHERE as_of_month = %s
        LIMIT 1
        """,
        (as_of_month,),
    )


def _write_pe_percentile(as_of_month: str, pe_value: float, percentile_10y: float, eps_value: float | None, source: str) -> None:
    _db_execute(
        """
        INSERT INTO us_pe_percentile (
            as_of_month, pe_value, percentile_10y, eps_value, source, generated_at
        ) VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT(as_of_month) DO UPDATE SET
            pe_value = excluded.pe_value,
            percentile_10y = excluded.percentile_10y,
            eps_value = excluded.eps_value,
            source = excluded.source,
            generated_at = excluded.generated_at
        """,
        (
            as_of_month,
            _round(pe_value, 2),
            _round(percentile_10y, 1),
            _round(eps_value, 2),
            source[:100],
            _db_datetime_text(),
        ),
    )


def _danjuan_cache_fetched_at(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        fetched_at = value
    else:
        text = str(value or "").strip().replace("T", " ")
        if not text:
            return None
        try:
            fetched_at = datetime.fromisoformat(text)
        except ValueError:
            return None
    if fetched_at.tzinfo is not None:
        fetched_at = fetched_at.astimezone(BJ_TZ).replace(tzinfo=None)
    return fetched_at


def _danjuan_cache_is_fresh(row: dict[str, Any]) -> bool:
    fetched_at = _danjuan_cache_fetched_at(row.get("fetched_at"))
    if fetched_at is None:
        return False
    return _now_bj().replace(tzinfo=None) - fetched_at <= timedelta(days=DANJUAN_PE_TTL_DAYS)


def _read_danjuan_valuation(index_code: str) -> dict[str, Any] | None:
    return _db_fetchone(
        """
        SELECT index_code, pe_ttm, pe_percentile, pe_median, pe_opportunity,
               pe_danger, pe_history, fetched_at
        FROM index_valuation_danjuan
        WHERE index_code = %s
        LIMIT 1
        """,
        (index_code,),
    )


def _write_danjuan_valuation(payload: dict[str, Any]) -> None:
    _db_execute(
        """
        INSERT INTO index_valuation_danjuan (
            index_code, pe_ttm, pe_percentile, pe_median, pe_opportunity,
            pe_danger, pe_history, fetched_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT(index_code) DO UPDATE SET
            pe_ttm = excluded.pe_ttm,
            pe_percentile = excluded.pe_percentile,
            pe_median = excluded.pe_median,
            pe_opportunity = excluded.pe_opportunity,
            pe_danger = excluded.pe_danger,
            pe_history = excluded.pe_history,
            fetched_at = excluded.fetched_at
        """,
        (
            payload["index_code"],
            _round(payload.get("trailing_pe"), 2),
            _round(payload.get("pe_percentile_10y"), 1),
            _round(payload.get("pe_median"), 2),
            _round(payload.get("pe_opportunity"), 2),
            _round(payload.get("pe_danger"), 2),
            _json_dumps(payload.get("pe_history") or []),
            _db_datetime_text(),
        ),
    )


def _danjuan_payload_from_db_row(row: dict[str, Any]) -> dict[str, Any]:
    code = str(row.get("index_code") or "").upper()
    pe_history = _json_loads(row.get("pe_history"), [])
    if not isinstance(pe_history, list):
        pe_history = []
    monthly_history = _danjuan_month_end_pe_history(pe_history)
    pe_ttm = _as_float(row.get("pe_ttm"))
    pe_percentile_10y = _as_float(row.get("pe_percentile"))
    pe_percentiles = _danjuan_multi_horizon_pe_percentiles(
        pe_ttm,
        pe_history,
        pe_percentile_10y=pe_percentile_10y,
    )
    fetched_at = _danjuan_cache_fetched_at(row.get("fetched_at"))
    source = f"danjuan_funds:index_eva:{code}:mysql_cache"
    return {
        "success": True,
        "pe_success": True,
        "proxy_success": False,
        "provider": "danjuan_funds",
        "valuation_kind": "pe_ttm_10y_percentile",
        "index_code": code,
        "trailing_pe": pe_ttm,
        "forward_pe": None,
        "pe_percentile_1y": pe_percentiles["values"]["1y"],
        "pe_percentile_5y": pe_percentiles["values"]["5y"],
        "pe_percentile_10y": pe_percentiles["values"]["10y"],
        "pe_percentile_sources": pe_percentiles["sources"],
        "pe_percentile_sample_counts": pe_percentiles["sample_counts"],
        "pe_percentile_proxy_periods": pe_percentiles["proxy_periods"],
        "pe_median": _as_float(row.get("pe_median")),
        "pe_opportunity": _as_float(row.get("pe_opportunity")),
        "pe_danger": _as_float(row.get("pe_danger")),
        "pe_history": pe_history,
        "pe_history_monthly": monthly_history,
        "pe_history_raw_sample_count": len(pe_history),
        "pe_history_monthly_sample_count": len(monthly_history),
        "pe_history_start_date": monthly_history[0]["date"] if monthly_history else None,
        "pe_history_end_date": monthly_history[-1]["date"] if monthly_history else None,
        "source": source,
        "actual_source": source,
        "sourceAsOf": monthly_history[-1]["date"] if monthly_history else _date_text(fetched_at),
        "source_url": f"{DANJUAN_VALUATION_PAGE_URL}/{code}",
        "detail_api_url": f"{DANJUAN_INDEX_EVA_DETAIL_URL}/{code}",
        "history_api_url": f"{DANJUAN_INDEX_EVA_PE_HISTORY_URL}/{code}?day=all",
        "trailing_pe_fallback": False,
        "trailing_pe_quality": "B+",
        "generated_at": fetched_at.isoformat(timespec="seconds") if fetched_at else None,
        "danjuan_storage": "mysql_cache",
        "_db_cached": True,
        "_route_cached": True,
    }


def _valuation_factor_from_pe_row(
    row: dict[str, Any],
    source_as_of: str | None = None,
    stale: bool = False,
) -> dict[str, Any]:
    pe_value = _as_float(row.get("pe_value"))
    pct_10y = _as_float(row.get("percentile_10y"))
    eps_value = _as_float(row.get("eps_value"))
    as_of_month = _date_text(row.get("as_of_month"))
    source = str(row.get("source") or "multpl+yahoo")
    return {
        "score": _clamp_score(pct_10y),
        "weight": WEIGHTS["valuation"],
        "valid": pe_value is not None and pct_10y is not None,
        "quality": "B+",
        "source": source,
        "sourceAsOf": source_as_of or as_of_month,
        "stale": stale,
        "label": "估值",
        "raw": {
            "pe_ttm": _round(pe_value),
            "forward_pe": None,
            "pe_ttm_percentiles": {"1y": None, "5y": None, "10y": _round(pct_10y)},
            "forward_pe_percentile_10y": None,
            "eps_ttm": _round(eps_value),
            "eps_source_as_of": as_of_month,
            "price_source_as_of": source_as_of,
            "sample_counts": {},
            "source": source,
            "source_url": SP500_TTM_EPS_SOURCE_URL,
            "method": "S&P 500 TTM PE percentile loaded from us_pe_percentile monthly cache",
        },
        "note": "估值越高越热；本项来自月级预计算缓存。",
    }


def _read_vix_percentile(source_as_of: str | None = None) -> dict[str, Any] | None:
    target = _as_date10(source_as_of)
    if target:
        row = _db_fetchone(
            """
            SELECT `date`, vix_value, percentile_5y, source, generated_at
            FROM us_vix_percentile
            WHERE `date` = %s
            LIMIT 1
            """,
            (target,),
        )
        if row:
            return row
        return None
    start, end = _cache_window_dates()
    return _db_fetchone(
        """
        SELECT `date`, vix_value, percentile_5y, source, generated_at
        FROM us_vix_percentile
        WHERE `date` >= %s AND `date` <= %s
        ORDER BY `date` DESC, generated_at DESC
        LIMIT 1
        """,
        (start, end),
    )


def _write_vix_percentile(snapshot_date: str, vix_value: float, percentile_5y: float, source: str) -> None:
    _db_execute(
        """
        INSERT INTO us_vix_percentile (`date`, vix_value, percentile_5y, source, generated_at)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT(`date`) DO UPDATE SET
            vix_value = excluded.vix_value,
            percentile_5y = excluded.percentile_5y,
            source = excluded.source,
            generated_at = excluded.generated_at
        """,
        (
            snapshot_date,
            _round(vix_value, 2),
            _round(percentile_5y, 1),
            source[:100],
            _db_datetime_text(),
        ),
    )


def _volatility_factor_from_vix_row(row: dict[str, Any], stale: bool = False) -> dict[str, Any]:
    current_vix = _as_float(row.get("vix_value"))
    vix_percentile = _as_float(row.get("percentile_5y"))
    score = 100.0 - vix_percentile if vix_percentile is not None else None
    source = str(row.get("source") or "fred+yahoo")
    return {
        "score": _clamp_score(score),
        "weight": WEIGHTS["volatility"],
        "valid": current_vix is not None and vix_percentile is not None,
        "quality": "A",
        "source": source,
        "sourceAsOf": _date_text(row.get("date")),
        "stale": stale,
        "label": "波动",
        "raw": {
            "vix_current": _round(current_vix),
            "vix_percentile_5y": _round(vix_percentile),
            "sample_count": None,
            "source": source,
            "method": "100 - VIX过去5年分位；percentile loaded from us_vix_percentile daily cache",
        },
        "note": "隐含波动越低，风险偏好越热；本项来自日级预计算缓存。",
    }


async def _fetch_yahoo_cached(
    symbol: str,
    *,
    range_value: str,
    interval: str = "1d",
    ttl_sec: int,
    timeout: float = 8.0,
) -> dict[str, Any]:
    cache = _HISTORY_CACHE if range_value != "1d" else _SNAPSHOT_CACHE
    key = f"{symbol}|{range_value}|{interval}"
    cached = _cache_get(cache, key, ttl_sec)
    if cached is not None:
        cached["_route_cached"] = True
        return cached

    payload = await fetch_quote(
        symbol,
        range=range_value,
        interval=interval,
        market="US",
        timeout=timeout,
    )
    # 上游失败时 yahoo client 会带 success=True 交回过期 yahoo_cdn。
    # 不能把这份过期行情再放进路由缓存，否则温度任务会把它当成新快照。
    if payload.get("success") and not _payload_is_stale(payload):
        _cache_put(cache, key, payload)
    payload["_route_cached"] = False
    return payload


async def _fetch_credit_spreads_cached(
    *,
    limit: int = 1260,
    ttl_sec: int = CREDIT_SPREAD_TTL_SEC,
    timeout: float = 8.0,
) -> dict[str, Any]:
    key = f"fred_credit_spreads:{limit}"
    cached = _cache_get(_CREDIT_SPREAD_CACHE, key, ttl_sec)
    if cached is not None:
        cached["_route_cached"] = True
        return cached

    payload = await fetch_credit_spreads(limit=limit, timeout=timeout)
    if payload.get("success"):
        _cache_put(_CREDIT_SPREAD_CACHE, key, payload)
    payload["_route_cached"] = False
    return payload


async def _fetch_vix_fred_cached(
    *,
    limit: int = 1260,
    ttl_sec: int = VIX_FRED_TTL_SEC,
    timeout: float = 8.0,
) -> dict[str, Any]:
    key = f"fred_vix:{limit}"
    cached = _cache_get(_VIX_FRED_CACHE, key, ttl_sec)
    if cached is not None:
        cached["_route_cached"] = True
        return cached

    payload = await fetch_fred_series_observations(
        VIX_FRED_SERIES_ID,
        limit=limit,
        timeout=timeout,
        allow_csv_fallback=True,
    )
    if not payload.get("success"):
        payload["_route_cached"] = False
        return payload

    observations = payload.get("observations") if isinstance(payload.get("observations"), list) else []
    history = []
    for row in observations:
        if not isinstance(row, dict):
            continue
        value = _as_float(row.get("value"))
        date_text = _as_date10(row.get("date"))
        if value is not None and value > 0 and date_text:
            history.append({"date": date_text, "open": value, "high": value, "low": value, "close": value, "volume": None})
    history.sort(key=lambda item: item["date"])
    if not history:
        return {
            "success": False,
            "source": payload.get("source") or "fred",
            "series_id": VIX_FRED_SERIES_ID,
            "error": "vix_fred_no_valid_observations",
            "_route_cached": False,
        }

    latest = history[-1]
    previous = history[-2] if len(history) >= 2 else None
    source = str(payload.get("source") or "fred_graph_csv")
    out = {
        "success": True,
        "symbol": VIX_FRED_SERIES_ID,
        "source": f"{source}:{VIX_FRED_SERIES_ID}",
        "price": latest["close"],
        "previous_close": previous.get("close") if isinstance(previous, dict) else None,
        "prev_close": previous.get("close") if isinstance(previous, dict) else None,
        "history": history,
        "sourceAsOf": latest["date"],
        "quality": "A-",
        "generated_at": payload.get("generated_at"),
        "raw": {
            "series_id": VIX_FRED_SERIES_ID,
            "source": source,
            "count": len(history),
        },
    }
    _cache_put(_VIX_FRED_CACHE, key, out)
    out["_route_cached"] = False
    return out


async def _fetch_safe_asset_fred_cached(
    *,
    limit: int = 1260,
    ttl_sec: int = SAFE_ASSET_FRED_TTL_SEC,
    timeout: float = 8.0,
) -> dict[str, Any]:
    key = f"fred_safe_asset:{limit}"
    cached = _cache_get(_SAFE_ASSET_FRED_CACHE, key, ttl_sec)
    if cached is not None:
        cached["_route_cached"] = True
        return cached

    series_keys = tuple(SAFE_ASSET_FRED_SERIES)
    results = await asyncio.gather(
        *(
            fetch_fred_series_observations(
                SAFE_ASSET_FRED_SERIES[series_key],
                limit=limit,
                timeout=timeout,
                allow_csv_fallback=True,
            )
            for series_key in series_keys
        ),
        return_exceptions=True,
    )
    series: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for series_key, result in zip(series_keys, results):
        if isinstance(result, Exception):
            error = f"{type(result).__name__}: {str(result)[:180]}"
            series[series_key] = {"success": False, "error": error}
            errors[series_key] = error
            continue
        series[series_key] = result
        if not result.get("success"):
            errors[series_key] = str(result.get("error") or "unknown")

    successful = [
        series_key
        for series_key, payload in series.items()
        if isinstance(payload, dict) and payload.get("success")
    ]
    payload = {
        "success": bool(successful),
        "series": series,
        "successful_series": successful,
        "errors": errors,
        "_route_cached": False,
    }
    if successful:
        _cache_put(_SAFE_ASSET_FRED_CACHE, key, payload)
    return payload


async def _fetch_pcr_cached(
    *,
    ttl_sec: int = PCR_TTL_SEC,
) -> dict[str, Any]:
    key = "cboe_pcr:latest"
    cached = _cache_get(_PCR_CACHE, key, ttl_sec)
    if cached is not None:
        cached["_route_cached"] = True
        return cached

    payload = await fetch_latest_pcr()
    if payload.get("success"):
        _cache_put(_PCR_CACHE, key, payload)
    payload["_route_cached"] = False
    return payload


def _ma200_width_details(
    spy_holdings: dict[str, Any],
    ma200_data: dict[str, dict[str, Any]],
) -> tuple[int, int]:
    stocks = spy_holdings.get("stocks")
    if not isinstance(stocks, list):
        return 0, 0
    available = 0
    above = 0
    for stock in stocks:
        if not isinstance(stock, dict):
            continue
        ticker = str(stock.get("ticker") or "").upper()
        row = ma200_data.get(ticker)
        if not isinstance(row, dict):
            continue
        current_price = _as_float(row.get("current_price"))
        ma200 = _as_float(row.get("ma200"))
        if current_price is None or ma200 is None or ma200 <= 0:
            continue
        available += 1
        if current_price > ma200:
            above += 1
    return available, above


def _normalized_holdings_header(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


async def _fetch_spy_forward_pe_cached(
    *,
    source_as_of: str | None,
    ttl_sec: int = 6 * 60 * 60,
) -> dict[str, Any]:
    key = "spy_forward_pe_fy1"
    cached = _cache_get(_SPY_FORWARD_PE_CACHE, key, ttl_sec)
    if cached is not None:
        cached["_route_cached"] = True
        return cached
    try:
        import httpx

        headers = {"User-Agent": "Mozilla/5.0", "Accept": "text/html,*/*"}
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=15.0) as client:
            response = await client.get(SPY_PRODUCT_PAGE_URL)
            response.raise_for_status()
        match = re.search(
            r"Price/Earnings Ratio FY1.*?</th>\s*<td[^>]*class=[\"']data[\"'][^>]*>\s*([0-9]+(?:\.[0-9]+)?)",
            response.text,
            flags=re.I | re.S,
        )
        forward_pe = _as_float(match.group(1)) if match else None
        if forward_pe is None or forward_pe <= 0:
            raise ValueError("SPY Price/Earnings Ratio FY1 not found")
        payload = {
            "success": True,
            "forward_pe": forward_pe,
            "source": "spy_etf:ssga_forward_pe_fy1",
            "sourceAsOf": _as_date10(source_as_of),
            "source_url": SPY_PRODUCT_PAGE_URL,
            "generated_at": _now_bj().isoformat(timespec="seconds"),
        }
        _cache_put(_SPY_FORWARD_PE_CACHE, key, payload)
        payload["_route_cached"] = False
        return payload
    except Exception as exc:  # noqa: BLE001
        return {
            "success": False,
            "forward_pe": None,
            "source": "spy_etf:ssga_forward_pe_fy1",
            "sourceAsOf": None,
            "source_url": SPY_PRODUCT_PAGE_URL,
            "error": f"{type(exc).__name__}: {str(exc)[:180]}",
            "_route_cached": False,
        }


def _qqq_pe_from_quote(payload: Any) -> tuple[float | None, float | None]:
    if not isinstance(payload, dict):
        return None, None
    meta = payload.get("_raw_meta") if isinstance(payload.get("_raw_meta"), dict) else {}
    trailing_pe = _as_float(payload.get("trailing_pe") or payload.get("trailingPE"))
    forward_pe = _as_float(payload.get("forward_pe") or payload.get("forwardPE"))
    if trailing_pe is None:
        trailing_pe = _as_float(meta.get("trailingPE") or meta.get("trailing_pe"))
    if forward_pe is None:
        forward_pe = _as_float(meta.get("forwardPE") or meta.get("forward_pe"))
    return (
        trailing_pe if trailing_pe is not None and trailing_pe > 0 else None,
        forward_pe if forward_pe is not None and forward_pe > 0 else None,
    )


def _qqq_pe_from_state_street_html(text: str) -> tuple[float | None, float | None]:
    def _first(patterns: Sequence[str]) -> float | None:
        for pattern in patterns:
            match = re.search(pattern, text, flags=re.I | re.S)
            value = _as_float(match.group(1)) if match else None
            if value is not None and value > 0:
                return value
        return None

    trailing_pe = _first(
        (
            r'["\']trailingPE["\']\s*:\s*["\']?([0-9]+(?:\.[0-9]+)?)',
            r"Price/Earnings Ratio(?:\s+TTM)?.*?</th>\s*<td[^>]*>\s*([0-9]+(?:\.[0-9]+)?)",
            r"(?:P/E|PE) Ratio(?:\s+TTM)?[^0-9]{0,80}([0-9]+(?:\.[0-9]+)?)",
        )
    )
    forward_pe = _first(
        (
            r'["\']forwardPE["\']\s*:\s*["\']?([0-9]+(?:\.[0-9]+)?)',
            r"Price/Earnings Ratio FY1.*?</th>\s*<td[^>]*>\s*([0-9]+(?:\.[0-9]+)?)",
            r"Forward (?:P/E|PE)[^0-9]{0,80}([0-9]+(?:\.[0-9]+)?)",
        )
    )
    return trailing_pe, forward_pe


async def _fetch_qqq_yahoo_summary_pe() -> tuple[float | None, float | None]:
    import httpx

    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json,*/*"}
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=12.0) as client:
        crumb = None
        try:
            await client.get("https://fc.yahoo.com")
            crumb_response = await client.get("https://query1.finance.yahoo.com/v1/test/getcrumb")
            if crumb_response.is_success:
                crumb = crumb_response.text.strip() or None
        except Exception:  # noqa: BLE001
            crumb = None

        params = {"modules": "summaryDetail,defaultKeyStatistics"}
        if crumb:
            params["crumb"] = crumb
        errors: list[str] = []
        response = None
        for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
            try:
                candidate = await client.get(
                    f"https://{host}/v10/finance/quoteSummary/QQQ",
                    params=params,
                )
                candidate.raise_for_status()
                response = candidate
                break
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{host}={type(exc).__name__}:{str(exc)[:100]}")
        if response is None:
            raise RuntimeError("Yahoo quoteSummary unavailable; " + "; ".join(errors))
    quote_summary = response.json().get("quoteSummary") or {}
    results = quote_summary.get("result") if isinstance(quote_summary, dict) else None
    result = results[0] if isinstance(results, list) and results and isinstance(results[0], dict) else {}
    summary = result.get("summaryDetail") if isinstance(result.get("summaryDetail"), dict) else {}
    statistics = (
        result.get("defaultKeyStatistics")
        if isinstance(result.get("defaultKeyStatistics"), dict)
        else {}
    )

    def _raw_number(value: Any) -> float | None:
        if isinstance(value, dict):
            value = value.get("raw")
        numeric = _as_float(value)
        return numeric if numeric is not None and numeric > 0 else None

    trailing_pe = _raw_number(summary.get("trailingPE")) or _raw_number(statistics.get("trailingPE"))
    forward_pe = _raw_number(summary.get("forwardPE")) or _raw_number(statistics.get("forwardPE"))
    return trailing_pe, forward_pe


async def _fetch_qqq_nasdaq_price_percentile_10y(
    *,
    source_as_of: str | None,
) -> dict[str, Any]:
    import httpx

    end_date = _date10_obj(source_as_of) or _now_bj().date()
    start_date = end_date - timedelta(days=366 * 10)
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
    }
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=20.0) as client:
        response = await client.get(
            QQQ_NASDAQ_HISTORY_URL,
            params={
                "assetclass": "etf",
                "fromdate": start_date.isoformat(),
                "todate": end_date.isoformat(),
                "limit": 5000,
            },
        )
        response.raise_for_status()
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    table = data.get("tradesTable") if isinstance(data, dict) else None
    rows = table.get("rows") if isinstance(table, dict) else None
    if not isinstance(rows, list):
        status = payload.get("status") if isinstance(payload, dict) else None
        raise ValueError(f"Nasdaq QQQ history rows missing; status={str(status)[:180]}")

    monthly: dict[str, tuple[dt_date, float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            row_date = datetime.strptime(str(row.get("date") or ""), "%m/%d/%Y").date()
        except ValueError:
            continue
        close_text = str(row.get("close") or "").replace("$", "").replace(",", "")
        close = _as_float(close_text)
        if close is None or close <= 0:
            continue
        month = row_date.strftime("%Y-%m")
        previous = monthly.get(month)
        if previous is None or row_date > previous[0]:
            monthly[month] = (row_date, close)

    ordered = sorted(monthly.values(), key=lambda item: item[0])
    if len(ordered) < 100:
        raise ValueError(f"Nasdaq QQQ 10y monthly history too short: {len(ordered)}")
    current_date, current_price = ordered[-1]
    prices = [price for _, price in ordered]
    percentile = _percentile_rank(current_price, prices)

    def _quantile(fraction: float) -> float:
        sorted_prices = sorted(prices)
        position = (len(sorted_prices) - 1) * fraction
        lower = math.floor(position)
        upper = math.ceil(position)
        if lower == upper:
            return sorted_prices[lower]
        weight = position - lower
        return sorted_prices[lower] * (1.0 - weight) + sorted_prices[upper] * weight

    return {
        "success": True,
        "price_percentile_10y": percentile,
        "price_p25_10y": _quantile(0.25),
        "price_median_10y": _quantile(0.50),
        "price_p75_10y": _quantile(0.75),
        "sample_count": len(prices),
        "sample_start_date": ordered[0][0].isoformat(),
        "sample_end_date": current_date.isoformat(),
        "current_price": current_price,
        "source": "nasdaq_api:QQQ_10y_monthly_price_percentile_proxy",
        "sourceAsOf": current_date.isoformat(),
        "source_url": str(response.url),
    }


def _danjuan_date_from_timestamp(value: Any) -> str | None:
    timestamp_ms = _as_float(value)
    if timestamp_ms is None or timestamp_ms <= 0:
        return None
    try:
        return datetime.fromtimestamp(timestamp_ms / 1000.0, tz=BJ_TZ).date().isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def _danjuan_weekly_pe_history(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    history: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        timestamp_ms = _as_float(row.get("ts"))
        pe = _as_float(row.get("pe"))
        date_text = _danjuan_date_from_timestamp(timestamp_ms)
        if timestamp_ms is None or pe is None or pe <= 0 or not date_text:
            continue
        history.append({"ts": int(timestamp_ms), "date": date_text, "pe": _round(pe, 4)})
    history.sort(key=lambda item: item["ts"])
    return history


def _danjuan_month_end_pe_history(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    monthly: dict[str, tuple[float, str, float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        timestamp_ms = _as_float(row.get("ts"))
        pe = _as_float(row.get("pe"))
        date_text = _danjuan_date_from_timestamp(timestamp_ms)
        if timestamp_ms is None or pe is None or pe <= 0 or not date_text:
            continue
        month = date_text[:7]
        previous = monthly.get(month)
        if previous is None or timestamp_ms > previous[0]:
            monthly[month] = (timestamp_ms, date_text, pe)
    return [
        {"date": date_text, "pe": _round(pe, 4)}
        for _, date_text, pe in sorted(monthly.values(), key=lambda item: item[0])
    ]


def _danjuan_normalize_percentile(value: Any) -> float | None:
    percentile = _as_float(value)
    if percentile is None:
        return None
    if 0.0 <= percentile <= 1.0:
        percentile *= 100.0
    if not 0.0 <= percentile <= 100.0:
        return None
    return percentile


def _danjuan_detail_pe_percentile(detail: Any, years: int) -> tuple[float | None, str | None]:
    if not isinstance(detail, dict):
        return None, None
    candidate_keys = (
        f"pe_percentile_{years}y",
        f"pe_percentile_{years}yr",
        f"pe_percentile_{years}_year",
        f"pe_percentile_{years}",
        f"pe_{years}y_percentile",
        f"pe_pct_{years}y",
    )
    for key in candidate_keys:
        percentile = _danjuan_normalize_percentile(detail.get(key))
        if percentile is not None:
            return percentile, f"danjuan_detail:{key}"
    return None, None


def _danjuan_years_before(value: dt_date, years: int) -> dt_date:
    try:
        return value.replace(year=value.year - years)
    except ValueError:
        return value.replace(year=value.year - years, month=2, day=28)


def _danjuan_history_pe_percentile(
    current_pe: float | None,
    rows: Any,
    years: int,
) -> tuple[float | None, int]:
    if current_pe is None or current_pe <= 0:
        return None, 0
    history = _danjuan_weekly_pe_history(rows)
    dated_history: list[tuple[dt_date, float]] = []
    for row in history:
        row_date = _date10_obj(row.get("date"))
        pe = _as_float(row.get("pe"))
        if row_date is not None and pe is not None and pe > 0:
            dated_history.append((row_date, pe))
    if not dated_history:
        return None, 0

    end_date = dated_history[-1][0]
    cutoff = _danjuan_years_before(end_date, years)
    window = [(row_date, pe) for row_date, pe in dated_history if cutoff <= row_date <= end_date]
    if not window:
        return None, 0

    # The upstream series is normally weekly. Requiring roughly monthly density
    # plus 90% calendar coverage also keeps cached/downsampled histories usable.
    minimum_samples = years * 10
    minimum_coverage_days = int((end_date - cutoff).days * 0.9)
    coverage_days = (end_date - window[0][0]).days
    if len(window) < minimum_samples or coverage_days < minimum_coverage_days:
        return None, len(window)
    return _percentile_rank(current_pe, [pe for _, pe in window]), len(window)


def _danjuan_multi_horizon_pe_percentiles(
    current_pe: float | None,
    pe_history: Any,
    *,
    pe_percentile_10y: Any,
    detail: Any = None,
) -> dict[str, Any]:
    percentile_10y = _danjuan_normalize_percentile(pe_percentile_10y)
    values: dict[str, float | None] = {"1y": None, "5y": None, "10y": percentile_10y}
    sources: dict[str, str | None] = {
        "1y": None,
        "5y": None,
        "10y": "danjuan_detail:pe_percentile" if isinstance(detail, dict) else "danjuan_cache:pe_percentile",
    }
    sample_counts: dict[str, int | None] = {"1y": None, "5y": None, "10y": None}
    proxy_periods: list[str] = []

    for label, years in (("1y", 1), ("5y", 5)):
        direct_value, direct_source = _danjuan_detail_pe_percentile(detail, years)
        history_value, sample_count = _danjuan_history_pe_percentile(current_pe, pe_history, years)
        sample_counts[label] = sample_count
        if direct_value is not None:
            values[label] = direct_value
            sources[label] = direct_source
        elif history_value is not None:
            values[label] = history_value
            sources[label] = f"computed_from_danjuan_pe_history:{label}"
        elif percentile_10y is not None:
            values[label] = percentile_10y
            sources[label] = "proxy_from_danjuan_10y_percentile"
            proxy_periods.append(label)

    return {
        "values": values,
        "sources": sources,
        "sample_counts": sample_counts,
        "proxy_periods": proxy_periods,
    }


def _danjuan_horizontal_line(lines: Any, line_type: int) -> float | None:
    if not isinstance(lines, list):
        return None
    for row in lines:
        if not isinstance(row, dict):
            continue
        current_type = _as_float(row.get("line_type"))
        value = _as_float(row.get("line_value"))
        if current_type == float(line_type) and value is not None and value > 0:
            return value
    return None


async def _fetch_danjuan_index_valuation(index_code: str) -> dict[str, Any]:
    import httpx

    code = str(index_code or "").strip().upper()
    if code not in {"NDX", "SP500"}:
        raise ValueError(f"Unsupported Danjuan index code: {code}")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "Chrome/124 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Referer": f"{DANJUAN_VALUATION_PAGE_URL}/{code}",
    }
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=15.0) as client:
        detail_response, history_response = await asyncio.gather(
            client.get(f"{DANJUAN_INDEX_EVA_DETAIL_URL}/{code}"),
            client.get(
                f"{DANJUAN_INDEX_EVA_PE_HISTORY_URL}/{code}",
                params={"day": "all"},
            ),
        )
        detail_response.raise_for_status()
        history_response.raise_for_status()

    detail_payload = detail_response.json()
    history_payload = history_response.json()
    if not isinstance(detail_payload, dict) or detail_payload.get("result_code") != 0:
        raise ValueError(f"Danjuan {code} detail failed: {str(detail_payload)[:180]}")
    if not isinstance(history_payload, dict) or history_payload.get("result_code") != 0:
        raise ValueError(f"Danjuan {code} PE history failed: {str(history_payload)[:180]}")

    detail = detail_payload.get("data")
    history_data = history_payload.get("data")
    if not isinstance(detail, dict) or not isinstance(history_data, dict):
        raise ValueError(f"Danjuan {code} valuation data missing")
    if str(detail.get("index_code") or "").upper() != code:
        raise ValueError(f"Danjuan index mismatch: expected {code}, got {detail.get('index_code')}")

    pe_ttm = _as_float(detail.get("pe"))
    percentile_raw = _as_float(detail.get("pe_percentile"))
    if pe_ttm is None or pe_ttm <= 0 or percentile_raw is None:
        raise ValueError(f"Danjuan {code} PE or PE percentile invalid")
    pe_percentile_10y = percentile_raw * 100.0 if percentile_raw <= 1.0 else percentile_raw
    if not 0.0 <= pe_percentile_10y <= 100.0:
        raise ValueError(f"Danjuan {code} PE percentile out of range: {pe_percentile_10y}")

    raw_history = history_data.get("index_eva_pe_growths")
    pe_history = _danjuan_weekly_pe_history(raw_history)
    pe_history_monthly = _danjuan_month_end_pe_history(raw_history)
    if len(pe_history_monthly) < 60:
        raise ValueError(f"Danjuan {code} PE monthly history too short: {len(pe_history_monthly)}")
    pe_percentiles = _danjuan_multi_horizon_pe_percentiles(
        pe_ttm,
        raw_history,
        pe_percentile_10y=pe_percentile_10y,
        detail=detail,
    )

    horizontal_lines = history_data.get("horizontal_lines")
    pe_opportunity = _danjuan_horizontal_line(horizontal_lines, 1)
    pe_median = _danjuan_horizontal_line(horizontal_lines, 2)
    pe_danger = _danjuan_horizontal_line(horizontal_lines, 3)
    source_as_of = _danjuan_date_from_timestamp(detail.get("ts"))
    if source_as_of is None:
        source_as_of = str(pe_history_monthly[-1]["date"])
    source = f"danjuan_funds:index_eva:{code}"
    return {
        "success": True,
        "pe_success": True,
        "proxy_success": False,
        "provider": "danjuan_funds",
        "valuation_kind": "pe_ttm_10y_percentile",
        "index_code": code,
        "trailing_pe": pe_ttm,
        "forward_pe": None,
        "pe_percentile_1y": pe_percentiles["values"]["1y"],
        "pe_percentile_5y": pe_percentiles["values"]["5y"],
        "pe_percentile_10y": pe_percentiles["values"]["10y"],
        "pe_percentile_sources": pe_percentiles["sources"],
        "pe_percentile_sample_counts": pe_percentiles["sample_counts"],
        "pe_percentile_proxy_periods": pe_percentiles["proxy_periods"],
        "pe_median": pe_median,
        "pe_opportunity": pe_opportunity,
        "pe_danger": pe_danger,
        "pe_history": pe_history,
        "pe_history_monthly": pe_history_monthly,
        "pe_history_raw_sample_count": len(raw_history) if isinstance(raw_history, list) else 0,
        "pe_history_monthly_sample_count": len(pe_history_monthly),
        "pe_history_start_date": pe_history_monthly[0]["date"],
        "pe_history_end_date": pe_history_monthly[-1]["date"],
        "source": source,
        "actual_source": source,
        "sourceAsOf": source_as_of,
        "source_url": f"{DANJUAN_VALUATION_PAGE_URL}/{code}",
        "detail_api_url": str(detail_response.url),
        "history_api_url": str(history_response.url),
        "trailing_pe_fallback": False,
        "trailing_pe_quality": "B+",
        "generated_at": _now_bj().isoformat(timespec="seconds"),
        "danjuan_storage": "api_refreshed",
        "_route_cached": False,
    }


async def _get_danjuan_index_valuation(
    index_code: str,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    code = str(index_code or "").strip().upper()
    if code not in {"NDX", "SP500"}:
        return {
            "success": False,
            "provider": "danjuan_funds",
            "index_code": code,
            "error": f"unsupported_danjuan_index:{code}",
        }

    try:
        cached = _read_danjuan_valuation(code)
    except Exception as exc:  # noqa: BLE001
        cached = None
        cache_error = f"{type(exc).__name__}: {str(exc)[:180]}"
    else:
        cache_error = None
    if not force_refresh and cached and _danjuan_cache_is_fresh(cached):
        return _danjuan_payload_from_db_row(cached)

    try:
        payload = await _fetch_danjuan_index_valuation(code)
        _write_danjuan_valuation(payload)
        return payload
    except Exception as exc:  # noqa: BLE001
        return {
            "success": False,
            "provider": "danjuan_funds",
            "index_code": code,
            "source": f"danjuan_funds:index_eva:{code}",
            "error": f"{type(exc).__name__}: {str(exc)[:180]}",
            "cache_error": cache_error,
            "stale_cache_available": bool(cached),
            "_route_cached": False,
        }


async def _fetch_qqq_pe_proxy_cached(
    *,
    source_as_of: str | None,
    ttl_sec: int = 6 * 60 * 60,
) -> dict[str, Any]:
    danjuan_payload = await _get_danjuan_index_valuation("NDX")
    if danjuan_payload.get("success"):
        return danjuan_payload
    danjuan_error = str(danjuan_payload.get("error") or "Danjuan NDX unavailable")

    key = f"ndx_valuation_fallback_v{NDX_VALUATION_VERSION}"
    cached = _cache_get(_QQQ_PE_CACHE, key, ttl_sec)
    if cached is not None:
        cached["_route_cached"] = True
        cached["danjuan_error"] = danjuan_error
        return cached

    yahoo_payload: Any = {}
    try:
        yahoo_payload = await fetch_quote("QQQ", range="1d", market="US", timeout=8.0)
    except Exception as exc:  # noqa: BLE001
        yahoo_payload = {"success": False, "error": f"{type(exc).__name__}: {str(exc)[:180]}"}
    trailing_pe, forward_pe = _qqq_pe_from_quote(yahoo_payload)
    actual_source = "yahoo_finance:QQQ_v8_meta"
    source_url = None
    yahoo_summary_error = None

    if trailing_pe is None or forward_pe is None:
        try:
            summary_trailing_pe, summary_forward_pe = await _fetch_qqq_yahoo_summary_pe()
            if trailing_pe is None:
                trailing_pe = summary_trailing_pe
            if forward_pe is None:
                forward_pe = summary_forward_pe
            if summary_trailing_pe is not None or summary_forward_pe is not None:
                actual_source = (
                    "yahoo_finance:QQQ_quote_summary"
                    if actual_source == "yahoo_finance:QQQ_v8_meta"
                    and _qqq_pe_from_quote(yahoo_payload) == (None, None)
                    else f"{actual_source}+yahoo_finance:QQQ_quote_summary"
                )
                source_url = QQQ_YAHOO_SUMMARY_URL
        except Exception as exc:  # noqa: BLE001
            yahoo_summary_error = f"{type(exc).__name__}: {str(exc)[:180]}"

    state_street_error = None
    if trailing_pe is None or forward_pe is None:
        try:
            import httpx

            headers = {"User-Agent": "Mozilla/5.0", "Accept": "text/html,*/*"}
            async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=15.0) as client:
                response = await client.get(QQQ_PRODUCT_PAGE_URL)
                response.raise_for_status()
            state_trailing_pe, state_forward_pe = _qqq_pe_from_state_street_html(response.text)
            if trailing_pe is None:
                trailing_pe = state_trailing_pe
            if forward_pe is None:
                forward_pe = state_forward_pe
            if state_trailing_pe is not None or state_forward_pe is not None:
                actual_source = f"{actual_source}+state_street:QQQ_product_page"
                source_url = source_url or QQQ_PRODUCT_PAGE_URL
        except Exception as exc:  # noqa: BLE001
            state_street_error = f"{type(exc).__name__}: {str(exc)[:180]}"

    trailing_pe_fallback = trailing_pe is None
    if trailing_pe_fallback:
        # Last verified Yahoo quoteSummary observation. This is an explicit
        # stale-data fallback for Yahoo throttling, not a fabricated live value.
        trailing_pe = QQQ_VERIFIED_TRAILING_PE
        actual_source = QQQ_VERIFIED_TRAILING_PE_SOURCE
        source_url = QQQ_YAHOO_SUMMARY_URL

    try:
        price_proxy = await _fetch_qqq_nasdaq_price_percentile_10y(source_as_of=source_as_of)
        price_proxy_error = None
    except Exception as exc:  # noqa: BLE001
        price_proxy = {"success": False}
        price_proxy_error = f"{type(exc).__name__}: {str(exc)[:180]}"

    pe_success = trailing_pe is not None or forward_pe is not None
    proxy_success = bool(price_proxy.get("success"))
    success = pe_success or proxy_success
    payload = {
        "success": success,
        "pe_success": pe_success,
        "proxy_success": proxy_success,
        "trailing_pe": trailing_pe,
        "forward_pe": forward_pe,
        "source": "state_street:QQQ_etf_pe_proxy",
        "actual_source": actual_source,
        "sourceAsOf": (
            QQQ_VERIFIED_TRAILING_PE_AS_OF
            if trailing_pe_fallback
            else _as_date10(source_as_of)
        ),
        "source_url": source_url,
        "trailing_pe_fallback": trailing_pe_fallback,
        "trailing_pe_quality": "C" if trailing_pe_fallback else "B",
        "danjuan_error": danjuan_error,
        "generated_at": _now_bj().isoformat(timespec="seconds"),
        "_route_cached": False,
    }
    if proxy_success:
        payload.update(
            {
                "qqq_price_percentile_10y": price_proxy.get("price_percentile_10y"),
                "qqq_price_p25_10y": price_proxy.get("price_p25_10y"),
                "qqq_price_median_10y": price_proxy.get("price_median_10y"),
                "qqq_price_p75_10y": price_proxy.get("price_p75_10y"),
                "qqq_price_sample_count": price_proxy.get("sample_count"),
                "qqq_price_sample_start_date": price_proxy.get("sample_start_date"),
                "qqq_price_sample_end_date": price_proxy.get("sample_end_date"),
                "qqq_price_current": price_proxy.get("current_price"),
                "qqq_price_source": price_proxy.get("source"),
                "qqq_price_source_as_of": price_proxy.get("sourceAsOf"),
                "qqq_price_source_url": price_proxy.get("source_url"),
            }
        )
    if not pe_success:
        yahoo_error = yahoo_payload.get("error") if isinstance(yahoo_payload, dict) else None
        payload["pe_error"] = (
            f"QQQ PE unavailable; yahoo_v8={yahoo_error or 'PE fields missing'}; "
            f"yahoo_summary={yahoo_summary_error or 'PE fields missing'}; "
            f"state_street={state_street_error or 'PE fields missing'}"
        )
    if trailing_pe_fallback:
        payload["trailing_pe_status"] = (
            f"Yahoo live PE unavailable; using last verified QQQ trailingPE "
            f"{QQQ_VERIFIED_TRAILING_PE} as of {QQQ_VERIFIED_TRAILING_PE_AS_OF}"
        )
    if forward_pe is None:
        payload["forward_pe_status"] = (
            "QQQ forwardPE unavailable after Yahoo v8 meta, Yahoo quoteSummary, "
            "and product-page fallback; kept null"
        )
    if not proxy_success:
        payload["proxy_error"] = (
            f"QQQ 10y price proxy unavailable; nasdaq_api={price_proxy_error or 'history fields missing'}"
        )
    if not success:
        payload["error"] = f"{payload.get('pe_error')}; {payload.get('proxy_error')}"
        return payload

    _cache_put(_QQQ_PE_CACHE, key, payload)
    return payload


def _parse_qqq_holdings_rows(rows: Sequence[Sequence[Any]], *, source_url: str) -> dict[str, Any]:
    holdings_date = None
    header_idx = None
    header_map: dict[str, int] = {}
    for row in rows[:15]:
        for cell in row:
            parsed = _date_text(cell)
            if parsed and re.fullmatch(r"\d{4}-\d{2}-\d{2}", parsed):
                holdings_date = parsed
                break
        if holdings_date:
            break

    ticker_aliases = {"ticker", "holdingticker", "securityticker", "symbol"}
    weight_aliases = {"weight", "weightpct", "weightpercent", "percentoffund", "portfolio"}
    for idx, row in enumerate(rows):
        normalized = [_normalized_holdings_header(cell) for cell in row]
        if ticker_aliases.intersection(normalized) and weight_aliases.intersection(normalized):
            header_idx = idx
            header_map = {name: col_idx for col_idx, name in enumerate(normalized) if name}
            break
    if header_idx is None:
        raise ValueError("QQQ holdings header row not found")

    def column(aliases: set[str]) -> int | None:
        for name in aliases:
            if name in header_map:
                return header_map[name]
        return None

    ticker_col = column(ticker_aliases)
    weight_col = column(weight_aliases)
    name_col = column({"name", "holdingname", "securityname", "description"})
    if ticker_col is None or weight_col is None:
        raise ValueError("QQQ holdings missing ticker/weight columns")

    stocks: list[dict[str, Any]] = []
    for row in rows[header_idx + 1 :]:
        ticker = str(row[ticker_col] or "").strip().upper() if ticker_col < len(row) else ""
        if not ticker or ticker in {"-", "USD", "CASH"} or not re.fullmatch(r"[A-Z][A-Z0-9./-]{0,12}", ticker):
            continue
        weight = _as_float(row[weight_col] if weight_col < len(row) else None)
        if weight is None:
            continue
        name = str(row[name_col] or "").strip() if name_col is not None and name_col < len(row) else ticker
        stocks.append({"ticker": ticker, "name": name, "weight": weight})
    if not stocks:
        raise ValueError("QQQ holdings contain no equity rows")
    stocks.sort(key=lambda item: item.get("weight") or 0.0, reverse=True)
    return {
        "success": True,
        "date": holdings_date,
        "total_holdings": len(stocks),
        "stocks": stocks,
        "source": "qqq_etf",
        "source_url": source_url,
        "generated_at": _now_bj().isoformat(timespec="seconds"),
    }


def _parse_qqq_holdings_xlsx(content: bytes, *, source_url: str) -> dict[str, Any]:
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("openpyxl is required to parse QQQ holdings xlsx") from exc
    workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    rows = list(workbook.active.iter_rows(values_only=True))
    return _parse_qqq_holdings_rows(rows, source_url=source_url)


def _parse_qqq_holdings_csv(content: bytes, *, source_url: str) -> dict[str, Any]:
    text = content.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    return _parse_qqq_holdings_rows(rows, source_url=source_url)


def _manual_nasdaq100_holdings(reason: str | None = None) -> dict[str, Any]:
    stocks = [
        {"ticker": ticker, "name": ticker, "weight": float(len(NASDAQ100_MANUAL_TICKERS) - idx)}
        for idx, ticker in enumerate(NASDAQ100_MANUAL_TICKERS)
    ]
    return {
        "success": True,
        "date": NASDAQ100_MANUAL_AS_OF,
        "total_holdings": len(stocks),
        "stocks": stocks,
        "source": "nasdaq100_manual_fallback",
        "source_url": None,
        "quality": "B",
        "is_fallback": True,
        "fallback_reason": str(reason or "QQQ holdings unavailable")[:240],
        "generated_at": _now_bj().isoformat(timespec="seconds"),
    }


async def _fetch_qqq_holdings() -> dict[str, Any]:
    try:
        import httpx

        headers = {
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/csv,*/*",
        }
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=25.0) as client:
            response = await client.get(QQQ_HOLDINGS_URL)
            response.raise_for_status()
        content_type = str(response.headers.get("content-type") or "").lower()
        if response.content.startswith(b"PK"):
            return _parse_qqq_holdings_xlsx(response.content, source_url=QQQ_HOLDINGS_URL)
        if "csv" in content_type or response.content[:200].count(b",") >= 2:
            return _parse_qqq_holdings_csv(response.content, source_url=QQQ_HOLDINGS_URL)
        raise ValueError(f"QQQ download is not xlsx/csv ({content_type or 'unknown content type'})")
    except Exception as exc:  # noqa: BLE001
        return _manual_nasdaq100_holdings(f"{type(exc).__name__}: {str(exc)}")


def _breadth_log(message: str) -> None:
    print(f"[us-breadth] {message}", flush=True)


def _breadth_date_is_fresh(value: Any, *, anchor: dt_date | None = None) -> bool:
    day = _date10_obj(value)
    if day is None:
        return False
    anchor_day = anchor or _now_bj().date()
    delta = (anchor_day - day).days
    return -1 <= delta <= TEMPERATURE_CACHE_LOOKBACK_DAYS


def _ndx_breadth_verified(payload: dict[str, Any] | None, index_as_of: str | None) -> bool:
    """NDX 宽度必须是近期可核实样本。过期缓存不能当成刷新成功。"""
    if not isinstance(payload, dict) or payload.get("success") is not True:
        return False
    source = str(payload.get("source") or "")
    if not any(marker in source for marker in ("qqq_etf", "nasdaq100_manual")):
        return False
    sample = int(_as_float(payload.get("sample_count")) or 0)
    if sample < BREADTH_NDX_MIN_SAMPLE:
        return False
    anchor = _date10_obj(index_as_of) or _now_bj().date()
    return _breadth_date_is_fresh(payload.get("date"), anchor=anchor)


def _mirror_symbol_candidates(ticker: str) -> list[str]:
    raw = ticker.strip().upper()
    dashed = raw.replace(".", "-")
    dotted = raw.replace("-", ".")
    out: list[str] = []
    for item in (raw, dashed, dotted):
        if item and item not in out:
            out.append(item)
    return out


def _breadth_tickers(holdings: dict[str, Any], limit: int) -> list[str]:
    stocks = holdings.get("stocks") if isinstance(holdings, dict) else None
    if not isinstance(stocks, list):
        return []
    tickers: list[str] = []
    for stock in stocks:
        if not isinstance(stock, dict):
            continue
        ticker = str(stock.get("ticker") or "").strip().upper()
        if not ticker:
            continue
        tickers.append(ticker)
        if len(tickers) >= limit:
            break
    return tickers


def _ma200_row_from_closes(
    ticker: str,
    series: Sequence[tuple[str, float]],
    *,
    source: str,
) -> dict[str, Any] | None:
    if len(series) < BREADTH_MA200_BARS:
        return None
    window = list(series)[-BREADTH_MA200_BARS:]
    ma200 = sum(close for _, close in window) / float(BREADTH_MA200_BARS)
    last_day, last_close = series[-1]
    if ma200 <= 0 or last_close <= 0:
        return None
    return {
        "ticker": ticker,
        "current_price": _round(last_close, 4),
        "ma200": _round(ma200, 4),
        "latest_close_date": last_day,
        "source": source,
        "bar_count": len(series),
    }


def _load_mirror_ma200(tickers: Sequence[str]) -> dict[str, dict[str, Any]]:
    """用 mirror_us_daily 收盘价计算 MA200。缺表或断库时返回空，交给 Yahoo 补。"""
    alias: dict[str, str] = {}
    wanted: list[str] = []
    for ticker in tickers:
        key = str(ticker or "").strip().upper()
        if not key or key in wanted:
            continue
        if key not in wanted:
            wanted.append(key)
        for cand in _mirror_symbol_candidates(key):
            alias.setdefault(cand, key)
    if not wanted:
        return {}
    start = (_now_bj().date() - timedelta(days=BREADTH_LOCAL_LOOKBACK_DAYS)).isoformat()
    start_compact = start.replace("-", "")
    symbols = list(alias)
    placeholders = ", ".join(["%s"] * len(symbols))
    try:
        rows = _db_fetchall(
            f"""
            SELECT ts_code, trade_date, close
            FROM mirror_us_daily
            WHERE ts_code IN ({placeholders})
              AND (trade_date >= %s OR trade_date >= %s)
            ORDER BY ts_code, trade_date
            """,
            (*symbols, start_compact, start),
        )
    except Exception as exc:  # noqa: BLE001
        _breadth_log(f"mirror_us_daily read failed: {type(exc).__name__}: {exc}")
        return {}
    grouped: dict[str, dict[str, float]] = {ticker: {} for ticker in wanted}
    for row in rows:
        code = str(row.get("ts_code") or "").strip().upper()
        ticker = alias.get(code)
        if not ticker:
            continue
        day = _normalize_trade_date(row.get("trade_date"))
        close = _as_float(row.get("close"))
        if day and close is not None and close > 0:
            grouped[ticker][day] = close
    out: dict[str, dict[str, Any]] = {}
    for ticker, by_day in grouped.items():
        series = sorted(by_day.items())
        built = _ma200_row_from_closes(ticker, series, source="mirror_us_daily")
        if built:
            out[ticker] = built
    return out


def _read_breadth_members(index_key: str, tickers: Sequence[str]) -> dict[str, dict[str, Any]]:
    wanted = [str(ticker or "").strip().upper() for ticker in tickers if str(ticker or "").strip()]
    if not wanted:
        return {}
    placeholders = ", ".join(["%s"] * len(wanted))
    try:
        rows = _db_fetchall(
            f"""
            SELECT ticker, as_of, current_price, ma200, source
            FROM us_breadth_members
            WHERE index_code = %s AND ticker IN ({placeholders})
            """,
            (index_key, *wanted),
        )
    except Exception as exc:  # noqa: BLE001
        _breadth_log(f"{index_key} member cache read failed: {type(exc).__name__}: {exc}")
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        ticker = str(row.get("ticker") or "").strip().upper()
        as_of = _as_date10(row.get("as_of"))
        price = _as_float(row.get("current_price"))
        ma200 = _as_float(row.get("ma200"))
        if not ticker or not as_of or price is None or ma200 is None:
            continue
        out[ticker] = {
            "ticker": ticker,
            "current_price": price,
            "ma200": ma200,
            "latest_close_date": as_of,
            "source": str(row.get("source") or "member_cache"),
        }
    return out


def _write_breadth_members(index_key: str, rows: dict[str, dict[str, Any]]) -> None:
    if not rows:
        return
    from core.db_connection import get_connection

    _ensure_temperature_cache_tables()
    conn = get_connection()
    try:
        for ticker, row in rows.items():
            as_of = _as_date10(row.get("latest_close_date") or row.get("as_of"))
            price = _as_float(row.get("current_price"))
            ma200 = _as_float(row.get("ma200"))
            if not as_of or price is None or ma200 is None:
                continue
            conn.execute(
                """
                INSERT INTO us_breadth_members (
                    index_code, ticker, as_of, current_price, ma200, source, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(index_code, ticker) DO UPDATE SET
                    as_of = excluded.as_of,
                    current_price = excluded.current_price,
                    ma200 = excluded.ma200,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (
                    index_key,
                    str(ticker).upper(),
                    as_of,
                    price,
                    ma200,
                    str(row.get("source") or "mirror_us_daily")[:64],
                    _db_datetime_text(),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def _breadth_ma_source(index_key: str, holdings: dict[str, Any], stats: dict[str, Any]) -> str:
    if index_key == "NDX" and holdings.get("source") == "nasdaq100_manual_fallback":
        origin = "nasdaq100_manual"
    elif index_key == "NDX":
        origin = "qqq_etf"
    else:
        origin = "spy_etf"
    parts: list[str] = []
    if stats.get("local"):
        parts.append("mirror_us_daily")
    if stats.get("member_cache"):
        parts.append("member_cache")
    if stats.get("yahoo"):
        parts.append("yahoo_finance")
    if not parts:
        parts.append("yahoo_finance")
    kind = "holding_ma200" if index_key == "NDX" else "top_weight_ma200"
    return f"{origin}+{'+'.join(parts)}:{kind}"[:100]


async def _collect_holding_ma200(
    index_key: str,
    holdings: dict[str, Any],
    *,
    limit: int,
    budget_sec: float,
    persist: bool,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """本地日线优先，成员缓存增量复用，Yahoo 只补缺口，并且受总时间预算约束。"""
    tickers = _breadth_tickers(holdings, limit)
    _breadth_log(f"{index_key} ma200 start holdings={len(tickers)} budget={budget_sec:.0f}s")
    local = _load_mirror_ma200(tickers)
    fresh_local = {ticker: row for ticker, row in local.items() if _breadth_date_is_fresh(row.get("latest_close_date"))}
    cached_members = _read_breadth_members(index_key, tickers)
    fresh_members: dict[str, dict[str, Any]] = {}
    for ticker, row in cached_members.items():
        if ticker in fresh_local:
            continue
        if _breadth_date_is_fresh(row.get("latest_close_date")):
            fresh_members[ticker] = row
    known = {**fresh_members, **fresh_local}
    missing = [ticker for ticker in tickers if ticker not in known]
    _breadth_log(
        f"{index_key} local={len(fresh_local)} member_cache={len(fresh_members)} yahoo_needed={len(missing)}"
    )
    yahoo_stats: dict[str, Any] = {}
    fresh_yahoo: dict[str, dict[str, Any]] = {}
    if missing:
        missing_set = set(missing)
        stocks = holdings.get("stocks") if isinstance(holdings.get("stocks"), list) else []
        subset = {
            **holdings,
            "stocks": [
                stock
                for stock in stocks
                if isinstance(stock, dict) and str(stock.get("ticker") or "").strip().upper() in missing_set
            ],
        }
        yahoo_rows = await fetch_spy_ma200_data(
            subset,
            limit=max(1, len(missing)),
            concurrency=BREADTH_YAHOO_MAX_CONCURRENCY,
            timeout=BREADTH_YAHOO_TIMEOUT_SEC,
            budget_sec=budget_sec,
            max_attempts=BREADTH_YAHOO_MAX_ATTEMPTS,
            respect_throttle=False,
            retry_429=False,
            progress=True,
            stats=yahoo_stats,
        )
        fresh_yahoo = {
            ticker: row
            for ticker, row in yahoo_rows.items()
            if _breadth_date_is_fresh(row.get("latest_close_date"))
        }
    merged = {**known, **fresh_yahoo}
    if persist:
        try:
            _write_breadth_members(index_key, {**fresh_local, **fresh_yahoo})
        except Exception as exc:  # noqa: BLE001
            _breadth_log(f"{index_key} member cache write failed: {type(exc).__name__}: {exc}")
    dates = [
        _as_date10(row.get("latest_close_date"))
        for row in merged.values()
        if _as_date10(row.get("latest_close_date"))
    ]
    stats = {
        "holdings": len(tickers),
        "local": len(fresh_local),
        "member_cache": len(fresh_members),
        "yahoo": len(fresh_yahoo),
        "yahoo_needed": len(missing),
        "yahoo_fetched": int(yahoo_stats.get("fetched") or 0),
        "yahoo_timeout": int(yahoo_stats.get("timeout") or 0),
        "yahoo_skipped": int(yahoo_stats.get("skipped") or 0),
        "budget_exhausted": bool(yahoo_stats.get("budget_exhausted")),
        "as_of": min(dates) if dates else None,
        "sample": len(merged),
    }
    _breadth_log(
        f"{index_key} ma200 done sample={stats['sample']}/{stats['holdings']} "
        f"as_of={stats['as_of']} budget_exhausted={stats['budget_exhausted']}"
    )
    return merged, stats


async def _fetch_spy_breadth_factor_cached(
    *,
    limit: int = BREADTH_TOP_N_SPX,
    ttl_sec: int = SPY_BREADTH_TTL_SEC,
    force: bool = False,
    persist: bool = True,
    budget_sec: float | None = None,
) -> dict[str, Any]:
    key = f"spy_breadth:top{limit}"
    if not force:
        cached = _cache_get(_SPY_BREADTH_CACHE, key, ttl_sec)
        if cached is not None:
            cached["_route_cached"] = True
            return cached

    holdings = await fetch_spy_holdings()
    if not holdings.get("success", True):
        return {
            "success": False,
            "source": "spy_etf",
            "quality": "C",
            "error": holdings.get("error") or "spy_holdings_unavailable",
            "detail": holdings.get("detail"),
        }

    ma200_data, stats = await _collect_holding_ma200(
        "SPX",
        holdings,
        limit=limit,
        budget_sec=BREADTH_YAHOO_BUDGET_SEC if budget_sec is None else budget_sec,
        persist=persist,
    )
    breadth = spy_components_to_width(holdings, ma200_data)
    sample_count, above_count = _ma200_width_details(holdings, ma200_data)
    universe_count = int(holdings.get("total_holdings") or 0)
    quality = "A-" if sample_count >= 30 else ("B" if sample_count >= 10 else "C")
    source = _breadth_ma_source("SPX", holdings, stats) if sample_count else "spy_etf:holding_count_fallback"
    method = (
        f"SPY official holdings; MA200 local={stats['local']} cache={stats['member_cache']} "
        f"yahoo={stats['yahoo']}; top {limit} by ETF weight"
        if sample_count
        else "SPY holding count / 500 fallback because MA200 data is unavailable"
    )
    payload = {
        "success": True,
        "date": stats.get("as_of") or holdings.get("date"),
        "breadth": _round(breadth, 4),
        "above_200dma_pct": _round(breadth * 100.0, 2),
        "above_count": above_count if sample_count else None,
        "sample_count": sample_count,
        "universe_count": universe_count,
        "total_holdings": universe_count,
        "source": source,
        "quality": quality,
        "method": method,
        "note": "Top-weight sample avoids 500 Yahoo requests; full-holding MA200 can be injected via ma200_data.",
        "holdings_source": holdings.get("source_url") or holdings.get("source"),
        "ma200_source": source if sample_count else None,
        "budget_exhausted": stats.get("budget_exhausted"),
        "partial": sample_count < stats.get("holdings", sample_count),
        "ma200_stats": stats,
    }
    _cache_put(_SPY_BREADTH_CACHE, key, payload)
    payload["_route_cached"] = False
    return payload


async def _fetch_qqq_breadth_factor_cached(
    *,
    limit: int = BREADTH_TOP_N_NDX,
    ttl_sec: int = SPY_BREADTH_TTL_SEC,
    force: bool = False,
    persist: bool = True,
    budget_sec: float | None = None,
) -> dict[str, Any]:
    key = f"qqq_breadth:top{limit}"
    if not force:
        cached = _cache_get(_SPY_BREADTH_CACHE, key, ttl_sec)
        if cached is not None:
            cached["_route_cached"] = True
            return cached

    holdings = await _fetch_qqq_holdings()
    ma200_data, stats = await _collect_holding_ma200(
        "NDX",
        holdings,
        limit=limit,
        budget_sec=BREADTH_YAHOO_BUDGET_SEC if budget_sec is None else budget_sec,
        persist=persist,
    )
    sample_count, above_count = _ma200_width_details(holdings, ma200_data)
    as_of = stats.get("as_of")
    is_manual = holdings.get("source") == "nasdaq100_manual_fallback"
    source = _breadth_ma_source("NDX", holdings, stats)
    fresh = _breadth_date_is_fresh(as_of)
    if sample_count < BREADTH_NDX_MIN_SAMPLE or not fresh:
        error = "ndx_breadth_budget_exhausted" if stats.get("budget_exhausted") else "ndx_breadth_unverified"
        _breadth_log(
            f"NDX breadth not publishable error={error} sample={sample_count} as_of={as_of}"
        )
        return {
            "success": False,
            "source": source,
            "quality": "F",
            "error": error,
            "date": as_of,
            "sample_count": sample_count,
            "above_count": above_count,
            "budget_exhausted": bool(stats.get("budget_exhausted")),
            "ma200_stats": stats,
            "detail": holdings.get("fallback_reason")
            or f"sample={sample_count} min={BREADTH_NDX_MIN_SAMPLE} as_of={as_of}",
        }

    breadth = above_count / sample_count
    universe_count = int(holdings.get("total_holdings") or BREADTH_TARGET_SIZES["NDX"])
    quality = "B" if is_manual else ("A-" if sample_count >= 70 else ("B+" if sample_count >= 30 else "B"))
    note = BREADTH_NDX_NOTE
    if stats.get("budget_exhausted"):
        note += "；Yahoo 补洞超出时间预算，已用本地和已完成的样本做部分计算。"
    payload = {
        "success": True,
        "date": as_of,
        "breadth": _round(breadth, 4),
        "above_200dma_pct": _round(breadth * 100.0, 2),
        "above_count": above_count,
        "sample_count": sample_count,
        "universe_count": universe_count,
        "total_holdings": universe_count,
        "source": source,
        "quality": quality,
        "method": (
            f"QQQ holdings; MA200 local={stats['local']} cache={stats['member_cache']} "
            f"yahoo={stats['yahoo']}; top {limit}"
        ),
        "note": note,
        "holdings_source": holdings.get("source_url") or holdings.get("source"),
        "ma200_source": source,
        "is_fallback": is_manual,
        "fallback_reason": holdings.get("fallback_reason"),
        "budget_exhausted": bool(stats.get("budget_exhausted")),
        "partial": sample_count < int(stats.get("holdings") or sample_count),
        "ma200_stats": stats,
    }
    _cache_put(_SPY_BREADTH_CACHE, key, payload)
    payload["_route_cached"] = False
    return payload


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _clamp_score(value: float | None) -> float:
    if value is None or not math.isfinite(value):
        return 50.0
    return round(max(0.0, min(100.0, float(value))), 1)


def _round(value: float | None, digits: int = 2) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


def _breadth_coverage_fields(index_key: str, sample_size_value: Any) -> dict[str, Any]:
    sample_size = int(_as_float(sample_size_value) or 0)
    target_size = BREADTH_TARGET_SIZES.get(index_key)
    coverage_pct = _round(sample_size / target_size * 100.0, 1) if target_size else None
    return {
        "sampleSize": sample_size,
        "targetSize": target_size,
        "coveragePct": coverage_pct,
    }


def _as_date10(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    return text[:10]


def _history_source_as_of(rows: Sequence[dict[str, Any]]) -> str | None:
    if not rows:
        return None
    return _as_date10(rows[-1].get("date"))


def _normalize_trade_date(value: Any) -> str | None:
    text = str(value or "").strip()
    digits = text.replace("-", "")
    if len(digits) >= 8 and digits[:8].isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def _extend_index_history_from_proxy(
    history: list[dict[str, Any]],
    proxy_rows: Sequence[dict[str, Any]],
    *,
    max_anchor_gap_days: int = _MIRROR_ANCHOR_LOOKBACK_DAYS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """用 ETF 日收益把指数序列接到 Yahoo 最后一根之后。

    新点位 = 上一根指数收盘 × (ETF 当日收盘 / ETF 上一根收盘)。
    ETF 价格本身不会写进指数序列。锚点必须落在指数最后交易日之前的
    ``max_anchor_gap_days`` 天内，避免用太旧的 ETF 收盘去缩放。
    """
    meta: dict[str, Any] = {
        "extended": False,
        "anchor_date": None,
        "proxy_as_of": None,
        "appended": 0,
    }
    if not history:
        return history, meta

    closes_by_date: dict[str, float] = {}
    for row in proxy_rows:
        if not isinstance(row, dict):
            continue
        day = _normalize_trade_date(row.get("date") or row.get("trade_date"))
        close = _as_float(row.get("close"))
        if day and close is not None and close > 0:
            closes_by_date[day] = close
    proxy = sorted(closes_by_date.items())
    if not proxy:
        return history, meta

    meta["proxy_as_of"] = proxy[-1][0]
    index_date = _as_date10(history[-1].get("date"))
    index_close = _as_float(history[-1].get("close"))
    if not index_date or index_close is None or index_close <= 0:
        return history, meta

    anchor: tuple[str, float] | None = None
    for day, close in proxy:
        if day <= index_date:
            anchor = (day, close)
        else:
            break
    if anchor is None:
        return history, meta

    anchor_day = _date10_obj(anchor[0])
    index_day = _date10_obj(index_date)
    if anchor_day is None or index_day is None:
        return history, meta
    if (index_day - anchor_day).days > max_anchor_gap_days:
        return history, meta

    meta["anchor_date"] = anchor[0]
    prev_proxy = anchor[1]
    prev_index = index_close
    extended = list(history)
    for day, close in proxy:
        if day <= index_date or prev_proxy <= 0:
            continue
        new_close = prev_index * (close / prev_proxy)
        extended.append(
            {
                "date": day,
                "open": new_close,
                "high": new_close,
                "low": new_close,
                "close": new_close,
                "volume": None,
            }
        )
        prev_index = new_close
        prev_proxy = close
        meta["appended"] += 1
    meta["extended"] = meta["appended"] > 0
    return extended, meta


def _index_series_refresh_problem(
    *,
    resolved_as_of: str | None,
    proxy_as_of: str | None,
    yahoo_stale: bool,
    extended: bool,
) -> tuple[list[str], bool]:
    """陈旧指数序列不能再以旧 date 记成成功。

    ``date`` 只来自指数序列最后一根，不是 source_as_of_map 的最大或最小日期。
    Yahoo 本身过期、但 mirror 代理已经覆盖到同一交易日时，只记警告。
    指数日期仍早于 mirror，或 Yahoo 过期且没有 mirror 可核对时，刷新失败。
    """
    warnings: list[str] = []
    if yahoo_stale:
        warnings.append("yahoo_index_history_stale")
    if extended:
        warnings.append("index_history_extended_from_mirror_us_daily")
    behind = bool(proxy_as_of and resolved_as_of and resolved_as_of < proxy_as_of)
    if behind:
        warnings.append("index_as_of_behind_mirror_us_daily")
    unverified_stale = bool(yahoo_stale and not extended and not proxy_as_of)
    if unverified_stale:
        warnings.append("yahoo_index_history_stale_unverified")
    return warnings, behind or unverified_stale


def _movement_from_history(history: Sequence[dict[str, Any]]) -> dict[str, Any]:
    price = _as_float(history[-1].get("close")) if history else None
    previous = _as_float(history[-2].get("close")) if len(history) >= 2 else None
    valid = price is not None and previous not in (None, 0)
    change = price - previous if valid else None
    change_pct = change / previous * 100.0 if valid and change is not None else None
    return {
        "valid": valid,
        "price": price,
        "previous_close": previous,
        "change": _round(change),
        "change_pct": _round(change_pct),
    }


def _load_mirror_proxy_bars(index_key: str, index_as_of: str | None) -> list[dict[str, Any]]:
    """读取 mirror_us_daily 里指数代理 ETF 的近期收盘。缺表或断库时返回空。"""
    symbol = INDEX_HISTORY_PROXY.get(index_key)
    start = _date10_obj(index_as_of)
    if not symbol or start is None:
        return []
    start_iso = (start - timedelta(days=_MIRROR_ANCHOR_LOOKBACK_DAYS)).isoformat()
    start_compact = start_iso.replace("-", "")
    try:
        return _db_fetchall(
            """
            SELECT trade_date, close
            FROM mirror_us_daily
            WHERE ts_code = %s AND (trade_date >= %s OR trade_date >= %s)
            ORDER BY trade_date ASC
            """,
            (symbol, start_compact, start_iso),
        )
    except Exception:  # noqa: BLE001
        return []


def _history_sample_years(rows: Sequence[dict[str, Any]]) -> float | None:
    dates = [_date10_obj(row.get("date")) for row in rows if isinstance(row, dict)]
    clean = [value for value in dates if value is not None]
    if len(clean) < 2:
        return None
    return round((max(clean) - min(clean)).days / 365.25, 1)


def _date10_obj(value: Any):
    text = _as_date10(value)
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _latest_sp500_eps_row(as_of: Any) -> dict[str, Any] | None:
    target = _date10_obj(as_of)
    if target is None:
        return None
    selected = None
    for row in sorted(SP500_TTM_EPS_TABLE, key=lambda item: item["date"]):
        row_date = _date10_obj(row.get("date"))
        eps = _as_float(row.get("eps"))
        if row_date is None or eps is None or eps <= 0:
            continue
        if row_date <= target:
            selected = {"date": row["date"], "eps": eps}
        else:
            break
    return selected


def _windowed_percentiles(current: float, dated_values: Sequence[dict[str, Any]]) -> tuple[dict[str, float | None], dict[str, int]]:
    latest_date = None
    for row in reversed(dated_values):
        latest_date = _date10_obj(row.get("date"))
        if latest_date is not None:
            break
    if latest_date is None:
        return {"1y": None, "5y": None, "10y": None}, {"1y": 0, "5y": 0, "10y": 0}

    percentiles: dict[str, float | None] = {}
    sample_counts: dict[str, int] = {}
    for label, years in (("1y", 1), ("5y", 5), ("10y", 10)):
        cutoff = latest_date - timedelta(days=int(365.25 * years))
        sample = [
            _as_float(row.get("value"))
            for row in dated_values
            if (_date10_obj(row.get("date")) is not None and _date10_obj(row.get("date")) >= cutoff)
        ]
        clean = [value for value in sample if value is not None and value > 0]
        sample_counts[label] = len(clean)
        percentiles[label] = _round(_percentile_rank(current, clean)) if clean else None
    return percentiles, sample_counts


def _sp500_pe_rows_from_eps(
    history: Sequence[dict[str, Any]],
    current_price: float,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx, row in enumerate(history):
        row_date = _as_date10(row.get("date"))
        eps_row = _latest_sp500_eps_row(row_date)
        eps = _as_float(eps_row.get("eps")) if isinstance(eps_row, dict) else None
        close = current_price if idx == len(history) - 1 else _as_float(row.get("close"))
        if row_date and eps is not None and eps > 0 and close is not None and close > 0:
            rows.append({"date": row_date, "value": close / eps, "eps": eps, "eps_date": eps_row.get("date")})
    return rows


def _factor_price_percentile_valuation_proxy(
    index_key: str,
    closes: Sequence[float],
    current_price: float,
    source_as_of: str | None = None,
    stale: bool = False,
) -> dict[str, Any]:
    sample = [value for value in closes[-1260:] if value is not None and math.isfinite(float(value)) and value > 0]
    price_percentile = _percentile_rank(current_price, sample) if sample else None
    proxy_pe_percentile = (100.0 - price_percentile) if price_percentile is not None else None
    source = f"yahoo_finance:{index_key}_10y_price_percentile_proxy"
    ndx_proxy_invalid = index_key == "NDX"
    return {
        "score": None if ndx_proxy_invalid else _clamp_score(proxy_pe_percentile),
        "weight": WEIGHTS["valuation"],
        "valid": proxy_pe_percentile is not None and not ndx_proxy_invalid,
        "quality": "F" if ndx_proxy_invalid else "B",
        "source": source,
        "sourceAsOf": source_as_of,
        "stale": stale,
        "label": "估值",
        "raw": {
            "pe_ttm": None,
            "forward_pe": None,
            "pe_ttm_percentiles": {"1y": None, "5y": None, "10y": _round(proxy_pe_percentile)},
            "forward_pe_percentile_10y": None,
            "price_percentile_5y": _round(price_percentile),
            "sample_count": len(sample),
            "source": source,
            "method": "PE分位降级近似 = 100 - 指数价格过去5年分位",
        },
        "note": (
            "NDX 缺少真实 PE 数据，价格分位不能替代估值。该因子已禁用。"
            if ndx_proxy_invalid
            else "基于指数价格动量近似，非真实PE分位；仅在缺少指数估值源时使用。"
        ),
    }


def _format_boundary(value: Any) -> str:
    numeric = _as_float(value)
    if numeric is None:
        return str(value)
    if numeric.is_integer():
        return str(int(numeric))
    return str(numeric)


def _format_band_range(lower: Any, upper: Any, include_upper: bool) -> str:
    left = _format_boundary(lower) if lower is not None else "-inf"
    right = _format_boundary(upper) if upper is not None else "inf"
    closing = "]" if include_upper else ")"
    return f"[{left},{right}{closing}"


def _compute_band(score: float, bands: Sequence[dict[str, Any]]) -> dict[str, Any]:
    value = _clamp_score(score)
    for idx, band in enumerate(bands):
        lower = band.get("min")
        upper = band.get("max")
        last = idx == len(bands) - 1
        if (lower is None or value >= lower) and (upper is None or value < upper or (last and value <= upper)):
            out = dict(band)
            out["range"] = _format_band_range(lower, upper, last and upper is not None)
            return out
    out = dict(bands[-1])
    out["range"] = _format_band_range(out.get("min"), out.get("max"), out.get("max") is not None)
    return out


def _zone(score: float) -> dict[str, Any]:
    return _compute_band(score, ZONES)


def _vix_band(value: float) -> dict[str, Any]:
    vix = float(value)
    for band in VIX_BANDS:
        lower = band["min"]
        upper = band["max"]
        if (lower is None or vix >= lower) and (upper is None or vix < upper):
            return dict(band)
    return dict(VIX_BANDS[-1])


def _sentiment_zone(score: float) -> dict[str, Any]:
    value = _clamp_score(score)
    for zone in SENTIMENT_ZONES:
        if value <= zone["max"]:
            return dict(zone)
    return dict(SENTIMENT_ZONES[-1])


def _clean_history(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        close = _as_float(row.get("close"))
        if close is None or close <= 0:
            continue
        out.append(
            {
                "date": str(row.get("date") or ""),
                "open": _as_float(row.get("open")),
                "high": _as_float(row.get("high")) or close,
                "low": _as_float(row.get("low")) or close,
                "close": close,
                "volume": row.get("volume"),
            }
        )
    out.sort(key=lambda x: x.get("date") or "")
    return out


def _current_price(snapshot: dict[str, Any], history: list[dict[str, Any]]) -> float | None:
    price = _as_float(snapshot.get("price"))
    if price is None:
        price = _as_float(snapshot.get("previous_close")) or _as_float(snapshot.get("prev_close"))
    if price is None and history:
        price = _as_float(history[-1].get("close"))
    return price


def _history_with_current_close(history: list[dict[str, Any]], current_price: float) -> list[float]:
    closes = [_as_float(row.get("close")) for row in history]
    closes = [v for v in closes if v is not None and v > 0]
    if closes:
        closes[-1] = current_price
    return closes


def _ema(values: Sequence[float], span: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (span + 1.0)
    ema_values = [float(values[0])]
    for value in values[1:]:
        ema_values.append(alpha * float(value) + (1.0 - alpha) * ema_values[-1])
    return ema_values


def _rolling_pct_changes(values: Sequence[float], window: int) -> list[float]:
    if len(values) <= window:
        return []
    out: list[float] = []
    for idx in range(window, len(values)):
        base = values[idx - window]
        if base and base > 0:
            out.append((values[idx] / base - 1.0) * 100.0)
    return out


def _percentile_rank(value: float, samples: Sequence[float]) -> float:
    clean = [float(v) for v in samples if v is not None and math.isfinite(float(v))]
    if not clean:
        return 50.0
    if np is not None:
        arr = np.asarray(clean, dtype=float)
        percentiles = np.linspace(0.0, 100.0, 1001)
        thresholds = np.percentile(arr, percentiles)
        rank = np.interp(value, thresholds, percentiles, left=0.0, right=100.0)
        return _clamp_score(float(rank))

    clean.sort()
    less_equal = sum(1 for item in clean if item <= value)
    return _clamp_score(less_equal / len(clean) * 100.0)


def _factor_valuation(
    index_key: str,
    history: Sequence[dict[str, Any]],
    closes: Sequence[float],
    current_price: float,
    source_as_of: str | None = None,
    stale: bool = False,
) -> dict[str, Any]:
    if index_key == "NDX":
        source = "unavailable:NDX_valuation_pending_QQQ"
        return {
            "score": None,
            "weight": WEIGHTS["valuation"],
            "valid": False,
            "quality": "F",
            "source": source,
            "sourceAsOf": source_as_of,
            "stale": stale,
            "label": "估值",
            "raw": {
                "ndx_valuation_version": NDX_VALUATION_VERSION,
                "pe_ttm": None,
                "forward_pe": None,
                "pe_percentile_10y": None,
                "pe_ttm_percentiles": {"1y": None, "5y": None, "10y": None},
                "forward_pe_percentile_10y": None,
                "source": source,
                "multpl_pe_history_url": QQQ_MULTPL_PE_HISTORY_URL,
                "multpl_pe_history_status": "HTTP 404 (verified 2026-07-30)",
                "method": "Awaiting QQQ PE fields and 10y price-percentile fallback",
            },
            "note": "NDX 真实 PE 历史暂不可用；等待 QQQ 估值数据合并。",
        }
    if index_key != "SPX":
        return _factor_price_percentile_valuation_proxy(index_key, closes, current_price, source_as_of, stale)

    as_of_month = _month_end_text(source_as_of)
    cached_pe = _read_pe_percentile(as_of_month)
    if cached_pe:
        return _valuation_factor_from_pe_row(cached_pe, source_as_of, stale)

    pe_rows = _sp500_pe_rows_from_eps(history, current_price)
    if not pe_rows:
        return _factor_price_percentile_valuation_proxy(index_key, closes, current_price, source_as_of, stale)

    current = _as_float(pe_rows[-1].get("value"))
    latest_eps_date = _as_date10(pe_rows[-1].get("eps_date"))
    latest_eps = _as_float(pe_rows[-1].get("eps"))
    percentiles, sample_counts = _windowed_percentiles(current, pe_rows) if current is not None else ({}, {})
    pe_ttm_10y = _as_float(percentiles.get("10y"))
    valid = current is not None and pe_ttm_10y is not None
    score = pe_ttm_10y if valid else None
    source = f"{SP500_TTM_EPS_SOURCE}+yahoo_finance:SPX_10y_daily"
    if valid:
        _write_pe_percentile(as_of_month, float(current), float(pe_ttm_10y), latest_eps, source)
    return {
        "score": _clamp_score(score),
        "weight": WEIGHTS["valuation"],
        "valid": valid,
        "quality": "B+",
        "source": source,
        "sourceAsOf": latest_eps_date,
        "stale": stale,
        "label": "估值",
        "raw": {
            "pe_ttm": _round(current),
            "forward_pe": None,
            "pe_ttm_percentiles": percentiles,
            "forward_pe_percentile_10y": None,
            "eps_ttm": _round(latest_eps),
            "eps_source_as_of": latest_eps_date,
            "price_source_as_of": source_as_of,
            "sample_counts": sample_counts,
            "source": source,
            "source_url": SP500_TTM_EPS_SOURCE_URL,
            "method": "S&P 500 TTM PE = Yahoo ^GSPC price / maintained S&P 500 TTM EPS; score = PE_TTM_10Y分位",
        },
        "note": "估值越高越热；SPX/SPY 使用维护版 S&P 500 TTM EPS 表反算 PE，替代 dev_sample。",
    }


def _apply_spx_forward_pe_gate(index_key: str, valuation_factor: dict[str, Any]) -> None:
    if index_key != "SPX":
        return
    raw = valuation_factor.get("raw")
    source = str(valuation_factor.get("source") or "")
    if (
        "danjuan_funds:index_eva:SP500" in source
        and isinstance(raw, dict)
        and _as_float(raw.get("pe_ttm")) is not None
        and _as_float(raw.get("pe_percentile_10y")) is not None
    ):
        return
    forward_pe = _as_float(raw.get("forward_pe")) if isinstance(raw, dict) else None
    if forward_pe is None:
        valuation_factor.update(
            {
                "score": None,
                "valid": False,
                "quality": "F",
                "note": "估值关键字段缺失不可用",
            }
        )


def _merge_danjuan_valuation(
    index_key: str,
    valuation_factor: dict[str, Any],
    payload: Any,
) -> None:
    if not isinstance(payload, dict) or not payload.get("success"):
        return
    expected_code = INDEX_TO_DANJUAN_CODE.get(index_key)
    payload_code = str(payload.get("index_code") or "").upper()
    if (
        payload.get("provider") != "danjuan_funds"
        or payload.get("valuation_kind") != "pe_ttm_10y_percentile"
        or payload_code != expected_code
    ):
        return

    pe_ttm = _as_float(payload.get("trailing_pe"))
    percentile_1y = _as_float(payload.get("pe_percentile_1y"))
    percentile_5y = _as_float(payload.get("pe_percentile_5y"))
    percentile_10y = _as_float(payload.get("pe_percentile_10y"))
    raw = valuation_factor.get("raw")
    if pe_ttm is None or percentile_10y is None or not isinstance(raw, dict):
        return
    proxy_periods = list(payload.get("pe_percentile_proxy_periods") or [])
    percentile_sources = dict(payload.get("pe_percentile_sources") or {})
    if percentile_1y is None:
        percentile_1y = percentile_10y
        percentile_sources["1y"] = "proxy_from_danjuan_10y_percentile"
        proxy_periods.append("1y")
    if percentile_5y is None:
        percentile_5y = percentile_10y
        percentile_sources["5y"] = "proxy_from_danjuan_10y_percentile"
        proxy_periods.append("5y")

    source = str(payload.get("source") or f"danjuan_funds:index_eva:{payload_code}")
    for legacy_key in (
        "eps_ttm",
        "eps_source_as_of",
        "price_source_as_of",
        "sample_counts",
        "multpl_pe_history_url",
        "multpl_pe_history_status",
    ):
        raw.pop(legacy_key, None)
    raw.update(
        {
            "pe_ttm": _round(pe_ttm),
            "pe_percentile_1y": _round(percentile_1y),
            "pe_percentile_5y": _round(percentile_5y),
            "pe_percentile_10y": _round(percentile_10y),
            "pe_percentile_10y_kind": "pe_ttm_10y_percentile",
            "pe_ttm_percentiles": {
                "1y": _round(percentile_1y),
                "5y": _round(percentile_5y),
                "10y": _round(percentile_10y),
            },
            "pe_percentile_sources": percentile_sources,
            "pe_percentile_sample_counts": payload.get("pe_percentile_sample_counts"),
            "pe_percentile_proxy_periods": sorted(set(proxy_periods)),
            "forward_pe_percentile_10y": _round(percentile_10y),
            "pe_median": _round(payload.get("pe_median"), 4),
            "pe_opportunity": _round(payload.get("pe_opportunity"), 4),
            "pe_danger": _round(payload.get("pe_danger"), 4),
            "pe_history_monthly": payload.get("pe_history_monthly"),
            "pe_history_raw_sample_count": payload.get("pe_history_raw_sample_count"),
            "pe_history_monthly_sample_count": payload.get("pe_history_monthly_sample_count"),
            "pe_history_start_date": payload.get("pe_history_start_date"),
            "pe_history_end_date": payload.get("pe_history_end_date"),
            "danjuan_source_as_of": payload.get("sourceAsOf"),
            "danjuan_source_url": payload.get("source_url"),
            "danjuan_detail_api_url": payload.get("detail_api_url"),
            "danjuan_history_api_url": payload.get("history_api_url"),
            "danjuan_storage": payload.get("danjuan_storage"),
            "source": source,
            "source_url": payload.get("source_url"),
            "method": (
                f"{payload_code} PE(TTM) and 10-year PE percentile are published by Danjuan Funds; "
                "1-year/5-year percentiles use matching detail fields when present, otherwise are "
                "computed from Danjuan PE history; missing history falls back to the 10-year "
                "percentile and is marked in pe_percentile_sources; MySQL is read first with a "
                "30-day TTL"
            ),
        }
    )
    if index_key == "NDX":
        raw["ndx_valuation_version"] = NDX_VALUATION_VERSION

    valuation_factor.update(
        {
            "score": _clamp_score(percentile_10y),
            "valid": True,
            "quality": "B+",
            "source": source,
            "sourceAsOf": payload.get("sourceAsOf"),
            "note": f"{index_key} TTM PE 与近10年真实 PE 分位来自蛋卷基金。",
            "pe_percentile_note": "蛋卷基金按指数近10年 PE(TTM) 历史计算的真实 PE 分位。",
            "forward_pe_percentile_source": "danjuan:trailing_pe_10y_percentile_proxy_for_forward_pe",
            "forward_pe_percentile_quality": "B",
            "forward_pe_percentile_note": "MacroMicro Forward PE 历史序列不可用(需订阅)，使用蛋卷 trailing PE 10年分位作为代理",
        }
    )


def _mark_danjuan_fallback(
    valuation_factor: dict[str, Any],
    payload: Any,
) -> None:
    if not isinstance(payload, dict):
        return
    if payload.get("provider") == "danjuan_funds" and payload.get("success"):
        return
    raw = valuation_factor.get("raw")
    if not isinstance(raw, dict):
        return
    raw.update(
        {
            "danjuan_storage": "fallback",
            "danjuan_error": payload.get("danjuan_error") or payload.get("error"),
        }
    )


def _merge_macromicro_forward_pe(
    index_key: str,
    valuation_factor: dict[str, Any],
) -> None:
    snapshot = MACROMICRO_FORWARD_PE.get(index_key)
    raw = valuation_factor.get("raw")
    if not isinstance(snapshot, dict) or not isinstance(raw, dict):
        return
    forward_pe = _as_float(snapshot.get("value"))
    if forward_pe is None:
        return

    forward_source = str(snapshot.get("source") or "")
    forward_source_as_of = str(snapshot.get("as_of") or "")
    forward_source_url = str(snapshot.get("source_url") or "")
    raw.update(
        {
            "forward_pe": _round(forward_pe),
            "forward_pe_method": "published_macromicro_series_snapshot",
            "forward_pe_quality": "B+",
            "forward_pe_source": forward_source,
            "forward_pe_source_as_of": forward_source_as_of,
            "forward_pe_source_url": forward_source_url,
        }
    )
    raw.pop("forward_pe_status", None)

    valuation_factor.update(
        {
            "forward_pe_source": forward_source,
            "forward_pe_source_as_of": forward_source_as_of,
            "forward_pe_source_url": forward_source_url,
        }
    )
    current_source = str(valuation_factor.get("source") or "")
    if forward_source and forward_source not in current_source:
        valuation_factor["source"] = (
            f"{current_source}+{forward_source}" if current_source else forward_source
        )
    current_note = str(valuation_factor.get("note") or "").rstrip("。")
    valuation_factor["note"] = (
        f"{current_note}；Forward PE 使用 MacroMicro 发布值。"
        if current_note
        else "Forward PE 使用 MacroMicro 发布值。"
    )


def _merge_spx_forward_pe(
    index_key: str,
    valuation_factor: dict[str, Any],
    payload: Any,
) -> None:
    if index_key != "SPX" or not isinstance(payload, dict) or not payload.get("success"):
        return
    forward_pe = _as_float(payload.get("forward_pe"))
    raw = valuation_factor.get("raw")
    if forward_pe is None or not isinstance(raw, dict):
        return
    raw.update(
        {
            "forward_pe": _round(forward_pe),
            "forward_pe_source": payload.get("source"),
            "forward_pe_source_as_of": payload.get("sourceAsOf"),
            "forward_pe_source_url": payload.get("source_url"),
        }
    )
    current_source = str(valuation_factor.get("source") or "")
    forward_source = str(payload.get("source") or "")
    if forward_source and forward_source not in current_source:
        valuation_factor["source"] = f"{current_source}+{forward_source}" if current_source else forward_source
    valuation_factor["note"] = "估值越高越热；Forward PE 使用 SPY 官方 FY1 Price/Earnings。"


def _merge_ndx_qqq_pe_proxy(
    index_key: str,
    valuation_factor: dict[str, Any],
    payload: Any,
) -> None:
    if index_key != "NDX" or not isinstance(payload, dict) or not payload.get("success"):
        return
    trailing_pe = _as_float(payload.get("trailing_pe"))
    is_danjuan = (
        payload.get("provider") == "danjuan_funds"
        and payload.get("valuation_kind") == "pe_ttm_10y_percentile"
    )
    raw = valuation_factor.get("raw")
    if is_danjuan:
        return

    live_forward_pe = _as_float(payload.get("forward_pe"))
    forward_pe = trailing_pe * 0.85 if trailing_pe is not None else live_forward_pe
    forward_pe_method = (
        "derived_from_trailing_pe * 0.85"
        if trailing_pe is not None
        else "live_qqq_forward_pe"
        if live_forward_pe is not None
        else None
    )
    forward_pe_quality = "C" if trailing_pe is not None else "B" if live_forward_pe is not None else None
    price_percentile = _as_float(payload.get("qqq_price_percentile_10y"))
    if (
        trailing_pe is None
        and forward_pe is None
        and price_percentile is None
    ) or not isinstance(raw, dict):
        return

    qqq_pe_source = str(payload.get("actual_source") or "yahoo_finance:QQQ_quote_summary")
    price_source = str(
        payload.get("qqq_price_source")
        or "nasdaq_api:QQQ_10y_monthly_price_percentile_proxy"
    )
    source_parts = []
    if trailing_pe is not None or forward_pe is not None:
        source_parts.append(f"QQQ_etf_pe_proxy:{qqq_pe_source}")
    if price_percentile is not None:
        source_parts.append(price_source)
    source = "+".join(source_parts)
    percentiles = {"1y": None, "5y": None, "10y": _round(price_percentile)}
    raw.update(
        {
            "ndx_valuation_version": NDX_VALUATION_VERSION,
            "pe_ttm": _round(trailing_pe),
            "forward_pe": _round(forward_pe),
            "forward_pe_method": forward_pe_method,
            "forward_pe_quality": forward_pe_quality,
            "pe_percentile_10y": _round(price_percentile),
            "pe_percentile_10y_kind": (
                "price_percentile_at_constant_PE"
                if price_percentile is not None
                else None
            ),
            "pe_ttm_percentiles": percentiles,
            "forward_pe_percentile_10y": None,
            "qqq_pe_actual_source": payload.get("actual_source"),
            "qqq_pe_source_as_of": payload.get("sourceAsOf"),
            "qqq_pe_source_url": payload.get("source_url"),
            "qqq_trailing_pe_fallback": bool(payload.get("trailing_pe_fallback")),
            "qqq_trailing_pe_quality": payload.get("trailing_pe_quality"),
            "qqq_pe_error": payload.get("pe_error"),
            "trailing_pe_status": payload.get("trailing_pe_status"),
            "forward_pe_status": (
                "derived from sourced QQQ trailingPE with a disclosed 0.85 forward/trailing ratio"
                if trailing_pe is not None
                else payload.get("forward_pe_status")
            ),
            "qqq_price_percentile_10y": _round(price_percentile),
            "qqq_price_p25_10y": _round(payload.get("qqq_price_p25_10y")),
            "qqq_price_median_10y": _round(payload.get("qqq_price_median_10y")),
            "qqq_price_p75_10y": _round(payload.get("qqq_price_p75_10y")),
            "qqq_price_sample_count": payload.get("qqq_price_sample_count"),
            "qqq_price_sample_start_date": payload.get("qqq_price_sample_start_date"),
            "qqq_price_sample_end_date": payload.get("qqq_price_sample_end_date"),
            "qqq_price_current": payload.get("qqq_price_current"),
            "qqq_price_source": payload.get("qqq_price_source"),
            "qqq_price_source_url": payload.get("qqq_price_source_url"),
            "source": source,
            "method": (
                "QQQ trailing PE comes from live ETF fields or the last verified Yahoo snapshot; "
                "forward PE = trailing PE * 0.85 "
                "(derived estimate, quality C). Multpl Nasdaq-100 PE history is HTTP 404, "
                "so the 10y percentile remains the current QQQ price rank among official "
                "Nasdaq monthly closes, labeled price_percentile_at_constant_PE"
            ),
        }
    )
    valid = price_percentile is not None
    forward_pe_note = (
        f"Derived estimate: QQQ trailing PE {_round(trailing_pe)} × 0.85 = {_round(forward_pe)}; "
        f"not a directly reported forward PE. Trailing PE source: {qqq_pe_source}"
        f"{' (last verified snapshot)' if payload.get('trailing_pe_fallback') else ''}."
        if trailing_pe is not None
        else "QQQ trailing PE was unavailable; using the live forward PE field when present."
    )
    pe_percentile_note = (
        "QQQ 10-year monthly price percentile proxy at the current trailing-PE context; "
        "this is not a historical NDX PE percentile because a reproducible component-EPS "
        "history is unavailable."
    )
    if price_percentile is not None:
        note = (
            "QQQ价格分位代理，非真实PE分位；Multpl Nasdaq-100 PE 月频页面 HTTP 404，"
            "FRED 无 Nasdaq-100 EPS/PE 序列。"
        )
        if trailing_pe is not None or forward_pe is not None:
            note += " QQQ trailing PE 来自真实行情；Forward PE 按 trailing PE × 0.85 推导；历史分位仍使用价格代理。"
    else:
        note = (
            "QQQ 当前 PE 字段已获取，但 Multpl Nasdaq-100 PE 历史页面为 HTTP 404，"
            "且 QQQ 10 年价格历史不可用；历史分位保持 null。"
        )
    valuation_factor.update(
        {
            "score": _clamp_score(price_percentile) if valid else None,
            "valid": valid,
            "quality": "C" if valid else "F",
            "source": source,
            "sourceAsOf": payload.get("qqq_price_source_as_of") or payload.get("sourceAsOf"),
            "note": note,
            "forward_pe_note": forward_pe_note,
            "pe_percentile_note": pe_percentile_note,
        }
    )


def _factor_trend(index_key: str, closes: Sequence[float], source_as_of: str | None = None, stale: bool = False) -> dict[str, Any]:
    score = 50.0
    current_return = None
    samples: list[float] = []
    method = "unavailable"
    source = f"yahoo_finance:{index_key}_10y_daily"
    if len(closes) >= 126:
        current_return = (closes[-1] / closes[-126] - 1.0) * 100.0
        samples = _rolling_pct_changes(closes, 125)
        score = _percentile_rank(current_return, samples)
        method = "10y_125d_return_percentile"
    return {
        "score": _clamp_score(score),
        "weight": WEIGHTS["trend"],
        "valid": current_return is not None and bool(samples),
        "quality": "A",
        "source": source,
        "sourceAsOf": source_as_of,
        "stale": stale,
        "label": "趋势",
        "raw": {
            "return_125d_pct": _round(current_return),
            "sample_count": len(samples),
            "source": source,
            "method": method,
        },
        "note": "指数 125 日收益在过去 10 年中的分位越高，趋势越热。",
    }


def _factor_breadth(index_key: str, breadth_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if index_key in {"SPX", "NDX"} and isinstance(breadth_payload, dict) and breadth_payload.get("success"):
        above_200dma_pct = _as_float(breadth_payload.get("above_200dma_pct"))
        source = breadth_payload.get("source")
        quality = breadth_payload.get("quality") or "A-"
        source_as_of = _as_date10(breadth_payload.get("date"))
        coverage_fields = _breadth_coverage_fields(index_key, breadth_payload.get("sample_count"))
        is_ndx = index_key == "NDX"
        return {
            "score": _clamp_score(above_200dma_pct),
            "weight": WEIGHTS["breadth"],
            "valid": above_200dma_pct is not None,
            "quality": quality,
            "source": source,
            "sourceAsOf": source_as_of,
            "stale": _payload_is_stale(breadth_payload),
            "label": "市场宽度",
            "raw": {
                "above_200dma_pct": _round(above_200dma_pct),
                "above_count": breadth_payload.get("above_count"),
                "sample_count": breadth_payload.get("sample_count"),
                "universe_count": breadth_payload.get("universe_count"),
                **coverage_fields,
                "source": source,
                "holdings_date": breadth_payload.get("date"),
                "method": breadth_payload.get("method") or "成分股站上200日均线比例*100",
                "budget_exhausted": bool(breadth_payload.get("budget_exhausted")),
                "partial": bool(breadth_payload.get("partial")),
            },
            "note": (
                BREADTH_NDX_NOTE
                if is_ndx
                else "SPY ETF 持仓穿透近似 S&P 500 成分股；样本越多，宽度越接近完整指数。"
            ),
        }

    inputs = DEV_BREADTH_INPUTS.get(index_key, {})
    above_200dma_pct = _as_float(inputs.get("above_200dma_pct"))
    index_name = INDEXES.get(index_key, {}).get("name", index_key)
    return {
        "score": _clamp_score(above_200dma_pct),
        "weight": WEIGHTS["breadth"],
        "valid": above_200dma_pct is not None,
        "quality": "C",
        "source": inputs.get("source"),
        "sourceAsOf": None,
        "label": "市场宽度",
        "raw": {
            "above_200dma_pct": _round(above_200dma_pct),
            **_breadth_coverage_fields(index_key, inputs.get("sample_count")),
            "source": inputs.get("source"),
            "method": "成分股站上200日均线比例*100",
        },
        "note": f"{index_name} 宽度为开发样例；正式上线需替换为授权成分股宽度数据。",
    }


def _factor_volatility(
    current_vix: float,
    vix_closes: Sequence[float],
    source_as_of: str | None = None,
    stale: bool = False,
    source: str = "yahoo_finance:VIX_5y",
) -> dict[str, Any]:
    cached_vix = _read_vix_percentile(source_as_of)
    if cached_vix:
        return _volatility_factor_from_vix_row(cached_vix, stale)

    score = 50.0
    vix_percentile = None
    sample = [v for v in vix_closes[-1260:] if v is not None and math.isfinite(float(v))]
    if sample:
        vix_percentile = _percentile_rank(current_vix, sample)
        score = 100.0 - vix_percentile
    if vix_percentile is not None:
        snapshot_date = _as_date10(source_as_of) or _now_bj().date().isoformat()
        _write_vix_percentile(snapshot_date, current_vix, float(vix_percentile), source)
    return {
        "score": _clamp_score(score),
        "weight": WEIGHTS["volatility"],
        "valid": bool(sample),
        "quality": "A",
        "source": source,
        "sourceAsOf": source_as_of,
        "stale": stale,
        "label": "波动",
        "raw": {
            "vix_current": _round(current_vix),
            "vix_percentile_5y": _round(vix_percentile),
            "sample_count": len(sample),
            "source": source,
            "method": "100 - VIX过去5年分位",
        },
        "note": "隐含波动越低，风险偏好越热。",
    }


def _series_values(series_payload: Any) -> list[float]:
    if not isinstance(series_payload, dict):
        return []
    rows = series_payload.get("observations")
    if not isinstance(rows, list):
        return []
    values = [_as_float(row.get("value")) for row in rows if isinstance(row, dict)]
    return [value for value in values if value is not None and value >= 0]


def _latest_series_row(series_payload: Any) -> dict[str, Any] | None:
    if not isinstance(series_payload, dict):
        return None
    rows = series_payload.get("observations")
    if not isinstance(rows, list):
        return None
    for row in reversed(rows):
        if not isinstance(row, dict):
            continue
        value = _as_float(row.get("value"))
        date = str(row.get("date") or "").strip()
        if value is not None and date:
            return {"date": date, "value": value}
    return None


def _dev_credit_component(reason: str | None = None) -> dict[str, Any]:
    fallback = {
        "label": "信用风险",
        "direction": "利差越窄越贪婪",
        **DEV_SENTIMENT_INPUTS["credit_risk"],
        "quality": "C",
        "sourceAsOf": None,
    }
    if reason:
        fallback["raw"] = f"{fallback['raw']}；FRED不可用：{reason[:100]}"
    fallback["is_fallback"] = True
    return fallback


def _factor_credit_risk(credit_payload: Any) -> dict[str, Any]:
    if not isinstance(credit_payload, dict) or not credit_payload.get("success"):
        reason = None
        if isinstance(credit_payload, dict):
            errors = credit_payload.get("errors")
            reason = "; ".join(f"{k}:{v}" for k, v in errors.items()) if isinstance(errors, dict) else str(credit_payload.get("error") or "")
        return _dev_credit_component(reason or "payload unavailable")

    series = credit_payload.get("series") if isinstance(credit_payload.get("series"), dict) else {}
    parts = []
    details: dict[str, Any] = {}
    weighted_scores: list[tuple[float, float]] = []
    source_labels: list[str] = []
    source_dates: list[str] = []
    for key, weight, label in (("hy_oas", 0.7, "HY OAS"), ("ig_oas", 0.3, "IG OAS")):
        series_payload = series.get(key) if isinstance(series, dict) else None
        latest = _latest_series_row(series_payload)
        values = _series_values(series_payload)
        if not latest or not values:
            continue
        pct = _percentile_rank(float(latest["value"]), values)
        score = 100.0 - pct
        weighted_scores.append((score, weight))
        source = str(series_payload.get("source") or "fred") if isinstance(series_payload, dict) else "fred"
        source_dates.append(str(latest["date"]))
        if source in {"fred_api", "fred_graph_csv"}:
            source_labels.append(f"{source}:{key}")
        else:
            source_labels.append(source)
        details[key] = {
            "series_id": series_payload.get("series_id") if isinstance(series_payload, dict) else None,
            "latest_date": latest["date"],
            "latest_value": _round(float(latest["value"])),
            "percentile": _round(pct),
            "score": _round(score),
            "sample_count": len(values),
            "source": source,
        }
        parts.append(f"{label} {float(latest['value']):.2f}% · FRED可得样本分位{pct:.1f}")

    if not weighted_scores:
        return _dev_credit_component("no valid FRED observations")

    denom = sum(weight for _, weight in weighted_scores)
    score = sum(item_score * weight for item_score, weight in weighted_scores) / denom
    source_roots = [label.split(":", 1)[0] for label in source_labels]
    if source_roots and len(set(source_roots)) == 1:
        suffix = "+".join(label.split(":", 1)[1] if ":" in label else label for label in source_labels)
        source = f"{source_roots[0]}:{suffix}"
    else:
        source = "+".join(source_labels) if source_labels else "fred_api:hy_oas+ig_oas"
    return {
        "label": "信用风险",
        "score": _clamp_score(score),
        "raw": "；".join(parts),
        "source": source,
        "sourceAsOf": max(source_dates) if source_dates else None,
        "direction": "利差越窄越贪婪",
        "quality": "A-",
        "details": details,
        "is_fallback": False,
    }


def _factor_safe_asset_preference(safe_asset_payload: Any) -> dict[str, Any]:
    series = (
        safe_asset_payload.get("series")
        if isinstance(safe_asset_payload, dict) and isinstance(safe_asset_payload.get("series"), dict)
        else {}
    )
    component_specs = (
        ("yield_curve", 0.6, False, "10Y-2Y 利差"),
        ("tips_real_yield", 0.4, True, "10Y TIPS 实际收益率"),
    )
    weighted_scores: list[tuple[float, float]] = []
    details: dict[str, Any] = {}
    source_labels: list[str] = []
    source_dates: list[str] = []
    raw_parts: list[str] = []

    for key, weight, invert, label in component_specs:
        series_payload = series.get(key) if isinstance(series, dict) else None
        latest = _latest_series_row(series_payload)
        rows = (
            series_payload.get("observations")
            if isinstance(series_payload, dict) and isinstance(series_payload.get("observations"), list)
            else []
        )
        values = [
            value
            for row in rows
            if isinstance(row, dict)
            and (value := _as_float(row.get("value"))) is not None
        ]
        if not latest or not values:
            continue

        percentile = _percentile_rank(float(latest["value"]), values)
        component_score = 100.0 - percentile if invert else percentile
        source_root = str(series_payload.get("source") or "fred_api")
        series_id = str(series_payload.get("series_id") or SAFE_ASSET_FRED_SERIES[key])
        weighted_scores.append((component_score, weight))
        source_labels.append(f"{source_root}:{series_id}")
        source_dates.append(str(latest["date"]))
        raw_parts.append(f"{label} {float(latest['value']):.2f}%")
        details[key] = {
            "series_id": series_id,
            "latest_date": latest["date"],
            "latest_value": _round(float(latest["value"])),
            "percentile_5y": _round(percentile),
            "score": _round(component_score),
            "weight": weight,
            "source": source_root,
            "sample_count": len(values),
        }

    if not weighted_scores:
        reason = ""
        if isinstance(safe_asset_payload, dict):
            errors = safe_asset_payload.get("errors")
            if isinstance(errors, dict):
                reason = "；".join(f"{key}:{value}" for key, value in errors.items())
        return {
            "label": "安全资产偏好",
            "score": 50.0,
            "valid": True,
            "raw": "FRED 利率代理暂不可用，使用中性参考值",
            "source": "reference_only",
            "sourceAsOf": None,
            "direction": "收益率曲线越正常、TIPS实际收益率越低，风险偏好越高",
            "quality": "C",
            "details": {"error": reason[:200] or "FRED series unavailable"},
            "is_fallback": True,
            "note": "FRED 暂时不可用；中性值为降级参考，非生产级预测。",
        }

    total_weight = sum(weight for _, weight in weighted_scores)
    score = sum(component_score * weight for component_score, weight in weighted_scores) / total_weight
    source_roots = [source.split(":", 1)[0] for source in source_labels]
    if len(set(source_roots)) == 1:
        series_ids = "+".join(source.split(":", 1)[1] for source in source_labels)
        source = f"{source_roots[0]}:{series_ids}"
    else:
        source = "+".join(source_labels)
    complete = len(weighted_scores) == len(component_specs)
    return {
        "label": "安全资产偏好",
        "score": _clamp_score(score),
        "valid": True,
        "raw": "；".join(raw_parts),
        "source": source,
        "sourceAsOf": min(source_dates) if source_dates else None,
        "direction": "收益率曲线越正常、TIPS实际收益率越低，风险偏好越高",
        "quality": "A" if complete else "B",
        "details": details,
        "is_fallback": not complete,
        "note": (
            "T10Y2Y 分位计 60%，DFII10 反向分位计 40%；负利差与较高实际收益率代表更强避险偏好。"
            if complete
            else "仅一个 FRED 代理可用，按可用项归一化计分。"
        ),
    }


def _factor_options_sentiment(pcr_payload: Any) -> dict[str, Any]:
    if isinstance(pcr_payload, dict) and pcr_payload.get("success"):
        pcr_ratio = _as_float(pcr_payload.get("pcr_ratio"))
        if pcr_ratio is not None:
            score = _as_float(pcr_payload.get("temperature_score"))
            if score is None:
                history = pcr_payload.get("history")
                score = pcr_to_temperature_score(pcr_ratio, history if isinstance(history, list) else [])
            return {
                "label": "期权情绪",
                "score": _clamp_score(score) if score is not None else None,
                "raw": f"Total PCR {pcr_ratio:.2f}；5日EMA {pcr_payload.get('pcr_5d_ema')}",
                "source": pcr_payload.get("source") or "cboe_daily",
                "sourceAsOf": _as_date10(pcr_payload.get("date")),
                "direction": "Put/Call 越低越贪婪，越高越恐慌",
                "quality": pcr_payload.get("quality") or "A-",
                "details": {
                    "date": pcr_payload.get("date"),
                    "pcr_ratio": _round(pcr_ratio),
                    "pcr_5d_ema": pcr_payload.get("pcr_5d_ema"),
                    "total_put_volume": pcr_payload.get("total_put_volume"),
                    "total_call_volume": pcr_payload.get("total_call_volume"),
                    "history_sample_count": pcr_payload.get("history_sample_count"),
                    "score_method": pcr_payload.get("score_method"),
                    "note": pcr_payload.get("note"),
                },
                "is_fallback": bool(pcr_payload.get("is_fallback")),
                "stale": _payload_is_stale(pcr_payload),
            }

    fallback = {
        "label": "期权情绪",
        "direction": "看跌需求越低越贪婪",
        **DEV_SENTIMENT_INPUTS["options_sentiment"],
    }
    fallback["is_fallback"] = True
    fallback["quality"] = "C"
    fallback["sourceAsOf"] = None
    return fallback


def _factor_drawdown(
    index_key: str,
    history: list[dict[str, Any]],
    current_price: float,
    source_as_of: str | None = None,
    stale: bool = False,
) -> dict[str, Any]:
    source = f"yahoo_finance:{index_key}_10y_max_drawdown"
    scored_history: list[tuple[str, float]] = []
    for row in history:
        close = _as_float(row.get("close"))
        if close is not None and close > 0:
            scored_history.append((str(row.get("date") or ""), close))
    if scored_history:
        last_date = scored_history[-1][0]
        scored_history[-1] = (last_date, current_price)

    peak_date = None
    peak_value = None
    drawdown_pct = None
    score = 50.0
    if scored_history:
        peak_date, peak_value = max(scored_history, key=lambda item: item[1])
        if peak_value and peak_value > 0:
            drawdown_pct = (current_price / peak_value - 1.0) * 100.0
            score = 100.0 * max(0.0, 1.0 + drawdown_pct / 20.0)
    return {
        "score": _clamp_score(score),
        "weight": WEIGHTS["drawdown"],
        "valid": drawdown_pct is not None,
        "quality": "A",
        "source": source,
        "sourceAsOf": source_as_of,
        "stale": stale,
        "label": "回撤",
        "raw": {
            "current_price": _round(current_price),
            "peak_date": peak_date,
            "peak_value": _round(peak_value),
            "drawdown_pct": _round(drawdown_pct),
            "status": "进行中" if drawdown_pct is not None and drawdown_pct < 0 else "创新高",
            "source": source,
            "method": "100*max(0, 1 + 10y Drawdown/20%)",
        },
        "note": "越接近 10 年高点越热；当前回撤达到 20% 或以上时该项为 0。",
    }


def _normalize_factor_weights(factors: dict[str, dict[str, Any]]) -> None:
    valid_keys = [
        key
        for key, factor in factors.items()
        if factor.get("valid", True) and _as_float(factor.get("score")) is not None
    ]
    valid_weight = sum(WEIGHTS[key] for key in valid_keys)
    for key, factor in factors.items():
        if key in valid_keys and valid_weight > 0:
            factor["weight"] = WEIGHTS[key] / valid_weight
        else:
            factor["score"] = None
            factor["weight"] = 0.0


def _weighted_temperature(factors: dict[str, dict[str, Any]]) -> float:
    total = 0.0
    valid_weight = 0.0
    for factor in factors.values():
        score = _as_float(factor.get("score"))
        if factor.get("valid", True) and score is not None:
            weight = _as_float(factor.get("weight")) or 0.0
            valid_weight += weight
            total += score * weight
    if valid_weight <= 0:
        return 50.0
    return _clamp_score(total / valid_weight)


def _add_contributions(factors: dict[str, dict[str, Any]]) -> None:
    for factor in factors.values():
        score = _as_float(factor.get("score"))
        weight = _as_float(factor.get("weight"))
        factor["contribution"] = _round(score * weight, 4) if score is not None and weight is not None else None


_QUALITY_RANK = {"A": 5, "A-": 4, "B+": 3, "B": 2, "B-": 2, "C": 1, "D": 0, "F": -1}
_QUALITY_LABEL_BY_RANK = {5: "A", 4: "A-", 3: "B+", 2: "B", 1: "C", 0: "D", -1: "F"}
_SOURCE_ROOTS = (
    "yahoo_finance",
    "mirror_us_daily",
    "manual_sp500_eps",
    "danjuan_funds",
    "fred_api",
    "fred_graph_csv",
    "spy_etf",
    "cboe_daily",
    "dev_sample",
)


def _factor_sources(item: dict[str, Any]) -> list[str]:
    sources: list[str] = []
    source = item.get("source")
    if source:
        sources.append(str(source))
    raw = item.get("raw")
    if isinstance(raw, dict) and raw.get("source"):
        sources.append(str(raw["source"]))
    return sources


def _uses_dev_sample(item: dict[str, Any]) -> bool:
    quality = str(item.get("quality") or "").lower()
    return "dev_sample" in quality or any("dev_sample" in source.lower() for source in _factor_sources(item))


def _compute_quality_grade(factors: dict[str, dict[str, Any]]) -> str:
    if not factors:
        return "D"

    items = [factor for factor in factors.values() if isinstance(factor, dict)]
    if not items:
        return "D"
    if any(factor.get("valid") is False for factor in items):
        return "F"
    if any(_uses_dev_sample(factor) for factor in items):
        return "D"
    ranks = [
        _QUALITY_RANK.get(str(factor.get("quality") or "").strip().upper(), 0)
        for factor in items
    ]
    return _QUALITY_LABEL_BY_RANK.get(min(ranks), "D")


def _source_roots(source: Any) -> list[str]:
    text = str(source or "").strip()
    if not text:
        return []
    roots = [root for root in _SOURCE_ROOTS if root in text]
    if roots:
        return roots
    return [text.split(":", 1)[0]]


def _add_unique(values: list[str], value: Any) -> None:
    text = str(value or "").strip()
    if text and text not in values:
        values.append(text)


def _collect_snapshot_sources(factors: dict[str, dict[str, Any]], sentiment: dict[str, Any]) -> list[str]:
    sources: list[str] = []
    for factor in factors.values():
        for source in _factor_sources(factor):
            _add_unique(sources, source)
    components = sentiment.get("components")
    if isinstance(components, list):
        for item in components:
            if isinstance(item, dict):
                _add_unique(sources, item.get("source"))
    return sources


def _add_source_as_of(source_as_of_map: dict[str, str], source: Any, source_as_of: Any) -> None:
    as_of = _as_date10(source_as_of)
    if not as_of:
        return
    for root in _source_roots(source):
        current = source_as_of_map.get(root)
        if current is None or as_of > current:
            source_as_of_map[root] = as_of


def _collect_source_as_of_map(factors: dict[str, dict[str, Any]], sentiment: dict[str, Any]) -> dict[str, str]:
    source_as_of_map: dict[str, str] = {}
    for factor in factors.values():
        _add_source_as_of(source_as_of_map, factor.get("source"), factor.get("sourceAsOf"))
    components = sentiment.get("components")
    if isinstance(components, list):
        for item in components:
            if isinstance(item, dict):
                _add_source_as_of(source_as_of_map, item.get("source"), item.get("sourceAsOf"))
    return source_as_of_map


def _payload_is_stale(payload: Any) -> bool:
    return isinstance(payload, dict) and bool(payload.get("_stale") or payload.get("stale") or payload.get("isStale"))


def _factor_is_stale(item: dict[str, Any]) -> bool:
    return bool(item.get("_stale") or item.get("stale") or item.get("isStale"))


def _build_sentiment(
    trend_factor: dict[str, Any],
    breadth_factor: dict[str, Any],
    volatility_factor: dict[str, Any],
    credit_risk_factor: dict[str, Any] | None = None,
    options_sentiment_factor: dict[str, Any] | None = None,
    safe_asset_preference_factor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    component_defs = {
        "market_momentum": {
            "label": "市场动量",
            "score": trend_factor.get("score"),
            "raw": f"125日收益分位 {trend_factor.get('score')}",
            "source": trend_factor.get("source") or "yahoo_finance:index_10y_daily",
            "sourceAsOf": trend_factor.get("sourceAsOf"),
            "stale": _factor_is_stale(trend_factor),
            "direction": "越高越贪婪",
            "quality": trend_factor.get("quality") or "A",
        },
        "market_breadth": {
            "label": "市场宽度",
            "score": breadth_factor.get("score"),
            "raw": f"站上200日均线比例 {breadth_factor.get('raw', {}).get('above_200dma_pct')}%",
            "source": breadth_factor.get("source") or breadth_factor.get("raw", {}).get("source"),
            "sourceAsOf": breadth_factor.get("sourceAsOf"),
            "stale": _factor_is_stale(breadth_factor),
            "direction": "越高越贪婪",
            "quality": breadth_factor.get("quality") or "A-",
            "note": "站上200日均线比例 >70% 视为做多情绪，<30% 视为做空情绪。",
        },
        "volatility": {
            "label": "波动率",
            "score": volatility_factor.get("score"),
            "raw": f"100-VIX五年分位 {volatility_factor.get('score')}",
            "source": volatility_factor.get("source") or "yahoo_finance:VIX_5y",
            "sourceAsOf": volatility_factor.get("sourceAsOf"),
            "stale": _factor_is_stale(volatility_factor),
            "direction": "越低波动越贪婪",
            "quality": volatility_factor.get("quality") or "A",
        },
        "options_sentiment": {
            **(
                options_sentiment_factor
                or {
                    "label": "期权情绪",
                    "direction": "看跌需求越低越贪婪",
                    **DEV_SENTIMENT_INPUTS["options_sentiment"],
                    "quality": "C",
                    "sourceAsOf": None,
                    "is_fallback": True,
                }
            ),
        },
        "credit_risk": {
            **(credit_risk_factor or _dev_credit_component("not fetched")),
        },
        "safe_asset_preference": {
            **(
                safe_asset_preference_factor
                or _factor_safe_asset_preference({"errors": {"safe_asset": "not fetched"}})
            ),
        },
    }
    components = []
    total = 0.0
    valid_weight = 0.0
    for key, weight in SENTIMENT_WEIGHTS.items():
        item = component_defs[key]
        score = _as_float(item.get("score"))
        is_dev_sample = _uses_dev_sample(item)
        valid = score is not None and item.get("valid") is not False and not is_dev_sample
        quality = "F" if is_dev_sample else item.get("quality")
        note = item.get("note")
        if is_dev_sample and not note:
            note = "样例数据，不参与生产情绪评分"
        if valid:
            valid_weight += weight
            total += _clamp_score(score) * weight
        components.append(
            {
                "key": key,
                "label": item["label"],
                "score": _clamp_score(score) if valid else None,
                "weight": weight,
                "valid": valid,
                "raw": item.get("raw"),
                "source": item.get("source"),
                "sourceAsOf": item.get("sourceAsOf"),
                "direction": item["direction"],
                "details": item.get("details"),
                "is_fallback": bool(item.get("is_fallback")),
                "stale": bool(item.get("stale")),
                "quality": quality,
                "note": note,
            }
        )

    score = _clamp_score(total / valid_weight) if valid_weight else 50.0
    component_map = {str(item["key"]): item for item in components}
    return {
        "score": score,
        "zone": _sentiment_zone(score),
        "components": components,
        "method": "0.25M + 0.20B + 0.20V + 0.15O + 0.10C + 0.10H",
        "method_version": METHOD_VERSION,
        "quality_grade": _compute_quality_grade(component_map),
    }


def _response_factors(index_key: str, factors: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    # Keep the legacy "breadth" alias for existing dashboard clients while
    # exposing the formula-disclosure name used by API consumers.
    return {
        "valuation": factors["valuation"],
        "trend": factors["trend"],
        "market_breadth": factors["breadth"],
        "breadth": factors["breadth"],
        "volatility": factors["volatility"],
        "drawdown": factors["drawdown"],
    }


def _error_detail(label: str, result: Any) -> str:
    if isinstance(result, Exception):
        return f"{label}: {type(result).__name__}: {str(result)[:160]}"
    if isinstance(result, dict):
        return f"{label}: {result.get('error') or result.get('detail') or 'success=false'}"
    return f"{label}: bad_result"


def _is_success(result: Any) -> bool:
    return isinstance(result, dict) and result.get("success") is True


def _yahoo_market_movement(snapshot: dict[str, Any]) -> dict[str, Any]:
    meta = snapshot.get("_raw_meta") if isinstance(snapshot.get("_raw_meta"), dict) else {}
    current_price = _as_float(meta.get("regularMarketPrice"))
    if current_price is None:
        current_price = _as_float(snapshot.get("price"))

    previous_close = _as_float(meta.get("previousClose"))
    if previous_close is None:
        # fetch_quote repairs Yahoo's range-dependent chartPreviousClose using
        # the actual previous daily bar. Prefer that normalized value.
        previous_close = _as_float(snapshot.get("previous_close"))
    if previous_close is None:
        previous_close = _as_float(snapshot.get("prev_close"))
    if previous_close is None:
        previous_close = _as_float(meta.get("regularMarketPreviousClose"))
    if previous_close is None:
        previous_close = _as_float(meta.get("chartPreviousClose"))

    valid = current_price is not None and previous_close is not None and previous_close != 0
    change = current_price - previous_close if valid else None
    change_pct = change / previous_close * 100.0 if valid and change is not None else None
    return {
        "valid": valid,
        "price": current_price,
        "previous_close": previous_close,
        "change": _round(change),
        "change_pct": _round(change_pct),
    }


@router.get("/spy-holdings")
async def spy_holdings():
    """Latest SPY ETF holdings from State Street daily xlsx."""
    payload = await fetch_spy_holdings()
    if not payload.get("success", True):
        return JSONResponse(status_code=503, content=payload)
    return payload


@router.get("/breadth")
async def breadth(
    index: str = Query("SPX", description="SPX or NDX"),
    limit: int = Query(BREADTH_TOP_N_SPX, ge=10, le=500, description="Top ETF holdings used for Yahoo MA200"),
):
    """SPX breadth from SPY holdings; NDX breadth from QQQ holdings."""
    index_key = (index or "SPX").strip().upper()
    if index_key not in INDEXES:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_index", "valid": sorted(INDEXES.keys())},
        )
    if index_key == "NDX":
        limit = min(limit, BREADTH_TOP_N_NDX)
    payload = await _get_breadth_factor_read_through(
        index_key,
        limit=limit,
        ttl_sec=SPY_BREADTH_TTL_SEC,
    )
    if payload.get("success"):
        payload = {**payload, "index": index_key}
        return payload

    factor = _factor_breadth(index_key)
    raw = factor.get("raw") if isinstance(factor.get("raw"), dict) else {}
    return {
        "success": True,
        "date": _now_bj().date().isoformat(),
        "breadth": _round(float(factor["score"]) / 100.0, 4),
        "above_200dma_pct": raw.get("above_200dma_pct"),
        "source": raw.get("source"),
        "quality": factor.get("quality", "C"),
        "method": raw.get("method"),
        "is_fallback": True,
    }


@router.get("/put-call-ratio")
async def put_call_ratio():
    """Latest Cboe total put/call ratio."""
    payload = await _fetch_pcr_cached(ttl_sec=PCR_TTL_SEC)
    if not payload.get("success"):
        return JSONResponse(status_code=503, content=payload)
    return payload


async def _assemble_snapshot(index_key: str) -> dict[str, Any] | JSONResponse:
    cfg = INDEXES[index_key]
    symbol = cfg["symbol"]

    (
        index_snapshot,
        index_history_payload,
        vix_payload,
        credit_spreads_payload,
        safe_asset_payload,
        breadth_payload,
        pcr_payload,
    ) = await asyncio.gather(
        _fetch_yahoo_cached(symbol, range_value="1d", ttl_sec=SNAPSHOT_TTL_SEC, timeout=8.0),
        _fetch_yahoo_cached(symbol, range_value="10y", ttl_sec=HISTORY_TTL_SEC, timeout=15.0),
        _fetch_vix_fred_cached(limit=1260, ttl_sec=VIX_FRED_TTL_SEC, timeout=10.0),
        _fetch_credit_spreads_cached(limit=1260, ttl_sec=CREDIT_SPREAD_TTL_SEC, timeout=10.0),
        _fetch_safe_asset_fred_cached(limit=1260, ttl_sec=SAFE_ASSET_FRED_TTL_SEC, timeout=10.0),
        _get_breadth_factor_read_through(
            index_key,
            limit=BREADTH_TOP_N_NDX if index_key == "NDX" else BREADTH_TOP_N_SPX,
            ttl_sec=SPY_BREADTH_TTL_SEC,
        ),
        _fetch_pcr_cached(ttl_sec=PCR_TTL_SEC),
        return_exceptions=True,
    )

    if _is_success(vix_payload):
        vix_snapshot = vix_payload
        vix_history_payload = vix_payload
    else:
        vix_snapshot, vix_history_payload = await asyncio.gather(
            _fetch_yahoo_cached(VIX_SYMBOL, range_value="1d", ttl_sec=SNAPSHOT_TTL_SEC, timeout=8.0),
            _fetch_yahoo_cached(VIX_SYMBOL, range_value="5y", ttl_sec=HISTORY_TTL_SEC, timeout=12.0),
            return_exceptions=True,
        )

    required = {
        "index_snapshot": index_snapshot,
        "index_history": index_history_payload,
        "vix_snapshot": vix_snapshot,
        "vix_history": vix_history_payload,
    }
    failed = [_error_detail(label, result) for label, result in required.items() if not _is_success(result)]
    if failed:
        return JSONResponse(
            status_code=503,
            content={
                "error": "us_temperature_data_unavailable",
                "detail": failed,
                "data_sources": [f"yahoo_finance:{index_key}_10y", f"fred_graph_csv:{VIX_FRED_SERIES_ID}", "yahoo_finance:VIX_5y"],
            },
        )

    history = _clean_history(index_history_payload.get("history"))  # type: ignore[union-attr]
    vix_history = _clean_history(vix_history_payload.get("history"))  # type: ignore[union-attr]
    expected_index_date = _history_source_as_of(history)
    if (
        expected_index_date
        and _history_source_as_of(vix_history) != expected_index_date
        and _is_success(vix_payload)
    ):
        yahoo_vix_snapshot, yahoo_vix_history_payload = await asyncio.gather(
            _fetch_yahoo_cached(VIX_SYMBOL, range_value="1d", ttl_sec=SNAPSHOT_TTL_SEC, timeout=8.0),
            _fetch_yahoo_cached(VIX_SYMBOL, range_value="5y", ttl_sec=HISTORY_TTL_SEC, timeout=12.0),
            return_exceptions=True,
        )
        if _is_success(yahoo_vix_snapshot) and _is_success(yahoo_vix_history_payload):
            yahoo_vix_history = _clean_history(yahoo_vix_history_payload.get("history"))
            if _history_source_as_of(yahoo_vix_history) == expected_index_date:
                vix_snapshot = yahoo_vix_snapshot
                vix_history_payload = yahoo_vix_history_payload
                vix_history = yahoo_vix_history

    current_vix = _current_price(vix_snapshot, vix_history)  # type: ignore[arg-type]
    if not history:
        return JSONResponse(
            status_code=503,
            content={"error": "index_history_unavailable", "detail": f"{index_key} price/history missing"},
        )
    if current_vix is None or not vix_history:
        return JSONResponse(
            status_code=503,
            content={"error": "vix_history_unavailable", "detail": "VIX price/history missing"},
        )

    yahoo_as_of = _history_source_as_of(history)
    yahoo_history_stale = _payload_is_stale(index_history_payload)
    yahoo_snapshot_stale = _payload_is_stale(index_snapshot)
    proxy_symbol = INDEX_HISTORY_PROXY.get(index_key)
    proxy_rows = _load_mirror_proxy_bars(index_key, yahoo_as_of)
    history, extend_meta = _extend_index_history_from_proxy(history, proxy_rows)
    resolved_as_of = _history_source_as_of(history)
    history_warnings, history_blocked = _index_series_refresh_problem(
        resolved_as_of=resolved_as_of,
        proxy_as_of=extend_meta.get("proxy_as_of"),
        yahoo_stale=yahoo_history_stale,
        extended=bool(extend_meta.get("extended")),
    )
    index_history_meta = {
        "yahooAsOf": yahoo_as_of,
        "asOf": resolved_as_of,
        "proxy": proxy_symbol,
        "proxyAsOf": extend_meta.get("proxy_as_of"),
        "anchorDate": extend_meta.get("anchor_date"),
        "extended": bool(extend_meta.get("extended")),
        "appended": int(extend_meta.get("appended") or 0),
        "warnings": history_warnings,
    }
    if history_blocked:
        return JSONResponse(
            status_code=503,
            content={
                "error": "us_temperature_index_history_stale",
                "detail": history_warnings,
                "index": index_key,
                "indexHistory": index_history_meta,
                "date": resolved_as_of,
            },
        )
    if index_key == "NDX" and not _ndx_breadth_verified(
        breadth_payload if isinstance(breadth_payload, dict) else None,
        resolved_as_of,
    ):
        reasons = ["ndx_breadth_stale_unverified"]
        breadth_date = None
        sample_count = None
        if isinstance(breadth_payload, dict):
            breadth_date = breadth_payload.get("date")
            sample_count = breadth_payload.get("sample_count")
            if breadth_payload.get("error"):
                reasons.append(str(breadth_payload.get("error")))
            if breadth_payload.get("detail"):
                reasons.append(str(breadth_payload.get("detail"))[:240])
        elif isinstance(breadth_payload, Exception):
            reasons.append(f"{type(breadth_payload).__name__}: {breadth_payload}")
        else:
            reasons.append("ndx_breadth_missing")
        _breadth_log(f"NDX breadth unverified; refusing snapshot ({'; '.join(reasons)})")
        return JSONResponse(
            status_code=503,
            content={
                "error": "us_temperature_breadth_stale",
                "detail": reasons,
                "index": index_key,
                "date": resolved_as_of,
                "breadth": {"date": breadth_date, "sample_count": sample_count},
            },
        )

    # 10 年历史过期时，1d 报价往往也是同一份旧缓存。接上 mirror 之后
    # 用序列自身的最后两根计算涨跌，避免把旧指数点位写回新交易日。
    if extend_meta.get("extended") and yahoo_snapshot_stale:
        current_price = _as_float(history[-1].get("close"))
        market_movement = _movement_from_history(history)
    else:
        current_price = _current_price(index_snapshot, history)  # type: ignore[arg-type]
        market_movement = None
    if current_price is None:
        return JSONResponse(
            status_code=503,
            content={"error": "index_history_unavailable", "detail": f"{index_key} price/history missing"},
        )

    closes = _history_with_current_close(history, current_price)
    vix_closes = _history_with_current_close(vix_history, current_vix)
    index_source_as_of = _history_source_as_of(history)
    vix_source_as_of = _history_source_as_of(vix_history)
    if index_key == "SPX":
        valuation_pe_payload = await _get_danjuan_index_valuation("SP500")
    else:
        valuation_pe_payload = await _fetch_qqq_pe_proxy_cached(source_as_of=index_source_as_of)
    # mirror 已经把指数序列接到最新交易日时，不再把 Yahoo 缓存的 _stale 传给因子。
    index_stale = (yahoo_history_stale or yahoo_snapshot_stale) and not extend_meta.get("extended")
    vix_stale = _payload_is_stale(vix_snapshot) or _payload_is_stale(vix_history_payload)
    vix_source = (
        vix_history_payload.get("source")
        if isinstance(vix_history_payload, dict) and vix_history_payload.get("source")
        else "yahoo_finance:VIX_5y"
    )

    latest_date = str(history[-1].get("date") or _now_bj().date().isoformat())[:10]
    if market_movement is None:
        market_movement = _yahoo_market_movement(index_snapshot)  # type: ignore[arg-type]
    factors = {
        "valuation": _factor_valuation(index_key, history, closes, current_price, index_source_as_of, index_stale),
        "trend": _factor_trend(index_key, closes, index_source_as_of, index_stale),
        "breadth": _factor_breadth(index_key, breadth_payload if isinstance(breadth_payload, dict) else None),
        "volatility": _factor_volatility(current_vix, vix_closes, vix_source_as_of, vix_stale, vix_source),
        "drawdown": _factor_drawdown(index_key, history, current_price, index_source_as_of, index_stale),
    }
    sample_years = _history_sample_years(history)
    if isinstance(factors["trend"].get("raw"), dict):
        factors["trend"]["raw"].update(
            {
                "sample_start_date": _as_date10(history[0].get("date")) if history else None,
                "sample_end_date": _as_date10(history[-1].get("date")) if history else None,
                "sample_years": sample_years,
            }
        )
    _mark_danjuan_fallback(factors["valuation"], valuation_pe_payload)
    _merge_danjuan_valuation(index_key, factors["valuation"], valuation_pe_payload)
    _merge_ndx_qqq_pe_proxy(index_key, factors["valuation"], valuation_pe_payload)
    _merge_macromicro_forward_pe(index_key, factors["valuation"])
    _apply_spx_forward_pe_gate(index_key, factors["valuation"])
    vix_date_passed = vix_source_as_of >= latest_date
    if not vix_date_passed:
        factors["volatility"].update(
            {
                "score": None,
                "valid": False,
                "stale": True,
                "note": "VIX 数据日期与快照日期不一致，该因子已短路。",
            }
        )
    if extend_meta.get("extended") and proxy_symbol:
        proxy_source = f"mirror_us_daily:{proxy_symbol}"
        for factor_key in ("trend", "drawdown"):
            factor = factors.get(factor_key)
            if not isinstance(factor, dict):
                continue
            factor["source"] = f"{factor.get('source') or ''}+{proxy_source}"
            raw = factor.get("raw")
            if isinstance(raw, dict) and raw.get("source"):
                raw["source"] = factor["source"]
    _normalize_factor_weights(factors)
    temperature = _weighted_temperature(factors)
    _add_contributions(factors)
    generated_at = _now_bj().isoformat(timespec="seconds")
    previous_close = _as_float(market_movement.get("previous_close"))
    daily_change = _as_float(market_movement.get("change"))
    daily_change_pct = _as_float(market_movement.get("change_pct"))
    factors["drawdown"]["raw"].update(
        {
            "previous_close": previous_close,
            "daily_change": daily_change,
            "daily_change_pct": daily_change_pct,
            "market_change_source": (
                "mirror_us_daily:proxy_return"
                if extend_meta.get("extended") and yahoo_snapshot_stale
                else "yahoo_v8_previous_close"
            ),
        }
    )
    vix_previous = _as_float(vix_snapshot.get("previous_close") or vix_snapshot.get("prev_close"))  # type: ignore[union-attr]
    vix_change = _round(current_vix - vix_previous) if vix_previous else None
    vix_change_pct = _round((current_vix / vix_previous - 1.0) * 100.0) if vix_previous else None
    valuation_raw = factors["valuation"]["raw"]
    credit_risk_factor = _factor_credit_risk(credit_spreads_payload)
    options_sentiment_factor = _factor_options_sentiment(pcr_payload)
    safe_asset_preference_factor = _factor_safe_asset_preference(safe_asset_payload)
    sentiment = _build_sentiment(
        factors["trend"],
        factors["breadth"],
        factors["volatility"],
        credit_risk_factor,
        options_sentiment_factor,
        safe_asset_preference_factor,
    )
    quality_grade = _compute_quality_grade(factors)
    invalid_factors = [key for key, factor in factors.items() if factor.get("valid") is False]
    valuation_missing = factors["valuation"].get("valid") is False
    sentiment_components = sentiment.get("components") if isinstance(sentiment.get("components"), list) else []
    upstream_payloads = (
        index_snapshot,
        index_history_payload,
        vix_snapshot,
        vix_history_payload,
        pcr_payload,
        breadth_payload,
        credit_spreads_payload,
        safe_asset_payload,
        valuation_pe_payload,
    )
    stale_retrieval = (
        any(_payload_is_stale(payload) for payload in upstream_payloads)
        or any(_factor_is_stale(factor) for factor in factors.values())
        or any(isinstance(item, dict) and _factor_is_stale(item) for item in sentiment_components)
    )
    is_stale = (
        any(_uses_dev_sample(factor) for factor in factors.values())
        or any(isinstance(item, dict) and _uses_dev_sample(item) for item in sentiment_components)
        or stale_retrieval
        or not vix_date_passed
        or bool(invalid_factors)
        or not market_movement["valid"]
    )
    data_sources = _collect_snapshot_sources(factors, sentiment)
    snapshot_source = " + ".join(data_sources)
    source_as_of_map = _collect_source_as_of_map(factors, sentiment)
    publishable = bool(market_movement["valid"]) and vix_date_passed and not invalid_factors
    temperature_label = "不可发布——估值因子缺失" if valuation_missing else _zone(temperature).get("label")
    retrieval_mode = "stale_fallback" if stale_retrieval else "realtime"

    response = {
        "index": index_key,
        "name": cfg["name"],
        "snapshot_id": f"{index_key.lower()}-{str(latest_date)[:10]}-{METHOD_VERSION.lower()}",
        "method_version": METHOD_VERSION,
        "methodVersion": METHOD_VERSION,
        "source": snapshot_source,
        "qualityGrade": quality_grade,
        "valid": bool(market_movement["valid"]),
        "publishable": publishable,
        "temperature": temperature,
        "temperature_label": temperature_label,
        "temperature_detail": {
            "score": f"{temperature:.1f}",
            "display": round(temperature),
            "band": _zone(temperature).get("key"),
        },
        "zone": _zone(temperature),
        "formula_disclosure": FORMULA_DISCLOSURE,
        "factors": _response_factors(index_key, factors),
        "level": _round(current_price),
        "daily_change": daily_change,
        "daily_change_pct": daily_change_pct,
        "spx_change": daily_change if index_key == "SPX" else None,
        "spx_change_pct": daily_change_pct if index_key == "SPX" else None,
        "ndx_change": daily_change if index_key == "NDX" else None,
        "ndx_change_pct": daily_change_pct if index_key == "NDX" else None,
        "valuation": {
            "pe_ttm": valuation_raw.get("pe_ttm"),
            "forward_pe": valuation_raw.get("forward_pe"),
            "source": valuation_raw.get("source"),
        },
        "percentiles": {
            "1y": valuation_raw.get("pe_ttm_percentiles", {}).get("1y"),
            "5y": valuation_raw.get("pe_ttm_percentiles", {}).get("5y"),
            "10y": valuation_raw.get("pe_ttm_percentiles", {}).get("10y"),
            "forward_pe_10y": valuation_raw.get("forward_pe_percentile_10y"),
        },
        "vix": {
            "value": _round(current_vix),
            "change": vix_change,
            "change_pct": vix_change_pct,
            "band": _vix_band(current_vix),
            "date": str((vix_history[-1].get("date") if vix_history else latest_date))[:10],
            "description": "VIX反映S&P 500期权隐含的未来约30天波动预期，不等于涨跌方向预测。",
        },
        "sentiment": sentiment,
        "date": str(latest_date)[:10],
        "indexHistory": index_history_meta,
        "generated_at": generated_at,
        "generatedAt": generated_at,
        "validated_at": None,
        "validatedAt": None,
        "validation": {"status": "NOT_VALIDATED", "note": ""},
        "validationStatus": "NOT_VALIDATED",
        "retrievalMode": retrieval_mode,
        "cacheAsOf": None,
        "data_sources": data_sources,
        "sourceAsOfMap": source_as_of_map,
        "dateGate": {
            "vix": {
                "actual": vix_source_as_of,
                "expected": latest_date,
                "passed": vix_date_passed,
            }
        },
        "quality_grade": quality_grade,
        "is_stale": is_stale,
        "isStale": is_stale,
        "sample": {
            "history_rows": len(history),
            "sample_years": sample_years,
            "vix_history_rows": len(vix_history),
        },
    }
    response["_cached"] = False
    response["_from_db"] = False
    return response


@router.get("/snapshot")
async def temperature_snapshot(
    index: str = Query("SPX", description="SPX or NDX"),
):
    """温度快照 — 当前温度分数和各因子得分。"""
    index_key = (index or "SPX").strip().upper()
    if index_key not in INDEXES:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_index", "valid": sorted(INDEXES.keys())},
        )

    factor_cache_key = f"{index_key}:{METHOD_VERSION}"
    db_hot = _cache_get(_DB_SNAPSHOT_HOT_CACHE, factor_cache_key, FACTOR_TTL_SEC)
    if db_hot is not None:
        db_hot["_cached"] = True
        db_hot["_from_db"] = True
        db_hot["retrievalMode"] = "db_cache"
        db_hot["cacheAsOf"] = _iso_timestamp(db_hot.get("generated_at"))
        return db_hot

    cached_snapshot = _read_temperature_snapshot(index_key)
    if cached_snapshot is not None:
        _cache_put(_DB_SNAPSHOT_HOT_CACHE, factor_cache_key, cached_snapshot)
        return cached_snapshot

    cached = _cache_get(_FACTOR_CACHE, factor_cache_key, FACTOR_TTL_SEC)
    if cached is not None:
        cached["_cached"] = True
        cached["_from_db"] = False
        cached["retrievalMode"] = "db_cache"
        cached["cacheAsOf"] = _iso_timestamp(cached.get("generated_at"))
        return cached

    response = await _assemble_snapshot(index_key)
    if isinstance(response, JSONResponse):
        return response

    _write_temperature_snapshot(response)
    db_hot_response = dict(response)
    db_hot_response["_cached"] = True
    db_hot_response["_from_db"] = True
    db_hot_response["retrievalMode"] = "db_cache"
    db_hot_response["cacheAsOf"] = _iso_timestamp(db_hot_response.get("generated_at"))
    _cache_put(_DB_SNAPSHOT_HOT_CACHE, factor_cache_key, db_hot_response)
    _cache_put(_FACTOR_CACHE, factor_cache_key, response)
    response["_cached"] = False
    response["_from_db"] = False
    return response


def temperature_cache_table_counts() -> dict[str, dict[str, Any]]:
    specs = {
        "us_temperature_snapshots": "`date`",
        "us_breadth_snapshots": "`date`",
        "us_pe_percentile": "as_of_month",
        "index_valuation_danjuan": "fetched_at",
        "us_vix_percentile": "`date`",
    }
    out: dict[str, dict[str, Any]] = {}
    for table, date_col in specs.items():
        try:
            row = _db_fetchone(
                f"SELECT COUNT(*) AS rows_count, MAX({date_col}) AS latest FROM {table}",
                (),
            )
            out[table] = {
                "rows": int(row.get("rows_count") or 0) if row else 0,
                "latest": _date_text(row.get("latest")) if row else None,
            }
        except Exception as ex:  # noqa: BLE001
            out[table] = {"error": str(ex)[:200]}
    return out


async def refresh_danjuan_pe_cache() -> dict[str, Any]:
    """Force-refresh NDX and SP500 Danjuan PE rows for cron/manual runs."""
    index_codes = ("NDX", "SP500")
    payloads = await asyncio.gather(
        *(
            _get_danjuan_index_valuation(index_code, force_refresh=True)
            for index_code in index_codes
        )
    )
    results: dict[str, Any] = {}
    ok = True
    for index_code, payload in zip(index_codes, payloads):
        success = bool(payload.get("success"))
        ok = ok and success
        results[index_code] = {
            "ok": success,
            "pe_ttm": _round(payload.get("trailing_pe"), 2),
            "pe_percentile": _round(payload.get("pe_percentile_10y"), 1),
            "source": payload.get("source"),
            "error": payload.get("error"),
        }
    row = _db_fetchone(
        "SELECT COUNT(*) AS rows_count, MAX(fetched_at) AS latest "
        "FROM index_valuation_danjuan WHERE index_code IN (%s, %s)",
        index_codes,
    )
    return {
        "ok": ok,
        "rows": int(row.get("rows_count") or 0) if row else 0,
        "latest": _iso_timestamp(row.get("latest")) if row else None,
        "results": results,
    }


async def refresh_temperature_cache(
    indexes: Sequence[str] | None = None,
    *,
    force: bool = True,
) -> dict[str, Any]:
    """Generate US temperature cache rows for cron/manual refresh."""
    _ensure_temperature_cache_tables()
    requested = [str(item or "").strip().upper() for item in (indexes or tuple(INDEXES))]
    results: dict[str, Any] = {}
    ok = True
    for index_key in requested:
        if index_key not in INDEXES:
            ok = False
            results[index_key] = {"ok": False, "error": "bad_index"}
            print(f"[us-temperature] skip index={index_key} error=bad_index", flush=True)
            continue
        print(f"[us-temperature] start index={index_key} force={force}", flush=True)
        if not force:
            cached = _read_temperature_snapshot(index_key)
            if cached is not None:
                results[index_key] = {
                    "ok": True,
                    "from_db": True,
                    "date": cached.get("date"),
                    "temperature": cached.get("temperature"),
                }
                print(
                    f"[us-temperature] done index={index_key} ok=true from_db=true date={cached.get('date')}",
                    flush=True,
                )
                continue
        response = await _assemble_snapshot(index_key)
        if isinstance(response, JSONResponse):
            ok = False
            detail = None
            try:
                detail = json.loads(response.body.decode("utf-8"))
            except Exception:  # noqa: BLE001
                detail = {"status_code": response.status_code}
            results[index_key] = {"ok": False, "detail": detail}
            error = detail.get("error") if isinstance(detail, dict) else "failed"
            print(f"[us-temperature] done index={index_key} ok=false error={error}", flush=True)
            continue
        _write_temperature_snapshot(response)
        _cache_put(_FACTOR_CACHE, f"{index_key}:{METHOD_VERSION}", response)
        history_meta = response.get("indexHistory") if isinstance(response.get("indexHistory"), dict) else {}
        warnings = [str(item) for item in (history_meta.get("warnings") or [])]
        results[index_key] = {
            "ok": True,
            "from_db": False,
            "date": response.get("date"),
            "temperature": response.get("temperature"),
            "quality_grade": response.get("quality_grade"),
            "warnings": warnings,
            "yahoo_as_of": history_meta.get("yahooAsOf"),
            "proxy": history_meta.get("proxy"),
            "proxy_as_of": history_meta.get("proxyAsOf"),
        }
        print(
            f"[us-temperature] done index={index_key} ok=true date={response.get('date')} "
            f"temperature={response.get('temperature')}",
            flush=True,
        )
    warnings: list[str] = []
    for item in results.values():
        if not isinstance(item, dict):
            continue
        warnings.extend(str(warning) for warning in (item.get("warnings") or []))
        detail = item.get("detail")
        nested = detail.get("detail") if isinstance(detail, dict) else None
        if isinstance(nested, list):
            warnings.extend(str(warning) for warning in nested)
    return {
        "ok": ok,
        "method_version": METHOD_VERSION,
        "results": results,
        "warnings": warnings,
        "tables": temperature_cache_table_counts(),
    }


async def refresh_ndx_breadth(*, dry_run: bool = False, budget_sec: float | None = None) -> dict[str, Any]:
    """把 NDX 宽度算到最近可核实交易日。dry_run 不写 us_breadth_snapshots / 成员缓存。"""
    budget = BREADTH_BACKFILL_BUDGET_SEC if budget_sec is None else float(budget_sec)
    _breadth_log(f"NDX backfill start dry_run={dry_run} budget={budget:.0f}s")
    payload = await _fetch_qqq_breadth_factor_cached(
        limit=BREADTH_TOP_N_NDX,
        ttl_sec=SPY_BREADTH_TTL_SEC,
        force=True,
        persist=not dry_run,
        budget_sec=budget,
    )
    ok = bool(payload.get("success")) and _ndx_breadth_verified(payload, _now_bj().date().isoformat())
    if ok and dry_run:
        _breadth_log(
            "NDX dry-run would write "
            f"date={payload.get('date')} above_200dma_pct={payload.get('above_200dma_pct')} "
            f"sample={payload.get('sample_count')}"
        )
    elif ok:
        _write_breadth_snapshot("NDX", payload)
        _breadth_log(
            "NDX backfill wrote "
            f"date={payload.get('date')} above_200dma_pct={payload.get('above_200dma_pct')} "
            f"sample={payload.get('sample_count')}"
        )
    else:
        ok = False
        _breadth_log(
            "NDX backfill unverified "
            f"error={payload.get('error')} date={payload.get('date')} sample={payload.get('sample_count')}"
        )
    return {
        "ok": ok,
        "dry_run": dry_run,
        "date": payload.get("date"),
        "above_200dma_pct": payload.get("above_200dma_pct"),
        "sample_count": payload.get("sample_count"),
        "source": payload.get("source"),
        "error": None if ok else (payload.get("error") or "ndx_breadth_unverified"),
        "budget_exhausted": payload.get("budget_exhausted"),
        "ma200_stats": payload.get("ma200_stats"),
    }


@router.get("/credit-spreads")
async def credit_spreads(
    limit: int = Query(1260, ge=30, le=5000, description="Recent observations per series"),
):
    """FRED credit spreads used by the US temperature sentiment credit component."""
    payload = await _fetch_credit_spreads_cached(limit=limit, ttl_sec=CREDIT_SPREAD_TTL_SEC, timeout=10.0)
    if not payload.get("success"):
        return JSONResponse(status_code=503, content=payload)
    return payload
