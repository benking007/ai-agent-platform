# -*- coding: utf-8 -*-
"""行情时区与日期时间统一模块。

职责边界：
1. 市场逻辑（交易日、K 线归日、历史区间截断、开闭市时段、鲜度窗口）严格锁定标的所在交易所时区：
   - CN（A 股、指数、ETF、可转债、逆回购、场外基金、上金所 SGE）：Asia/Shanghai
   - HK（港股、港股指数）：Asia/Hong_Kong
   - US（美股、美股指数）：America/New_York（自动处理夏冬令时）
   - GLOBAL / FX（国际贵金属 XAUUSD/XAGUSD/GC、外汇日切）：America/New_York（自动处理夏冬令时）
2. 面向用户的行情展示时间戳统一换算为北京时间（Asia/Shanghai, UTC+8），不跟随个人偏好时区，
   杜绝裸显 `.000000Z` 或截掉 `Z` 导致少 8 小时。
3. 所有无时区字符串（naive datetime）必须在边界处显式声明来源时区，消除多套冲突默认约定。
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

try:
    from .time_semantics import UTC, ensure_utc, resolve_timezone, utc_now
except Exception:
    # tasksdk 在隔离脚本子进程中独立导入时无 app.config 上下文，回退纯标准库实现。
    from zoneinfo import ZoneInfoNotFoundError

    UTC = timezone.utc

    def resolve_timezone(value: str | tzinfo | None, *, fallback: str = "UTC") -> tzinfo:
        if isinstance(value, tzinfo):
            return value
        name = str(value or fallback).strip() or fallback
        try:
            return ZoneInfo(name)
        except (ValueError, ZoneInfoNotFoundError):
            return ZoneInfo(fallback)

    def utc_now() -> datetime:
        return datetime.now(UTC)

    def ensure_utc(value: datetime, *, naive_timezone: str | tzinfo = UTC) -> datetime:
        source = value
        if source.tzinfo is None:
            source = source.replace(tzinfo=resolve_timezone(naive_timezone))
        return source.astimezone(UTC)

BEIJING_TIMEZONE_NAME = "Asia/Shanghai"
HONG_KONG_TIMEZONE_NAME = "Asia/Hong_Kong"
NEW_YORK_TIMEZONE_NAME = "America/New_York"

BEIJING_TZ = ZoneInfo(BEIJING_TIMEZONE_NAME)
HONG_KONG_TZ = ZoneInfo(HONG_KONG_TIMEZONE_NAME)
NEW_YORK_TZ = ZoneInfo(NEW_YORK_TIMEZONE_NAME)

MARKET_TIMEZONES: dict[str, str] = {
    "CN": BEIJING_TIMEZONE_NAME,
    "HK": HONG_KONG_TIMEZONE_NAME,
    "US": NEW_YORK_TIMEZONE_NAME,
    "GLOBAL": NEW_YORK_TIMEZONE_NAME,
    "FX": NEW_YORK_TIMEZONE_NAME,
}

_MARKET_ALIASES: dict[str, str] = {
    "CN": "CN",
    "A": "CN",
    "ASHARE": "CN",
    "CN-A": "CN",
    "SH": "CN",
    "SZ": "CN",
    "BJ": "CN",
    "XSHG": "CN",
    "XSHE": "CN",
    "BSE": "CN",
    "OF": "CN",
    "O": "CN",
    "SGE": "CN",
    "CSI": "CN",
    "SI": "CN",
    "STOCK": "CN",
    "FUND": "CN",
    "ETF": "CN",
    "HK": "HK",
    "HKG": "HK",
    "HKEX": "HK",
    "XHKG": "HK",
    "US": "US",
    "USA": "US",
    "NASDAQ": "US",
    "NYSE": "US",
    "AMEX": "US",
    "GLOBAL": "GLOBAL",
    "COMEX": "GLOBAL",
    "CME": "GLOBAL",
    "FX": "FX",
    "FOREX": "FX",
}

_GLOBAL_METAL_CODES = frozenset({"XAUUSD", "XAGUSD", "GC", "HF_XAU", "HF_XAG", "HF_GC"})
_CN_METAL_CODES = frozenset({"AU9999", "AUTD", "GDS_AUTD", "AU(T+D)", "AU99.99"})
_FX_CODES = frozenset({"USDCNY", "HKDCNY", "WHUSDCNY", "WHHKDCNY", "USDCNH", "DXY"})

_DATE_COMPACT_RE = re.compile(r"^\d{8}$")
_DATE_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TS_COMPACT_14_RE = re.compile(r"^\d{14}$")
_HMS_RE = re.compile(r"^\d{2}:\d{2}(?::\d{2})?$")
_TS_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}"
    r"(?:\.\d+)?(?:[Zz]|[+-]\d{2}:?\d{2})?$"
)


def normalize_market_code(
    market: str | None = None,
    *,
    asset_kind: str | None = None,
    symbol: str | None = None,
) -> str:
    """将市场/类型/代码归一化为 CN / HK / US / GLOBAL / FX。"""
    sym_upper = str(symbol or "").strip().upper()
    if sym_upper in _GLOBAL_METAL_CODES:
        return "GLOBAL"
    if sym_upper in _CN_METAL_CODES:
        return "CN"
    if sym_upper in _FX_CODES or sym_upper.endswith(".FXCM"):
        return "FX"

    raw_market = str(market or "").strip().upper()
    if raw_market in _MARKET_ALIASES:
        return _MARKET_ALIASES[raw_market]

    if sym_upper:
        if sym_upper.endswith(".HK") or (sym_upper.startswith("HK") and len(sym_upper) >= 5):
            return "HK"
        if sym_upper.endswith(".US") or sym_upper.startswith(("US", "NASDAQ:", "NYSE:", "AMEX:", "$")):
            if not sym_upper.startswith("USDCN"):
                return "US"
        if sym_upper.endswith((".SH", ".SZ", ".BJ", ".OF", ".CSI", ".SI")):
            return "CN"
        if sym_upper.startswith(("SH", "SZ", "BJ")) and sym_upper[2:].isdigit():
            return "CN"
        if re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", sym_upper) and not sym_upper.isdigit():
            return "US"

    kind_upper = str(asset_kind or "").strip().upper()
    if kind_upper in _MARKET_ALIASES:
        return _MARKET_ALIASES[kind_upper]
    return "CN"


def market_timezone_name(
    market: str | None = None,
    *,
    asset_kind: str | None = None,
    symbol: str | None = None,
) -> str:
    code = normalize_market_code(market, asset_kind=asset_kind, symbol=symbol)
    return MARKET_TIMEZONES.get(code, BEIJING_TIMEZONE_NAME)


def market_timezone(
    market: str | None = None,
    *,
    asset_kind: str | None = None,
    symbol: str | None = None,
) -> tzinfo:
    return resolve_timezone(
        market_timezone_name(market, asset_kind=asset_kind, symbol=symbol),
        fallback=BEIJING_TIMEZONE_NAME,
    )


def market_now(
    market: str | None = None,
    *,
    now: datetime | None = None,
    asset_kind: str | None = None,
    symbol: str | None = None,
) -> datetime:
    current = ensure_utc(now) if now is not None else utc_now()
    return current.astimezone(
        market_timezone(market, asset_kind=asset_kind, symbol=symbol)
    )


def market_today(
    market: str | None = None,
    *,
    now: datetime | None = None,
    asset_kind: str | None = None,
    symbol: str | None = None,
) -> date:
    return market_now(
        market, now=now, asset_kind=asset_kind, symbol=symbol
    ).date()


def is_date_only(value: Any) -> bool:
    if isinstance(value, date) and not isinstance(value, datetime):
        return True
    if not isinstance(value, str):
        return False
    text = value.strip()
    return bool(_DATE_COMPACT_RE.fullmatch(text) or _DATE_ISO_RE.fullmatch(text))


def parse_trade_date(value: Any) -> date | None:
    """仅解析纯交易日（YYYYMMDD / YYYY-MM-DD / date）；不接受时间戳盲切。"""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if _DATE_COMPACT_RE.fullmatch(text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    elif not _DATE_ISO_RE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def parse_market_ts(
    value: Any,
    *,
    naive_tz: str | tzinfo = UTC,
    date_hint: str | date | None = None,
) -> datetime | None:
    """将行情时间戳解析为 aware UTC datetime。

    纯交易日（YYYYMMDD / YYYY-MM-DD）返回 None，调用方应走 parse_trade_date 或 session_day。
    """
    if isinstance(value, datetime):
        return ensure_utc(value, naive_timezone=naive_tz)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or is_date_only(text):
        return None

    if _HMS_RE.fullmatch(text):
        if date_hint is None:
            return None
        day = parse_trade_date(date_hint)
        if day is None:
            return None
        if len(text) == 5:
            text = f"{text}:00"
        text = f"{day.isoformat()}T{text}"

    if _TS_COMPACT_14_RE.fullmatch(text):
        try:
            parsed = datetime.strptime(text, "%Y%m%d%H%M%S")
        except ValueError:
            return None
        return ensure_utc(parsed, naive_timezone=naive_tz)

    if not _TS_ISO_RE.fullmatch(text):
        return None

    normalized = text
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    elif re.search(r"[+-]\d{4}$", normalized):
        normalized = normalized[:-2] + ":" + normalized[-2:]
    if " " in normalized and "T" not in normalized:
        normalized = normalized.replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return ensure_utc(parsed, naive_timezone=naive_tz)


def session_day(
    stamp: Any,
    market: str | None = None,
    *,
    naive_tz: str | tzinfo = UTC,
    asset_kind: str | None = None,
    symbol: str | None = None,
    date_hint: str | date | None = None,
) -> str | None:
    """将交易日或行情时间戳归属为标的所在交易所的交易日（YYYY-MM-DD）。"""
    d = parse_trade_date(stamp)
    if d is not None:
        return d.isoformat()
    dt = parse_market_ts(stamp, naive_tz=naive_tz, date_hint=date_hint)
    if dt is None:
        return None
    zone = market_timezone(market, asset_kind=asset_kind, symbol=symbol)
    return dt.astimezone(zone).date().isoformat()


def format_beijing_iso(
    value: Any,
    *,
    naive_tz: str | tzinfo = UTC,
    date_hint: str | date | None = None,
) -> str | None:
    """将行情时间规范化为北京时间 RFC3339（YYYY-MM-DDTHH:MM:SS+08:00）；纯日期规范为 YYYY-MM-DD。"""
    d = parse_trade_date(value)
    if d is not None:
        return d.isoformat()
    dt = parse_market_ts(value, naive_tz=naive_tz, date_hint=date_hint)
    if dt is None:
        return None
    localized = dt.astimezone(BEIJING_TZ)
    return localized.isoformat(timespec="seconds")


def format_beijing_display(
    value: Any,
    *,
    naive_tz: str | tzinfo = UTC,
    date_hint: str | date | None = None,
    include_seconds: bool = True,
    include_tz_label: bool = False,
) -> str | None:
    """格式化为面向用户展示的北京时间文本（无 T、无 .000000Z）。"""
    d = parse_trade_date(value)
    if d is not None:
        return d.isoformat()
    dt = parse_market_ts(value, naive_tz=naive_tz, date_hint=date_hint)
    if dt is None:
        return None
    localized = dt.astimezone(BEIJING_TZ)
    fmt = "%Y-%m-%d %H:%M:%S" if include_seconds else "%Y-%m-%d %H:%M"
    text = localized.strftime(fmt)
    if include_tz_label:
        return f"{text} 北京时间"
    return text


def normalize_quote_as_of(
    value: Any,
    *,
    naive_tz: str | tzinfo = UTC,
    date_hint: str | date | None = None,
) -> str | None:
    """规范化单品/行情 `as_of` 字段；非时间文本（如 TTM）保留原值，空值返回 None。"""
    if value is None:
        return None
    formatted = format_beijing_iso(value, naive_tz=naive_tz, date_hint=date_hint)
    if formatted is not None:
        return formatted
    text = str(value).strip()
    return text or None


def is_within_window(
    value: Any,
    seconds: float,
    *,
    now: datetime | None = None,
    naive_tz: str | tzinfo = UTC,
    max_future_skew_seconds: float = 60.0,
) -> bool:
    """校验时间戳是否落在 [now - seconds, now + max_future_skew_seconds] 鲜度窗口内。"""
    dt = parse_market_ts(value, naive_tz=naive_tz)
    if dt is None:
        return False
    ref = ensure_utc(now) if now is not None else utc_now()
    delta = (ref - dt).total_seconds()
    return -abs(float(max_future_skew_seconds)) <= delta <= float(seconds)
