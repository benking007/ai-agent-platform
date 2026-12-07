"""Programmatic L2 factor interpretation for the invest agent.

The fin-data market snapshot can contain thousands of rows.  This module owns
that payload, selects one security in-process, and returns only compact evidence
and at most ten observations per requested factor.
"""

from __future__ import annotations

import asyncio
import math
import re
import statistics
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from .combo_tech_factors import COMBO_TECH_FACTOR_KEYS, compute_combo_tech_values
from .factor_catalog import (
    GOLD_CATALOG_SOURCE,
    GOLD_FACTORS_PATH,
    MAX_FACTORS_PER_INSIGHT,
    SILVER_CATALOG_SOURCE,
    SILVER_FACTORS_PATH,
    factor_supports_pct,
    is_combo_tech_factor,
    is_fin_data_market_factor,
    is_local_overlay_factor,
    is_market_agg_factor,
    resolve_factor_requests,
)
from .factor_read_guide import attach_factor_read_guide
from .market_agg_factors import (
    BREADTH_KEYS,
    BREADTH_LOOKBACK_DAYS,
    DAILY_PATH,
    INDEX_DAILY_PATH,
    LIMIT_COUNT_KEYS,
    LIMIT_LIST_PATH,
    MARKET_AGG_FACTOR_KEYS,
    MONEYFLOW_KEYS,
    MONEYFLOW_MKT_PATH,
    compute_market_agg_values,
    extract_trade_dates,
)

FactorFetcher = Callable[[str, dict[str, Any]], Awaitable[Any]]
_TZ_SH = timezone(timedelta(hours=8))
_FACTOR_VALUE_PATH = "/api/v1/findata/factor/value"
_SERIES_LIMIT = 10
_SUMMARY_GROUP = {"动量": "趋势"}
LOCAL_FACTOR_ERROR_CODES = (
    "local_factor_market_unsupported",
    "local_factor_pct_unsupported",
    "local_factor_not_served",
)
EVENT_FACTOR_ERROR_CODES = ("event_factor_market_unsupported",)
WINDOW_FACTOR_UNAVAILABLE = "window_factor_unavailable"
PRO_PARAMETER_ERROR_CODES = (
    "invalid_parameters",
    "invalid_date",
    "invalid_date_range",
    "unknown_factor",
    "pct_requires_market_snapshot",
)
_NON_RETRYABLE_CODE_PREFIXES = ("local_factor_", "event_factor_")
_KNOWN_NON_RETRYABLE_CODES = (
    *LOCAL_FACTOR_ERROR_CODES,
    *EVENT_FACTOR_ERROR_CODES,
    *PRO_PARAMETER_ERROR_CODES,
)
_NON_RETRYABLE_CODE_RE = re.compile(
    r"(local_factor_[a-z0-9_]+|event_factor_[a-z0-9_]+|"
    r"invalid_parameters|invalid_date_range|invalid_date|unknown_factor|"
    r"pct_requires_market_snapshot)"
)
_PAYLOAD_DATE_RE = re.compile(r"(?<!\d)(20\d{2})[-/]?(\d{2})[-/]?(\d{2})(?!\d)")

DEFAULT_THRESHOLDS: dict[str, dict[str, float]] = {
    "percentile": {"low": 0.20, "high": 0.80},
    "peg": {"good": 1.0, "expensive": 2.0},
    "pegh5": {"good": 1.0, "expensive": 1.20},
    "growth": {"strong": 0.20, "weak": 0.0},
    "rsrs": {"weak": -0.70, "strong": 0.70},
    "rsi": {"oversold": 30.0, "overbought": 70.0},
    "volatility": {"low": 0.015, "high": 0.03},
    "beta": {"low": 0.80, "high": 1.20},
    "sharpe": {"weak": 0.0, "strong": 0.10},
}


_OPEN_FACTOR_PATHS = {
    "/api/v1/findata/stock/daily-basic": "daily_basic",
    "/api/v1/findata/fina/indicator": "fina_indicator",
}


async def _fetch_fin_data(path: str, params: dict[str, Any]) -> Any:
    dataset_id = _OPEN_FACTOR_PATHS.get(path)
    if dataset_id:
        from .a_share_open import a_share_equity_open_code
        from .open_masterdata import fetch_point

        code = a_share_equity_open_code(str(params.get("ts_code") or ""))
        if code:
            limit = params.get("limit") or 20
            try:
                limit = int(limit)
            except (TypeError, ValueError):
                limit = 20
            return await asyncio.to_thread(
                fetch_point, dataset_id, code=code, limit=limit
            )
    from .proxy import _proxy_get

    return await _proxy_get(path, params, timeout=None)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _round(value: Any) -> float | None:
    number = _finite(value)
    return round(number, 6) if number is not None else None


def _compact_date(value: Any) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _iso_date(value: Any) -> str | None:
    compact = _compact_date(value)
    if not compact:
        return None
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def _last_compact_date(value: Any) -> str:
    matches = list(_PAYLOAD_DATE_RE.finditer(str(value or "")))
    if matches:
        return "".join(matches[-1].groups())
    return _compact_date(value)


def resolve_factor_value_dates(
    payload: Mapping[str, Any] | None,
    *,
    requested_fallback: str = "",
    rows: Iterable[Mapping[str, Any]] | None = None,
) -> tuple[str, str]:
    """Return ``(data_date, requested_date)`` as YYYYMMDD.

    Prefer fin-data ``data_date`` / ``requested_date`` when present; otherwise
    keep the legacy as_of / note / row.trade_date / caller fallback path.
    """

    source = payload if isinstance(payload, Mapping) else {}
    requested = _compact_date(source.get("requested_date")) or _compact_date(
        requested_fallback
    )
    explicit = _compact_date(source.get("data_date"))
    if explicit:
        return explicit, requested
    candidates: list[Any] = [source.get("as_of"), source.get("note")]
    if rows is not None:
        candidates.extend(row.get("trade_date") for row in rows)
    for candidate in candidates:
        found = _last_compact_date(candidate)
        if found:
            return found, requested
    return requested, requested


def format_data_date_display(data_date: str, requested_date: str) -> str:
    """Human-readable data-date line; mention fallback when dates diverge."""

    shown = data_date or "未知"
    text = f"数据日期：{shown}"
    if data_date and requested_date and data_date != requested_date:
        return f"{text}（已从请求日 {requested_date} 回退）"
    return text


_PRECIOUS_DATE_MISS_RE = re.compile(
    r"404|无该日|data_not_found|not[_\s-]?found|无[^。\n]{0,24}因子数据",
    re.IGNORECASE,
)


def precious_metal_factors_path(path: str) -> bool:
    normalized = str(path or "").split("?", 1)[0].rstrip("/")
    return normalized in {GOLD_FACTORS_PATH, SILVER_FACTORS_PATH}


