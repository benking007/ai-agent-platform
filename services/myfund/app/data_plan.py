# -*- coding: utf-8 -*-
"""Schema-v2 automation data-plan inference and compatibility defaults."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

DEFAULT_KLINE_WINDOW = "60d"
_WINDOW_RE = re.compile(r"^(\d{1,4})d$", re.I)


def infer_market(symbol: str) -> str:
    value = str(symbol or "").strip()
    lower = value.lower()
    upper = value.upper()
    if lower.startswith("hk") or upper.endswith(".HK"):
        return "HK"
    if upper.endswith((".SZ", ".SH", ".BJ")) or lower.startswith(("sh", "sz", "bj")):
        return "A"
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) == 5:
        return "HK"
    if len(digits) == 6:
        return "A"
    return "US" if any(ch.isalpha() for ch in value) else "A"


def _list_value(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
        return [part.strip() for part in value.split(",") if part.strip()]
    return []


def _symbols(task: Mapping[str, Any], params: Mapping[str, Any]) -> list[str]:
    out = _list_value(params.get("symbols")) or _list_value(task.get("symbols"))
    symbol = str(params.get("symbol") or "").strip()
    if symbol and symbol not in out:
        out.insert(0, symbol)
    return out


def _flag(raw: Mapping[str, Any], name: str, fallback: bool) -> bool:
    if name not in raw:
        return fallback
    value = raw.get(name)
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "off", "no"}
    return bool(value)


def _window(value: Any) -> str:
    text = str(value or DEFAULT_KLINE_WINDOW).strip().lower()
    match = _WINDOW_RE.fullmatch(text)
    if not match:
        return DEFAULT_KLINE_WINDOW
    return f"{max(1, min(3650, int(match.group(1))))}d"


def normalize_data_plan(
    raw_plan: Mapping[str, Any] | None,
    *,
    task: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the supported plan shape, including conservative legacy defaults."""
    task_values = dict(task or {})
    param_values = dict(params or {})
    raw = dict(raw_plan or {})
    task_type = str(task_values.get("task_type") or "").strip()
    intent = " ".join(
        str(task_values.get(key) or "")
        for key in ("name", "description", "prompt", "task_type")
    ).lower()
    report_default = task_type == "W6_SCHEDULED_REPORT"

    symbols = _symbols(task_values, param_values)
    quotes_raw = raw.get("quotes") if isinstance(raw.get("quotes"), Mapping) else {}
    if "symbols" in quotes_raw:
        symbols = _list_value(quotes_raw.get("symbols"))
    markets = {symbol: infer_market(symbol) for symbol in symbols}
    explicit_market = str(param_values.get("market") or "").strip().upper()
    if explicit_market in {"CN", "INDEX"}:
        explicit_market = "A"
    if explicit_market in {"A", "HK", "US"} and len(symbols) == 1:
        markets[symbols[0]] = explicit_market
    raw_markets = quotes_raw.get("markets")
    if isinstance(raw_markets, Mapping):
        for symbol, market in raw_markets.items():
            key = str(symbol).strip()
            value = str(market).strip().upper()
            if value in {"CN", "INDEX"}:
                value = "A"
            if key and value in {"A", "HK", "US", "FUND"}:
                markets[key] = value

    financial_default = report_default or any(
        word in intent for word in ("财报", "财务", "业绩", "基本面", "roe", "利润")
    )
    research_default = report_default or any(
        word in intent for word in ("研报", "评级", "目标价", "机构观点")
    )
    news_default = report_default or any(
        word in intent for word in ("新闻", "资讯", "快讯", "公告", "事件")
    )
    moneyflow_default = any(
        word in intent for word in ("资金流", "主力资金", "净流入", "净流出")
    )
    kline_default = any(
        word in intent
        for word in ("k线", "走势", "均线", "技术面", "ema", "rsi", "成交量")
    )
    kline_raw = raw.get("kline")
    if isinstance(kline_raw, Mapping):
        kline_enabled = _flag(kline_raw, "enabled", True)
        kline_window = _window(kline_raw.get("window"))
    elif "kline" in raw:
        kline_enabled = bool(kline_raw)
        kline_window = DEFAULT_KLINE_WINDOW
    else:
        kline_enabled = kline_default
        kline_window = DEFAULT_KLINE_WINDOW

    return {
        "quotes": {"symbols": symbols, "markets": markets},
        "financials": _flag(raw, "financials", financial_default),
        "research": _flag(raw, "research", research_default),
        "news": _flag(raw, "news", news_default),
        "moneyflow": _flag(raw, "moneyflow", moneyflow_default),
        "kline": {"enabled": kline_enabled, "window": kline_window},
    }