def _exc_http_status(exc: BaseException | None) -> int:
    if exc is None:
        return 0
    raw = getattr(exc, "status_code", None)
    try:
        status = int(raw or 0)
    except (TypeError, ValueError):
        status = 0
    if status:
        return status
    response = getattr(exc, "response", None)
    try:
        return int(getattr(response, "status_code", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _precious_item_row(payload: Any, factor_key: str = "") -> dict[str, Any] | None:
    wanted = str(factor_key or "").casefold()
    for row in _payload_items(payload):
        key = str(row.get("key") or row.get("factor_key") or "").casefold()
        if not wanted or key == wanted:
            return row
    return None


def _precious_has_value(payload: Any, factor_key: str = "") -> bool:
    row = _precious_item_row(payload, factor_key)
    return row is not None and _finite(row.get("value")) is not None


def is_precious_dated_request_miss(
    *,
    error: str = "",
    status_code: int = 0,
    payload: Any = None,
    factor_key: str = "",
    exc: BaseException | None = None,
) -> bool:
    """True when a dated gold/silver query 404s or returns no usable row."""

    if exc is not None:
        status_code = status_code or _exc_http_status(exc)
        error = error or (str(exc) or type(exc).__name__)
    if int(status_code or 0) == 404:
        return True
    if error:
        return bool(_PRECIOUS_DATE_MISS_RE.search(str(error)))
    return not _precious_has_value(payload, factor_key)


def precious_payload_as_of(payload: Any) -> str:
    """Return ISO data date from a gold/silver factors payload, if any."""

    if isinstance(payload, Mapping):
        for key in ("data_date", "as_of"):
            iso = _iso_date(payload.get(key))
            if iso:
                return iso
        for row in _payload_items(payload):
            iso = _iso_date(
                row.get("as_of")
                or row.get("data_date")
                or row.get("date")
                or row.get("trade_date")
            )
            if iso:
                return iso
    return ""


def format_precious_date_note(
    data_date: str, requested_date: str, *, date_fallback: bool = False
) -> str:
    if date_fallback:
        shown = _iso_date(data_date) or data_date or "未知"
        text = f"数据截至 {shown}"
        if data_date and requested_date and data_date != requested_date:
            return f"{text}（已从请求日 {requested_date} 回退）"
        return text
    return format_data_date_display(data_date, requested_date)


def _normalise_ts_code(value: Any) -> str:
    raw = str(value or "").strip().upper()
    match = re.search(r"(?<!\d)(\d{6})(?:\.(SH|SZ|BJ))?(?!\d)", raw)
    if not match:
        raise ValueError("ts_code 必须是 A 股代码，如 600519.SH")
    digits, exchange = match.groups()
    if exchange is None:
        if digits.startswith(("4", "8")):
            exchange = "BJ"
        elif digits.startswith(("5", "6", "9")):
            exchange = "SH"
        else:
            exchange = "SZ"
    return f"{digits}.{exchange}"


def _is_precious_metal_item(item: Mapping[str, Any] | None) -> bool:
    source = str((item or {}).get("source") or "").casefold()
    if source in {GOLD_CATALOG_SOURCE, SILVER_CATALOG_SOURCE}:
        return True
    key = str((item or {}).get("factor_key") or "").casefold()
    return key.startswith(("gold_", "silver_"))


def _item_needs_security_code(item: Mapping[str, Any] | None) -> bool:
    if item is None:
        return True
    if _is_precious_metal_item(item):
        return False
    if is_market_agg_factor(item):
        return False
    if str(item.get("scope") or "").casefold() == "market":
        return False
    key = str(item.get("factor_key") or "").casefold()
    return not key.startswith("mkt_")


def _canonical_insight_code(ts_code: Any, items: list[dict[str, Any]]) -> str:
    raw = str(ts_code or "").strip()
    needs_security = any(_item_needs_security_code(item) for item in items)
    if needs_security:
        return _normalise_ts_code(raw)
    if not raw:
        return ""
    try:
        return _normalise_ts_code(raw)
    except ValueError:
        return raw


def _payload_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("items")
        if not isinstance(rows, list) and isinstance(payload.get("data"), dict):
            rows = payload["data"].get("items")
    else:
        rows = None
    return [dict(row) for row in (rows or []) if isinstance(row, dict)]


def _mapping_error_code(payload: Mapping[str, Any]) -> str:
    return str(
        payload.get("error") or payload.get("code") or payload.get("error_code") or ""
    ).strip()


def _mapping_error_message(payload: Mapping[str, Any]) -> str:
    for key in ("message", "detail"):
        value = payload.get(key)
        if isinstance(value, Mapping) or value in (None, ""):
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def _payload_error_fields(payload: Any) -> tuple[str, str]:
    if not isinstance(payload, Mapping):
        return "", ""
    detail = payload.get("detail")
    if isinstance(detail, Mapping):
        code = _mapping_error_code(payload) or _mapping_error_code(detail)
        message = (
            _mapping_error_message(payload)
            or _mapping_error_message(detail)
            or _mapping_error_code(detail)
        )
        return code, message
    return _mapping_error_code(payload), _mapping_error_message(payload)


def _payload_error(payload: Any) -> str:
    code, message = _payload_error_fields(payload)
    if not code:
        return ""
    return f"{code}: {message}".strip()


def _is_non_retryable_factor_code(code: str) -> bool:
    folded = str(code or "").strip()
    if not folded:
        return False
    if folded in _KNOWN_NON_RETRYABLE_CODES:
        return True
    return folded.startswith(_NON_RETRYABLE_CODE_PREFIXES)


def explicit_local_factor_error(value: Any) -> dict[str, str] | None:
    """Map fin-data Local/Event/Pro parameter errors to `{code, message}`."""

    code, message = _payload_error_fields(value)
    if _is_non_retryable_factor_code(code):
        return {"code": code, "message": message or code}
    detail = getattr(value, "detail", None)
    if detail is not None and detail is not value:
        mapped = explicit_local_factor_error(detail)
        if mapped:
            return mapped
    text = " ".join(str(value or "").split())
    match = _NON_RETRYABLE_CODE_RE.search(text)
    if not match:
        return None
    item = match.group(1)
    if not _is_non_retryable_factor_code(item):
        return None
    remainder = text
    prefix = f"{item}:"
    if prefix in text:
        remainder = text.split(prefix, 1)[1].strip()
    return {"code": item, "message": remainder or item}


def window_factor_unavailable_error(value: Any) -> dict[str, str] | None:
    """Map fin-data 503 window_factor_unavailable (unwarmed history date).

    This is expected for dates that have not been precomputed. Insight must
    fall back to local compute; factor_screen must not invent a percentile.
    """

    code, message = _payload_error_fields(value)
    if code == WINDOW_FACTOR_UNAVAILABLE:
        return {"code": code, "message": message or code}
    detail = getattr(value, "detail", None)
    if detail is not None and detail is not value:
        mapped = window_factor_unavailable_error(detail)
        if mapped:
            return mapped
    text = " ".join(str(value or "").split())
    if WINDOW_FACTOR_UNAVAILABLE not in text:
        return None
    remainder = text
    prefix = f"{WINDOW_FACTOR_UNAVAILABLE}:"
    if prefix in text:
        remainder = text.split(prefix, 1)[1].strip()
    return {"code": WINDOW_FACTOR_UNAVAILABLE, "message": remainder or text}


def _structured_factor_fetch_error(value: Any) -> dict[str, str] | None:
    return explicit_local_factor_error(value) or window_factor_unavailable_error(value)


def _row_date(row: Mapping[str, Any]) -> str:
    for key in ("trade_date", "end_date", "report_date", "ann_date", "date"):
        compact = _compact_date(row.get(key))
        if compact:
            return compact
    return ""


def _sorted_rows(payload: Any) -> list[dict[str, Any]]:
    return sorted(_payload_items(payload), key=_row_date)


def _value(row: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        number = _finite(row.get(key))
        if number is not None:
            return number
    return None


def _series_tail(
    rows: list[dict[str, Any]], value_key: str = "factor_value"
) -> list[dict[str, Any]]:
    by_date: dict[str, float] = {}
    for row in rows:
        compact = _row_date(row)
        value = _finite(row.get(value_key))
        if compact and value is not None:
            by_date[compact] = value
    return [
        {"trade_date": _iso_date(date_value), "value": _round(value)}
        for date_value, value in sorted(by_date.items())[-_SERIES_LIMIT:]
    ]


def _trend(series: list[dict[str, Any]]) -> str:
    values = [
        number for item in series if (number := _finite(item.get("value"))) is not None
    ]
    if len(values) < 2:
        return "样本不足"
    scale = max(max(abs(number) for number in values), 1e-9)
    tolerance = scale * 0.02
    delta = values[-1] - values[0]
    if delta > tolerance:
        return "上行"
    if delta < -tolerance:
        return "下行"
    return "平稳"


def _thresholds(
    overrides: Mapping[str, Mapping[str, float]] | None,
) -> dict[str, dict[str, float]]:
    merged = {name: dict(values) for name, values in DEFAULT_THRESHOLDS.items()}
    for name, values in (overrides or {}).items():
        if name in merged:
            merged[name].update(
                {
                    str(key): float(value)
                    for key, value in values.items()
                    if _finite(value) is not None
                }
            )
    return merged


def _percentile_band(
    percentile: float | None, thresholds: Mapping[str, Mapping[str, float]]
) -> str:
    if percentile is None:
        return "分位缺失"
    if percentile >= thresholds["percentile"]["high"]:
        return "偏高"
    if percentile <= thresholds["percentile"]["low"]:
        return "偏低"
    return "中位"


def interpret_signal(
    factor_key: str,
    current: float | None,
    pct_rank_market: float | None,
    *,
    source: str,
    threshold_overrides: Mapping[str, Mapping[str, float]] | None = None,
) -> tuple[str, str]:
    """Return a deterministic signal label and one-sentence conclusion."""

    if current is None:
        return "数据缺口", "当前值缺失，不能形成该因子的方向性结论。"
    rules = _thresholds(threshold_overrides)
    low_pct = rules["percentile"]["low"]
    high_pct = rules["percentile"]["high"]
    if factor_key == "earnings_to_price":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return (
                "估值便宜(市场前20%)",
                "盈利收益率处于市场高分位，估值安全边际相对较好。",
            )
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "估值偏贵", "盈利收益率处于市场低分位，估值安全边际相对偏弱。"
        return "估值中性", "盈利收益率未进入市场两端分位，估值信号中性。"
    if factor_key in {"pegh5", "peg_252d"}:
        peg_rules = rules["pegh5"] if factor_key == "pegh5" else rules["peg"]
        if current <= 0:
            return (
                "成长口径需核验",
                "PEG非正值常受负增长或亏损影响，不宜直接解释为便宜。",
            )
        if current <= peg_rules["good"]:
            return "成长性价比高", "PEG处于低位，估值与成长的匹配度相对较好。"
        if current >= peg_rules["expensive"]:
            return "成长性价比偏低", "PEG处于高位，当前估值对增长的要求偏高。"
        return "成长估值尚可", "PEG位于常用中间区间，成长与估值大致匹配。"
    if factor_key == "yoy_net_profit":
        comparable = current / 100 if source == "local" else current
        if comparable >= rules["growth"]["strong"]:
            return "盈利高增长", "净利润同比增速较强，但仍需核验基数与一次性损益。"
        if comparable < rules["growth"]["weak"]:
            return "盈利收缩", "净利润同比为负，基本面增长动能偏弱。"
        return "盈利温和增长", "净利润同比为正但未进入高增长区间。"
    if factor_key in {"return_21d", "return_63d", "return_252d"}:
        if current > 0:
            return "趋势偏强", "区间累计收益为正，价格动量偏强。"
        if current < 0:
            return "趋势偏弱", "区间累计收益为负，价格动量偏弱。"
        return "趋势中性", "区间累计收益接近零，未形成明确方向。"
    if factor_key == "book_to_market":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "价值偏低估", "账面市值比处于市场高分位，价值属性相对突出。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "价值偏高估", "账面市值比处于市场低分位，账面价值支撑相对偏弱。"
        return "价值中性", "账面市值比未进入市场两端分位。"
    if factor_key == "dividend_yield_3y_avg":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "股息吸引力较高", "近3年平均股息率处于市场高分位。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "股息吸引力偏低", "近3年平均股息率处于市场低分位。"
        return "股息吸引力中性", "近3年平均股息率未进入市场两端分位。"
    if factor_key in {"roe_ttm", "gpm_ttm", "npm_ttm"}:
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "盈利质量偏强", "盈利质量指标处于市场高分位。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "盈利质量偏弱", "盈利质量指标处于市场低分位。"
        return "盈利质量中性", "盈利质量指标未进入市场两端分位。"
    if factor_key == "delta_roe":
        if current > 0:
            return "ROE改善", "ROE变化为正，盈利效率边际改善。"
        if current < 0:
            return "ROE走弱", "ROE变化为负，盈利效率边际承压。"
        return "ROE平稳", "ROE变化接近零，盈利效率未见明显拐点。"
    if factor_key == "yoy_revenue":
        if current >= rules["growth"]["strong"]:
            return "营收高增长", "营收同比增速较强，但仍需核验基数与持续性。"
        if current < rules["growth"]["weak"]:
            return "营收收缩", "营收同比为负，业务扩张动能偏弱。"
        return "营收温和增长", "营收同比为正但未进入高增长区间。"
    if factor_key == "rsrs":
        if current >= rules["rsrs"]["strong"]:
            return "趋势结构偏强", "RSRS处于强势区间，阻力支撑结构偏多。"
        if current <= rules["rsrs"]["weak"]:
            return "趋势结构偏弱", "RSRS处于弱势区间，阻力支撑结构偏空。"
        return "趋势结构中性", "RSRS位于中性区间，趋势结构不突出。"
    if factor_key == "rsi":
        if current > rules["rsi"]["overbought"]:
            return "超买", "RSI高于70，短线过热与回撤风险上升。"
        if current < rules["rsi"]["oversold"]:
            return "超卖", "RSI低于30，短线偏弱但存在技术修复可能。"
        return "强弱中性", "RSI处于30至70区间，未触发超买或超卖。"
    if factor_key == "return_std_21d":
        if pct_rank_market is not None:
            if pct_rank_market >= high_pct:
                return "高波动风险", "波动率位于市场高分位，短期价格风险偏高。"
            if pct_rank_market <= low_pct:
                return "低波动", "波动率位于市场低分位，短期价格相对稳定。"
        if current >= rules["volatility"]["high"]:
            return "高波动风险", "21日收益标准差较高，短期价格风险偏高。"
        if current <= rules["volatility"]["low"]:
            return "低波动", "21日收益标准差较低，短期价格相对稳定。"
        return "中等波动", "21日收益标准差处于中间风险档。"
    if factor_key == "high_low_21d":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "振幅风险偏高", "21日高低比处于市场高分位，近期价格区间较宽。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "振幅较低", "21日高低比处于市场低分位，近期价格区间较窄。"
        return "振幅中性", "21日高低比未进入市场两端分位。"
    if factor_key == "beta_250d_000300":
        if current >= rules["beta"]["high"]:
            return "高Beta", "对沪深300的系统性风险敏感度较高。"
        if current <= rules["beta"]["low"]:
            return "低Beta", "对沪深300的系统性风险敏感度较低。"
        return "中Beta", "对沪深300的系统性风险敏感度接近市场。"
    if factor_key == "sharpe_60d":
        if current >= rules["sharpe"]["strong"]:
            return "60日收益/波动比偏高（非年化）", "按日收益均值/标准差，不年化；0.10 远低于年化夏普 1.0。"
        if current <= rules["sharpe"]["weak"]:
            return "60日收益/波动比偏弱（非年化）", "60日非年化收益/波动比非正，收益未补偿波动。"
        return "60日收益/波动比一般（非年化）", "60日非年化收益/波动比为正但优势不突出。"
    if factor_key == "avg_turnover_21d":
        if pct_rank_market is not None and pct_rank_market >= high_pct:
            return "交易活跃", "平均换手率位于市场高分位，交易活跃度较高。"
        if pct_rank_market is not None and pct_rank_market <= low_pct:
            return "交易清淡", "平均换手率位于市场低分位，流动性相对偏弱。"
        return "流动性中性", "平均换手率未进入市场两端分位。"
    if factor_key == "moneyflow_net":
        if current > 0:
            return "主力净流入", "当日主力资金净流入，需结合连续多日方向判断持续性。"
        if current < 0:
            return "主力净流出", "当日主力资金净流出，需结合连续多日方向判断持续性。"
        return "主力资金持平", "当日主力资金净额接近零。"
    if factor_key == "margin_balance":
        return "融资余额可用", "融资余额需结合近几期趋势判断杠杆资金升降温。"
    if factor_key == "chip_winner_rate":
        if current >= 70:
            return "获利盘偏高", "获利筹码占比较高，需关注兑现压力。"
        if current <= 30:
            return "套牢盘偏多", "获利筹码占比较低，价格上方解套压力可能较大。"
        return "筹码盈亏中性", "获利筹码占比处于常用中间区间。"
    if factor_key == "holder_number":
        return "股东户数可用", "股东户数需结合近几期趋势判断筹码集中或分散。"
    if factor_key == "analyst_consensus":
        return "一致预期可用", "预测净利润中位数需结合近几期趋势及覆盖机构变化判断。"
    if factor_key == "pledge_ratio":
        if current >= 50:
            return "高质押风险", "质押比例较高，需关注平仓与控制权风险。"
        if current >= 30:
            return "质押风险偏高", "质押比例进入偏高区间，需跟踪变化。"
        return "质押风险较低", "质押比例未进入常用高风险区间。"
    if factor_key == "ma_bull_align":
        if current >= 1:
            return "多头排列", "MA5>MA10>MA20>MA60 且各均线向上，短中期均线结构偏多。"
        return "未形成多头排列", "均线尚未同时满足多头堆叠与向上，不能当成多头排列。"
    if factor_key == "ma_bear_align":
        if current >= 1:
            return "空头排列", "MA5<MA10<MA20<MA60 且各均线向下，短中期均线结构偏空。"
        return "未形成空头排列", "均线尚未同时满足空头堆叠与向下，不能当成空头排列。"
    if factor_key == "macd_golden_cross_days":
        if current > 0:
            return "金叉后延续", "DIF 仍在 DEA 上方，读数为金叉以来的交易日数。"
        if current < 0:
            return "死叉后延续", "DIF 仍在 DEA 下方，读数为死叉以来的交易日数（负值）。"
        return "交叉状态不明", "未观测到有效金叉或死叉，不宜用零值代替。"
    if factor_key == "bb_width":
        return (
            "带宽可读",
            "布林带宽=(上轨-下轨)/中轨；开口或收口看该序列相对前值的方向，不看单日绝对值。",
        )
    if factor_key == "dist_to_252d_high":
        if current <= 0:
            return "贴近或创新高", "收盘位于近252日高点附近或之上，回撤空间偏小。"
        return "距年高有距离", "读数越大表示收盘相对近252日高点越远，回撤越深。"
    if factor_key == "dist_to_252d_low":
        if current <= 0:
            return "贴近或创新低", "收盘位于近252日低点附近或之下。"
        return "距年低有距离", "读数越大表示收盘相对近252日低点越远，反弹越高。"
    if factor_key == "vol_compress_21_252":
        if current < 1:
            return "波动收缩", "短期收益波动低于长期波动，波动处于收缩状态。"
        if current > 1:
            return "波动扩张", "短期收益波动高于长期波动，波动处于扩张状态。"
        return "波动比接近持平", "短长期波动接近，收缩或扩张不明显。"
    if factor_key == "ma_tightness":
        return (
            "粘合度可读",
            "均线粘合度=MA5/10/20/60 极差/均值；读数越小各均线越靠近，越大越发散。",
        )
    if factor_key == "price_mom_div":
        if current > 0:
            return (
                "价动量底背离",
                "近窗价格创新低而 RSI/MACD 未创新低，读数为背离强度（越大越明显）。",
            )
        if current < 0:
            return (
                "价动量顶背离",
                "近窗价格创新高而 RSI/MACD 未创新高，读数为背离强度（越负越明显）。",
            )
        return "价动量无背离", "近窗价格未创新高/新低，或振荡指标同步创新高/新低。"
    if factor_key == "price_vol_div":
        if current > 0:
            return (
                "量价底背离",
                "近窗价格创新低而成交量/OBV/VR 未创新低，读数为背离强度（越大越明显）。",
            )
        if current < 0:
            return (
                "量价顶背离",
                "近窗价格创新高而成交量/OBV/VR 未创新高，读数为背离强度（越负越明显）。",
            )
        return "量价无背离", "近窗价格未创新高/新低，或量能同步确认。"
    if factor_key == "mkt_limit_up_cnt":
        return "涨停家数可读", "当日收盘仍封住涨停的家数；家数越多短线情绪越热。"
    if factor_key == "mkt_limit_down_cnt":
        return "跌停家数可读", "当日收盘仍封住跌停的家数；家数越多短线情绪越冷。"
    if factor_key == "mkt_limit_height":
        return "连板高度可读", "当日涨停样本中连续涨停天数的最大值；越高越拥挤。"
    if factor_key == "mkt_limit_board_cnt":
        return "连板家数可读", "连续涨停天数≥2 的家数；家数越多接力越集中。"
    if factor_key == "mkt_limit_break_rate":
        return (
            "炸板率可读",
            "炸板家数/(涨停+炸板)；越高表示触及涨停后未封住的占比越大、板质量越差。",
        )
    if factor_key == "mkt_limit_seal_rate":
        return (
            "封板率可读",
            "涨停家数/(涨停+炸板)；越高表示触及涨停后仍封住的占比越大。",
        )
    if factor_key == "mkt_adv_cnt":
        return "上涨家数可读", "全市场日线 pct_chg>0 且成交量>0 的家数；越大面越宽。"
    if factor_key == "mkt_dec_cnt":
        return "下跌家数可读", "全市场日线 pct_chg<0 且成交量>0 的家数；越大面越弱。"
    if factor_key == "mkt_flat_cnt":
        return "平盘家数可读", "全市场日线 pct_chg=0 且成交量>0 的家数。"
    if factor_key == "mkt_adl":
        if current > 0:
            return (
                "腾落线偏正",
                "窗口内累计(上涨-下跌)家数差为正，市场宽度相对改善；水位随窗口起点变化。",
            )
        if current < 0:
            return (
                "腾落线偏负",
                "窗口内累计(上涨-下跌)家数差为负，市场宽度相对转弱；水位随窗口起点变化。",
            )
        return "腾落线持平", "窗口内累计涨跌家数差接近零。"
    if factor_key == "mkt_mf_lg_net":
        if current > 0:
            return "大单净流入", "东财大盘资金流超大单+大单净额为正（单位：元）。"
        if current < 0:
            return "大单净流出", "东财大盘资金流超大单+大单净额为负（单位：元）。"
        return "大单净额持平", "东财大盘资金流超大单+大单净额接近零。"
    if factor_key == "mkt_mf_md_net":
        if current > 0:
            return "中单净流入", "东财大盘资金流中单净额为正（单位：元）。"
        if current < 0:
            return "中单净流出", "东财大盘资金流中单净额为负（单位：元）。"
        return "中单净额持平", "东财大盘资金流中单净额接近零。"
    if factor_key == "mkt_mf_sm_net":
        if current > 0:
            return "小单净流入", "东财大盘资金流小单净额为正（单位：元）。"
        if current < 0:
            return "小单净流出", "东财大盘资金流小单净额为负（单位：元）。"
        return "小单净额持平", "东财大盘资金流小单净额接近零。"
    return (
        "未配置解释",
        f"仅提供数值，未配置解释规则（{factor_key}）。",
    )


class _RequestCache:
    """Deduplicate local fallback GETs when several factors are requested."""

    def __init__(self, fetcher: FactorFetcher) -> None:
        self.fetcher = fetcher
        self.tasks: dict[
            tuple[str, tuple[tuple[str, str], ...]], asyncio.Task[Any]
        ] = {}

    async def get(self, path: str, params: dict[str, Any]) -> Any:
        key = (
            path,
            tuple(sorted((name, str(value)) for name, value in params.items())),
        )
        task = self.tasks.get(key)
        if task is None:
            task = asyncio.create_task(self.fetcher(path, params))
            self.tasks[key] = task
        return await task


def _computed_series(values: list[tuple[str, float]]) -> list[dict[str, Any]]:
    return [
        {"trade_date": _iso_date(date_value), "value": _round(value)}
        for date_value, value in values[-_SERIES_LIMIT:]
    ]


def _close_points(payload: Any) -> list[tuple[str, float]]:
    points: dict[str, float] = {}
    for row in _payload_items(payload):
        date_value = _row_date(row)
        close = _value(row, "close_qfq")
        if date_value and close is not None and close > 0:
            points[date_value] = close
    return sorted(points.items())


def _rolling_return(
    points: list[tuple[str, float]], window: int
) -> list[tuple[str, float]]:
    return [
        (points[index][0], points[index][1] / points[index - window][1] - 1)
        for index in range(window, len(points))
    ]


def _daily_returns(points: list[tuple[str, float]]) -> list[tuple[str, float]]:
    return [
        (points[index][0], points[index][1] / points[index - 1][1] - 1)
        for index in range(1, len(points))
    ]


def _rolling_stat(
    returns: list[tuple[str, float]], window: int, kind: str
) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    for end in range(window, len(returns) + 1):
        sample = [value for _date, value in returns[end - window : end]]
        deviation = statistics.stdev(sample) if len(sample) >= 2 else 0.0
        if kind == "std":
            result = deviation
        elif deviation > 0:
            result = statistics.fmean(sample) / deviation
        else:
            continue
        out.append((returns[end - 1][0], result))
    return out


def _rolling_beta(
    stock: list[tuple[str, float]], benchmark: list[tuple[str, float]], window: int
) -> list[tuple[str, float]]:
    stock_by_date = dict(_daily_returns(stock))
    benchmark_by_date = dict(_daily_returns(benchmark))
    aligned = [
        (date_value, stock_by_date[date_value], benchmark_by_date[date_value])
        for date_value in sorted(stock_by_date.keys() & benchmark_by_date.keys())
    ]
    out: list[tuple[str, float]] = []
    for end in range(window, len(aligned) + 1):
        sample = aligned[end - window : end]
        stocks = [item[1] for item in sample]
        indices = [item[2] for item in sample]
        variance = statistics.variance(indices)
        if variance <= 0:
            continue
        out.append((sample[-1][0], statistics.covariance(stocks, indices) / variance))
    return out


def _local_result(
    values: list[tuple[str, float]], note: str, *, flags: list[str] | None = None
) -> dict[str, Any]:
    series = _computed_series(values)
    return {
        "current": series[-1]["value"] if series else None,
        "series": series,
        "as_of": series[-1]["trade_date"] if series else None,
        "note": note,
        "flags": list(flags or []),
    }


def _lookback_start(trade_date: str, calendar_days: int = 40) -> str:
    compact = _compact_date(trade_date)
    try:
        start = datetime.strptime(compact, "%Y%m%d") - timedelta(days=calendar_days)
    except ValueError:
        return compact
    return start.strftime("%Y%m%d")


async def _market_agg_fallback(
    factor_key: str, trade_date: str, cache: _RequestCache
) -> list[tuple[str, float]]:
    index_payload = await cache.get(
        INDEX_DAILY_PATH, {"ts_code": "000001.SH", "limit": 20}
    )
    trading_dates = [
        date_value
        for date_value in extract_trade_dates(index_payload)
        if date_value <= trade_date
    ]
    if factor_key in LIMIT_COUNT_KEYS:
        limit_payload = await cache.get(
            LIMIT_LIST_PATH,
            {
                "start_date": _lookback_start(trade_date),
                "end_date": trade_date,
                "limit": 5000,
            },
        )
        return compute_market_agg_values(
            factor_key,
            limit_payload=limit_payload,
            trading_dates=trading_dates,
        )
    if factor_key in BREADTH_KEYS:
        lookback = (
            trading_dates[-BREADTH_LOOKBACK_DAYS:]
            if factor_key == "mkt_adl"
            else trading_dates[-1:]
        )
        daily_payloads = [
            await cache.get(DAILY_PATH, {"trade_date": date_value, "limit": 6000})
            for date_value in lookback
        ]
        return compute_market_agg_values(factor_key, daily_payloads=daily_payloads)
    if factor_key in MONEYFLOW_KEYS:
        moneyflow_payload = await cache.get(
            MONEYFLOW_MKT_PATH,
            {
                "start_date": _lookback_start(trade_date),
                "end_date": trade_date,
                "limit": 40,
            },
        )
        return compute_market_agg_values(
            factor_key, moneyflow_payload=moneyflow_payload
        )
    return []


async def _precious_safe_fetch(
    fetcher: FactorFetcher, path: str, params: dict[str, Any]
) -> tuple[Any, str]:
    """Like ``_safe_fetch``, but keep HTTP 404 visible for dated-miss retry."""

    try:
        payload = await fetcher(path, params)
    except Exception as exc:  # noqa: BLE001 - fallback needs stable failure semantics
        status = _exc_http_status(exc)
        structured = _structured_factor_fetch_error(exc)
        message = (
            f"{structured['code']}: {structured['message']}"
            if structured
            else (str(exc) or type(exc).__name__)
        )
        if status == 404 and "404" not in message:
            message = f"404: {message}"
        return None, message
    error = _payload_error(payload)
    return (None, error) if error else (payload, "")


async def _precious_metal_fetch(
    item: dict[str, Any], trade_date: str, fetcher: FactorFetcher
) -> dict[str, Any]:
    source = str(item.get("source") or "").casefold()
    key = str(item.get("factor_key") or "")
    use_gold = source == GOLD_CATALOG_SOURCE or key.startswith("gold_")
    path = GOLD_FACTORS_PATH if use_gold else SILVER_FACTORS_PATH
    params: dict[str, Any] = {"factor": str(item["factor_key"])}
    compact = _compact_date(trade_date)
    if compact:
        params["date"] = compact
    payload, error = await _precious_safe_fetch(fetcher, path, params)
    date_fallback = False
    if compact and is_precious_dated_request_miss(
        error=error,
        payload=payload,
        factor_key=str(item["factor_key"]),
    ):
        latest_params = {"factor": str(item["factor_key"])}
        latest, latest_error = await _precious_safe_fetch(fetcher, path, latest_params)
        if not is_precious_dated_request_miss(
            error=latest_error,
            payload=latest,
            factor_key=str(item["factor_key"]),
        ):
            payload, error = latest, latest_error
            date_fallback = True
        else:
            payload, error = latest, latest_error or error
    note = str(
        item.get("description")
        or (item.get("local_fallback") or {}).get("note")
        or "贵金属因子"
    )
    if error or payload is None:
        evidence = _local_result([], note, flags=["DATA_GAP"])
        if error:
            evidence["local_error"] = error
        return evidence
    row = _precious_item_row(payload, str(item["factor_key"]))
    current = _finite((row or {}).get("value"))
    if row is None or current is None:
        return _local_result([], note, flags=["DATA_GAP"])
    as_of = str(row.get("as_of") or "")
    if not as_of and isinstance(payload, dict):
        as_of = str(payload.get("as_of") or "")
    data_date = _compact_date(as_of) or compact
    series_date = _iso_date(data_date) or as_of or None
    pct = _finite(row.get("percentile"))
    return {
        "current": _round(current),
        "series": [{"trade_date": series_date, "value": _round(current)}]
        if series_date
        else [],
        "as_of": series_date,
        "data_date": data_date or None,
        "requested_date": compact or None,
        "date_fallback": date_fallback,
        "note": str(row.get("note") or note),
        "flags": [],
        "pct_rank_market": _round(pct),
        "pct_rank_market_note": (
            "贵金属因子来自专用端点，无个股横截面分位；percentile 为品种自身分位"
            if pct is not None
            else "贵金属因子未返回分位；仅展示原始值"
        ),
        "pct_rank_industry": None,
        "pct_rank_industry_note": "贵金属因子无行业分位",
    }


async def _local_fallback(
    item: dict[str, Any], ts_code: str, trade_date: str, cache: _RequestCache
) -> dict[str, Any]:
    factor_key = str(item["factor_key"])
    fallback = dict(item.get("local_fallback") or {})
    note = str(fallback.get("note") or "本地兜底口径未声明")
    if factor_key in MARKET_AGG_FACTOR_KEYS:
        values = await _market_agg_fallback(factor_key, trade_date, cache)
        return _local_result(values, note, flags=[] if values else ["DATA_GAP"])
    if factor_key in {"earnings_to_price", "avg_turnover_21d"}:
        limit = 40 if factor_key == "avg_turnover_21d" else 12
        payload = await cache.get(
            "/api/v1/findata/stock/daily-basic",
            {"ts_code": ts_code, "limit": limit},
        )
        rows = _sorted_rows(payload)
        if factor_key == "earnings_to_price":
            values = []
            for row in rows:
                pe = _value(row, "pe", "pe_ttm")
                if pe is not None and pe > 0 and _row_date(row):
                    values.append((_row_date(row), 1 / pe))
            return _local_result(values, note)
        turnover = [
            (_row_date(row), number)
            for row in rows
            if _row_date(row) and (number := _value(row, "turnover_rate")) is not None
        ]
        values = [
            (
                turnover[end - 1][0],
                statistics.fmean(value for _date, value in turnover[end - 21 : end]),
            )
            for end in range(21, len(turnover) + 1)
        ]
        return _local_result(values, note, flags=[] if values else ["DATA_GAP"])
    if factor_key in {"peg_252d", "yoy_net_profit"}:
        indicator = await cache.get(
            "/api/v1/findata/fina/indicator", {"ts_code": ts_code, "limit": 10}
        )
        indicator_rows = _sorted_rows(indicator)
        growth_values = []
        for row in indicator_rows:
            growth = _value(
                row,
                "netprofit_yoy",
                "yoynetprofit",
                "yoy_net_profit",
                "q_netprofit_yoy",
                "profit_yoy",
            )
            if growth is not None and _row_date(row):
                growth_values.append((_row_date(row), growth))
        if factor_key == "yoy_net_profit":
            return _local_result(growth_values, note)
        daily = await cache.get(
            "/api/v1/findata/stock/daily-basic",
            {"ts_code": ts_code, "limit": 1},
        )
        daily_rows = _sorted_rows(daily)
        pe = _value(daily_rows[-1], "pe", "pe_ttm") if daily_rows else None
        growth = growth_values[-1][1] if growth_values else None
        if pe is None or growth is None or growth == 0:
            return _local_result([], note, flags=["DATA_GAP"])
        # The report is the limiting input; a new PE must not make old growth
        # look as though it were published on the daily valuation date.
        date_value = growth_values[-1][0]
        return _local_result([(date_value, pe / growth)], note)
    if factor_key in {
        "return_63d",
        "return_252d",
        "return_std_21d",
        "sharpe_60d",
        "beta_250d_000300",
        *COMBO_TECH_FACTOR_KEYS,
    }:
        stock_payload = await cache.get(
            "/api/v1/findata/stock/quote/factor-pro",
            {"ts_code": ts_code, "limit": 320},
        )
        if factor_key in COMBO_TECH_FACTOR_KEYS:
            values = compute_combo_tech_values(factor_key, stock_payload)
            return _local_result(values, note, flags=[] if values else ["DATA_GAP"])
        stock = _close_points(stock_payload)
        if factor_key == "return_63d":
            values = _rolling_return(stock, 63)
        elif factor_key == "return_252d":
            values = _rolling_return(stock, 252)
        elif factor_key == "return_std_21d":
            values = _rolling_stat(_daily_returns(stock), 21, "std")
        elif factor_key == "sharpe_60d":
            values = _rolling_stat(_daily_returns(stock), 60, "sharpe")
        else:
            index_payload = await cache.get(
                "/api/v1/findata/index/quote/daily",
                {"ts_code": "000300.SH", "limit": 320},
            )
            benchmark = []
            for row in _payload_items(index_payload):
                date_value = _row_date(row)
                close = _value(row, "close")
                if date_value and close is not None and close > 0:
                    benchmark.append((date_value, close))
            values = _rolling_beta(stock, sorted(dict(benchmark).items()), 250)
        return _local_result(values, note, flags=[] if values else ["DATA_GAP"])
    if factor_key in {"rsi", "rsrs"}:
        payload = await cache.get(
            "/api/v1/findata/stock/quote/factor",
            {"ts_code": ts_code, "limit": 12},
        )
        rows = _sorted_rows(payload)
        exact_keys = ("rsi_14", "rsi") if factor_key == "rsi" else ("rsrs",)
        values = []
        for row in rows:
            number = _value(row, *exact_keys)
            if number is not None and _row_date(row):
                values.append((_row_date(row), number))
        if not values:
            return _local_result(
                [],
                f"本地未接，需 Tushare；{note}",
                flags=["LOCAL_NOT_CONNECTED"],
            )
        return _local_result(values, note)
    return _local_result(
        [], f"本地未接，需 Tushare；{note}", flags=["LOCAL_NOT_CONNECTED"]
    )


async def _safe_fetch(
    fetcher: FactorFetcher, path: str, params: dict[str, Any]
) -> tuple[Any, str]:
    try:
        payload = await fetcher(path, params)
    except Exception as exc:  # noqa: BLE001 - fallback needs stable failure semantics
        structured = _structured_factor_fetch_error(exc)
        if structured:
            return None, f"{structured['code']}: {structured['message']}"
        return None, str(exc) or type(exc).__name__
    error = _payload_error(payload)
    return (None, error) if error else (payload, "")


def _target_factor_rows(
    payload: Any, factor_key: str, ts_code: str
) -> list[dict[str, Any]]:
    return [
        row
        for row in _payload_items(payload)
        if str(row.get("factor_name") or "").casefold() == factor_key.casefold()
        and str(row.get("ts_code") or "").upper() == ts_code
    ]


def _pct_probe_item(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((item for item in items if factor_supports_pct(item)), None)


async def _resolve_preheated_cross_section_date(
    ts_code: str,
    items: list[dict[str, Any]],
    fetcher: FactorFetcher,
) -> str:
    """Resolve the latest warmed cross-section day with one date-less query.

    fin-data ``with_pct`` needs an explicit preheated ``trade_date``. A single
    stock query without dates returns ``data_date`` for the latest warmed day.
    """

    probe = _pct_probe_item(items)
    if probe is None:
        return ""
    factor_key = str(probe["factor_key"])
    payload, error = await _safe_fetch(
        fetcher,
        _FACTOR_VALUE_PATH,
        {"ts_code": ts_code, "factor_name": factor_key},
    )
    if error or payload is None:
        return ""
    rows = _target_factor_rows(payload, factor_key, ts_code)
    data_date, _requested = resolve_factor_value_dates(
        payload if isinstance(payload, dict) else None,
        rows=rows or None,
    )
    return data_date


def _pct_snapshot_date(
    item: dict[str, Any], trade_date: str, cross_section_date: str
) -> str:
    if factor_supports_pct(item) and cross_section_date:
        return cross_section_date
    return trade_date


async def _primary_market_factor(
    item: dict[str, Any], trade_date: str, fetcher: FactorFetcher
) -> tuple[dict[str, Any] | None, str]:
    """市场级因子只读 fin-data /factor/value，不传 with_pct，也不按个股过滤。"""

    factor_key = str(item["factor_key"])
    payload, error = await _safe_fetch(
        fetcher,
        _FACTOR_VALUE_PATH,
        {"factor_name": factor_key, "trade_date": trade_date},
    )
    if error or not isinstance(payload, Mapping):
        return None, error or "市场因子暂不可用"
    rows = [
        row
        for row in _payload_items(payload)
        if str(row.get("factor_name") or "").casefold() == factor_key.casefold()
    ]
    row = max(rows, key=_row_date) if rows else None
    current = _value(row or {}, "factor_value")
    if row is None or current is None:
        return None, ""
    series = _series_tail(rows)
    data_date, requested_date = resolve_factor_value_dates(
        payload,
        requested_fallback=trade_date,
        rows=[row],
    )
    as_of = _iso_date(data_date) or _iso_date(_row_date(row))
    note = str(payload.get("note") or item.get("description") or "")
    return {
        "current": _round(current),
        "pct_rank_market": None,
        "pct_rank_industry": None,
        "pct_rank_market_note": (
            "市场级因子由 fin-data /factor/value 提供，无个股横截面分位"
        ),
        "pct_rank_industry_note": "市场级因子无行业分位",
        "series": series[-_SERIES_LIMIT:],
        "as_of": as_of,
        "data_date": data_date or None,
        "requested_date": requested_date or trade_date,
        "note": note,
        "flags": [],
        "market_sample_size": 1,
    }, ""


async def _primary_factor(
    item: dict[str, Any],
    ts_code: str,
    trade_date: str,
    fetcher: FactorFetcher,
    *,
    cross_section_date: str = "",
) -> tuple[dict[str, Any] | None, str]:
    if is_fin_data_market_factor(item):
        return await _primary_market_factor(item, trade_date, fetcher)
    factor_key = str(item["factor_key"])
    is_local = str(item.get("source") or "").casefold() == "local"
    want_pct = (not is_local) or factor_supports_pct(item)
    snapshot_date = _pct_snapshot_date(item, trade_date, cross_section_date)
    end = datetime.strptime(snapshot_date, "%Y%m%d").replace(tzinfo=_TZ_SH).date()
    start = (end - timedelta(days=80)).strftime("%Y%m%d")
    snapshot_params: dict[str, Any] = {
        "factor_name": factor_key,
        "trade_date": snapshot_date,
    }
    if want_pct:
        snapshot_params["with_pct"] = True
    if factor_supports_pct(item) and cross_section_date:
        # Point query: with_pct still returns pct_rank, without a 5k-row snapshot.
        snapshot_params["ts_code"] = ts_code
    snapshot_call = _safe_fetch(fetcher, _FACTOR_VALUE_PATH, snapshot_params)
    history_call = _safe_fetch(
        fetcher,
        _FACTOR_VALUE_PATH,
        {
            "ts_code": ts_code,
            "factor_name": factor_key,
            "start_date": start,
            "end_date": snapshot_date,
        },
    )
    (snapshot, snapshot_error), (history, history_error) = await asyncio.gather(
        snapshot_call, history_call
    )
    history_rows = _target_factor_rows(history, factor_key, ts_code) if history else []
    history_rows.sort(key=_row_date)
    target_rows = _target_factor_rows(snapshot, factor_key, ts_code) if snapshot else []
    if not target_rows and history_rows and want_pct:
        latest_date = _row_date(history_rows[-1])
        if latest_date and latest_date != trade_date:
            snapshot, retry_error = await _safe_fetch(
                fetcher,
                _FACTOR_VALUE_PATH,
                {
                    "factor_name": factor_key,
                    "trade_date": latest_date,
                    "with_pct": True,
                },
            )
            target_rows = (
                _target_factor_rows(snapshot, factor_key, ts_code) if snapshot else []
            )
            snapshot_error = retry_error or snapshot_error
    row = max(target_rows, key=_row_date) if target_rows else None
    if row is None and history_rows:
        row = history_rows[-1]
    current = _value(row or {}, "factor_value")
    if row is None or current is None:
        if history_error:
            return None, history_error
        if snapshot_error and explicit_local_factor_error(snapshot_error) is None:
            return None, snapshot_error
        return None, "全市场快照中目标股票缺值"
    series = _series_tail(history_rows)
    if not series:
        series = _series_tail([row])
    pct = _value(row, "pct_rank_market", "pct_rank")
    if isinstance(snapshot, dict):
        sample_size: int | None = int(
            snapshot.get("count") or len(_payload_items(snapshot))
        )
    elif snapshot is not None:
        sample_size = len(_payload_items(snapshot))
    else:
        sample_size = None
    data_date, requested_date = resolve_factor_value_dates(
        snapshot if isinstance(snapshot, dict) else None,
        requested_fallback=trade_date,
        rows=[row] if row else None,
    )
    if (
        factor_supports_pct(item)
        and cross_section_date
        and cross_section_date != trade_date
    ):
        requested_date = trade_date
        data_date = data_date or cross_section_date
    as_of = _iso_date(data_date) or _iso_date(
        (snapshot.get("as_of") if isinstance(snapshot, dict) else None)
        or _row_date(row)
    )
    evidence = {
        "current": _round(current),
        "pct_rank_market": _round(pct),
        "pct_rank_industry": None,
        "pct_rank_industry_note": (
            "fin-data 本地计算因子无横截面分位；仅展示原始值"
            if is_local and not want_pct
            else "fin-data L1 当前仅返回市场分位"
        ),
        "series": series[-_SERIES_LIMIT:],
        "as_of": as_of,
        "data_date": data_date or None,
        "requested_date": requested_date or None,
        "note": str(item.get("description") or ""),
        "flags": ["HISTORY_UNAVAILABLE"] if history_error and len(series) <= 1 else [],
    }
    if sample_size is not None:
        evidence["market_sample_size"] = sample_size
    if is_local and not want_pct:
        evidence["pct_rank_market_note"] = (
            "fin-data 本地计算因子无横截面分位；仅展示原始值"
        )
    elif want_pct and pct is None:
        evidence["pct_rank_market_note"] = "本次未返回横截面分位；仅展示原始值"
    return evidence, ""


def _format_number(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:.6g}"


def _material_line(insight: Mapping[str, Any]) -> str:
    percentile = _finite(insight.get("pct_rank_market"))
    pct_text = (
        f"{percentile * 100:.0f}%({_percentile_band(percentile, _thresholds(None))})"
        if percentile is not None
        else "缺失"
    )
    note = str(insight.get("note") or "").replace("\n", " ")[:140]
    date_note = insight.get("date_note") or format_data_date_display(
        _compact_date(insight.get("data_date") or insight.get("as_of")),
        _compact_date(insight.get("requested_date")),
    )
    return (
        f"{insight['display_name']} {insight['ts_code']} "
        f"{_format_number(_finite(insight.get('current')))} | 市场分位 {pct_text} | "
        f"近{len(insight.get('series') or [])}期{insight.get('trend')} | "
        f"信号: {insight.get('signal')} | 结论: {insight.get('conclusion')} | "
        f"口径: {note} | source={insight.get('source')} {date_note} "
        f"as_of={insight.get('as_of') or 'N/A'}"
    )


async def _build_one(
    item: dict[str, Any],
    ts_code: str,
    trade_date: str,
    fetcher: FactorFetcher,
    local_cache: _RequestCache,
    threshold_overrides: Mapping[str, Mapping[str, float]] | None,
    *,
    cross_section_date: str = "",
) -> dict[str, Any]:
    declared_source = str(item.get("source") or "").casefold()
    overlay = is_local_overlay_factor(item)
    precious = _is_precious_metal_item(item)
    if precious:
        try:
            evidence = await _precious_metal_fetch(item, trade_date, fetcher)
        except Exception as exc:  # noqa: BLE001 - stable per-factor failure
            evidence = {
                "current": None,
                "series": [],
                "as_of": None,
                "note": str((item.get("local_fallback") or {}).get("note") or ""),
                "flags": ["LOCAL_FALLBACK_FAILED"],
                "local_error": str(exc) or type(exc).__name__,
            }
        source = (
            (declared_source or "gold")
            if evidence.get("current") is not None
            else "unavailable"
        )
        source_status = "primary" if source != "unavailable" else "gap"
        evidence.setdefault("pct_rank_industry", None)
        current = _finite(evidence.get("current"))
        percentile = _finite(evidence.get("pct_rank_market"))
        signal, conclusion = interpret_signal(
            str(item["factor_key"]),
            current,
            percentile,
            source=source,
            threshold_overrides=threshold_overrides,
        )
        basis = f"值={_format_number(current)}；市场分位="
        basis += f"{percentile * 100:.0f}%" if percentile is not None else "缺失"
        data_date = _compact_date(evidence.get("data_date") or evidence.get("as_of"))
        requested_date = _compact_date(evidence.get("requested_date") or trade_date)
        date_note = format_precious_date_note(
            data_date,
            requested_date,
            date_fallback=bool(evidence.get("date_fallback")),
        )
        result = {
            "factor_key": str(item["factor_key"]),
            "display_name": str(item["display_name"]),
            "category": str(item["category"]),
            "factor_type": str(item["factor_type"]),
            "ts_code": ts_code,
            "current": _round(current),
            "pct_rank_market": _round(percentile),
            "pct_rank_market_note": evidence.get("pct_rank_market_note"),
            "pct_rank_industry": _round(evidence.get("pct_rank_industry")),
            "pct_rank_industry_note": evidence.get("pct_rank_industry_note"),
            "series": list(evidence.get("series") or [])[-_SERIES_LIMIT:],
            "trend": _trend(list(evidence.get("series") or [])),
            "signal": signal,
            "conclusion": conclusion,
            "basis": basis,
            "source": source,
            "source_status": source_status,
            "degraded": False,
            "as_of": evidence.get("as_of"),
            "data_date": data_date or None,
            "requested_date": requested_date or None,
            "date_note": date_note or None,
            "note": evidence.get("note"),
            "flags": list(evidence.get("flags") or []),
            "scope": str(item.get("scope") or "market"),
        }
        if evidence.get("local_error"):
            result["local_error"] = evidence["local_error"]
        attach_factor_read_guide(result, item, current=current, percentile=percentile)
        return result
    if overlay:
        primary, primary_error = None, ""
    else:
        primary, primary_error = await _primary_factor(
            item,
            ts_code,
            trade_date,
            fetcher,
            cross_section_date=cross_section_date,
        )
    degraded = False
    if overlay:
        try:
            evidence = await _local_fallback(item, ts_code, trade_date, local_cache)
        except Exception as exc:  # noqa: BLE001 - stable per-factor failure
            evidence = {
                "current": None,
                "series": [],
                "as_of": None,
                "note": str((item.get("local_fallback") or {}).get("note") or ""),
                "flags": ["LOCAL_FALLBACK_FAILED"],
                "local_error": str(exc) or type(exc).__name__,
            }
        source = "local" if evidence.get("current") is not None else "unavailable"
        source_status = "primary" if source == "local" else "gap"
        market_scope = str(item.get("scope") or "").casefold() == "market"
        evidence.update(
            {
                "pct_rank_market": None,
                "pct_rank_market_note": (
                    "市场级因子由本地聚合，与个股代码无关，不支持横截面分位；仅展示全市场原始值"
                    if market_scope
                    else "组合技术因子由本地自算，不支持横截面分位；仅展示原始值"
                ),
                "pct_rank_industry": None,
                "pct_rank_industry_note": (
                    "市场级因子无行业分位；仅展示全市场原始值"
                    if market_scope
                    else "组合技术因子未计算行业分位；仅展示原始值"
                ),
            }
        )
    elif primary is not None:
        evidence = primary
        source = "market" if is_fin_data_market_factor(item) else "tushare"
        source_status = "primary"
    elif is_fin_data_market_factor(item) and not primary_error:
        evidence = {
            "current": None,
            "series": [],
            "as_of": None,
            "note": str(item.get("description") or ""),
            "flags": ["DATA_GAP"],
            "pct_rank_market": None,
            "pct_rank_market_note": (
                "市场级因子由 fin-data /factor/value 提供，当日无读数；"
                "不回退本地重算"
            ),
            "pct_rank_industry": None,
            "pct_rank_industry_note": "市场级因子无行业分位",
        }
        source = "unavailable"
        source_status = "gap"
    elif declared_source == "local" and not (
        is_combo_tech_factor(item) and factor_supports_pct(item)
    ):
        explicit = explicit_local_factor_error(primary_error)
        message = (
            explicit["message"] if explicit else primary_error
        ) or "因子数据暂不可用"
        evidence = {
            "current": None,
            "series": [],
            "as_of": None,
            "note": str(
                item.get("description")
                or (item.get("local_fallback") or {}).get("note")
                or ""
            ),
            "flags": ["LOCAL_FACTOR_UNSUPPORTED"] if explicit else ["DATA_GAP"],
            "local_error": message,
            "pct_rank_market": None,
            "pct_rank_industry": None,
        }
        source = "unavailable"
        source_status = "gap"
    else:
        degraded = True
        try:
            evidence = await _local_fallback(item, ts_code, trade_date, local_cache)
        except Exception as exc:  # noqa: BLE001 - stable per-factor failure
            evidence = {
                "current": None,
                "series": [],
                "as_of": None,
                "note": str((item.get("local_fallback") or {}).get("note") or ""),
                "flags": ["LOCAL_FALLBACK_FAILED"],
                "local_error": str(exc) or type(exc).__name__,
            }
        source = "local" if evidence.get("current") is not None else "unavailable"
        source_status = "fallback" if source == "local" else "gap"
        market_fallback = is_fin_data_market_factor(item)
        if market_fallback:
            flags = list(evidence.get("flags") or [])
            if "MARKET_AGG_FALLBACK" not in flags:
                flags.append("MARKET_AGG_FALLBACK")
            evidence["flags"] = flags
        evidence.update(
            {
                "pct_rank_market": None,
                "pct_rank_market_note": (
                    "本地聚合兜底（market_agg_factors），主路径是 fin-data /factor/value；"
                    "市场级因子无个股横截面分位"
                    if market_fallback
                    else "本地兜底未计算横截面分位；仅展示原始值"
                ),
                "pct_rank_industry": None,
                "pct_rank_industry_note": (
                    "本地聚合兜底（market_agg_factors）；市场级因子无行业分位"
                    if market_fallback
                    else "本地兜底未计算行业分位；仅展示原始值"
                ),
                "primary_error": primary_error,
            }
        )
    current = _finite(evidence.get("current"))
    percentile = _finite(evidence.get("pct_rank_market"))
    signal, conclusion = interpret_signal(
        str(item["factor_key"]),
        current,
        percentile,
        source=source,
        threshold_overrides=threshold_overrides,
    )
    basis = f"值={_format_number(current)}；市场分位="
    basis += f"{percentile * 100:.0f}%" if percentile is not None else "缺失"
    data_date = _compact_date(evidence.get("data_date") or evidence.get("as_of"))
    requested_date = _compact_date(evidence.get("requested_date") or trade_date)
    date_note = format_data_date_display(data_date, requested_date)
    result = {
        "factor_key": str(item["factor_key"]),
        "display_name": str(item["display_name"]),
        "category": str(item["category"]),
        "factor_type": str(item["factor_type"]),
        "ts_code": ts_code,
        "current": _round(current),
        "pct_rank_market": _round(percentile),
        "pct_rank_market_note": evidence.get("pct_rank_market_note"),
        "pct_rank_industry": _round(evidence.get("pct_rank_industry")),
        "pct_rank_industry_note": evidence.get("pct_rank_industry_note"),
        "series": list(evidence.get("series") or [])[-_SERIES_LIMIT:],
        "trend": _trend(list(evidence.get("series") or [])),
        "signal": signal,
        "conclusion": conclusion,
        "basis": basis,
        "source": source,
        "source_status": source_status,
        "degraded": degraded,
        "as_of": evidence.get("as_of"),
        "data_date": data_date or None,
        "requested_date": requested_date or None,
        "date_note": date_note or None,
        "note": evidence.get("note"),
        "flags": list(evidence.get("flags") or []),
        "scope": str(item.get("scope") or "stock"),
    }
    if evidence.get("market_sample_size") is not None:
        result["market_sample_size"] = evidence["market_sample_size"]
    if evidence.get("local_error"):
        result["local_error"] = evidence["local_error"]
    if degraded:
        result["fallback"] = {
            "from": "market" if is_fin_data_market_factor(item) else "tushare",
            "reason": primary_error,
            "local_error": evidence.get("local_error"),
            "same_metric_not_same_method": True,
        }
    attach_factor_read_guide(result, item, current=current, percentile=percentile)
    return result


async def build_factor_insight(
    ts_code: str,
    factors: list[Any],
    *,
    fetcher: FactorFetcher | None = None,
    trade_date: str | None = None,
    threshold_overrides: Mapping[str, Mapping[str, float]] | None = None,
    window: Any = None,
) -> dict[str, Any]:
    """Build bounded factor evidence; raw upstream tables never cross this API."""

    resolved = resolve_factor_requests(factors)
    canonical_code = _canonical_insight_code(ts_code, resolved)
    requested_date = _compact_date(trade_date) if trade_date else ""
    if trade_date and len(requested_date) != 8:
        raise ValueError("trade_date 必须是 YYYYMMDD")
    requested_date = requested_date or datetime.now(_TZ_SH).strftime("%Y%m%d")
    active_fetcher = fetcher or _fetch_fin_data
    local_cache = _RequestCache(active_fetcher)
    cross_section_date = ""
    if canonical_code and any(factor_supports_pct(item) for item in resolved):
        cross_section_date = await _resolve_preheated_cross_section_date(
            canonical_code, resolved, active_fetcher
        )
    results = await asyncio.gather(
        *(
            _build_one(
                item,
                canonical_code,
                requested_date,
                active_fetcher,
                local_cache,
                threshold_overrides,
                cross_section_date=cross_section_date,
            )
            for item in resolved
        )
    )
    grouped: dict[str, list[str]] = {}
    gaps: list[dict[str, str]] = []
    for insight in results:
        if window is not None and window != "":
            insight.setdefault("window", window)
        group_name = _SUMMARY_GROUP.get(insight["category"], insight["category"])
        grouped.setdefault(group_name, []).append(
            f"{insight['display_name']}：{insight['signal']}"
        )
        if insight["source"] == "unavailable":
            gaps.append(
                {
                    "factor_key": insight["factor_key"],
                    "display_name": insight["display_name"],
                    "reason": str(
                        insight.get("local_error")
                        or insight.get("note")
                        or "本地未接，需 Tushare"
                    ),
                }
            )
    payload = {
        "schema": "factor_insight/v1",
        "ts_code": canonical_code,
        "requested_trade_date": _iso_date(requested_date),
        "factor_count": len(results),
        "max_factors": MAX_FACTORS_PER_INSIGHT,
        "data_policy": (
            "全市场响应仅在程序内选取目标股票；"
            "未向 Agent 返回原始长表；序列最多10期。"
        ),
        "group_summary": grouped,
        "material_text": "\n".join(_material_line(insight) for insight in results),
        "insights": results,
        "gaps": gaps,
    }
    if window is not None and window != "":
        payload["window"] = window
    return payload


__all__ = [
    "DEFAULT_THRESHOLDS",
    "LOCAL_FACTOR_ERROR_CODES",
    "WINDOW_FACTOR_UNAVAILABLE",
    "build_factor_insight",
    "explicit_local_factor_error",
    "format_data_date_display",
    "format_precious_date_note",
    "interpret_signal",
    "is_precious_dated_request_miss",
    "precious_metal_factors_path",
    "precious_payload_as_of",
    "resolve_factor_value_dates",
    "window_factor_unavailable_error",
]
