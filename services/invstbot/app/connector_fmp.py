# -*- coding: utf-8 -*-
"""Financial Modeling Prep 稳定版 REST。

官方也有托管 MCP（``https://financialmodelingprep.com/mcp?apikey=``），
但 key 在查询串里，而且工具集包含行情。这里改走文档里的 ``apikey`` 请求头，
只露出公司画像和财务报表，并丢掉价格字段。A 股代码直接拒绝。
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlencode

from .connector_oauth import ConnectorError, http_request

_HOST = "https://financialmodelingprep.com/stable"
_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,14}$")
_A_SHARE_RE = re.compile(r"^\d{6}(\.(SH|SZ|SS|BJ))?$", re.IGNORECASE)
_QUOTE_FIELDS = frozenset(
    {
        "price",
        "changes",
        "change",
        "changePercentage",
        "changesPercentage",
        "volume",
        "avgVolume",
        "dayLow",
        "dayHigh",
        "open",
        "previousClose",
        "range",
        "lastDiv",
    }
)
_STATEMENT_FIELDS = (
    "date",
    "period",
    "revenue",
    "grossProfit",
    "operatingIncome",
    "netIncome",
    "eps",
    "ebitda",
)
_CASH_FIELDS = ("date", "period", "operatingCashFlow", "capitalExpenditure", "freeCashFlow", "netIncome")
_METRIC_FIELDS = (
    "date",
    "period",
    "marketCap",
    "peRatio",
    "pbRatio",
    "enterpriseValue",
    "earningsYield",
    "freeCashFlowYield",
)
_PROFILE_FIELDS = (
    "symbol",
    "companyName",
    "currency",
    "exchange",
    "sector",
    "industry",
    "country",
    "ceo",
    "fullTimeEmployees",
    "ipoDate",
    "marketCap",
    "beta",
    "description",
)


def _tool(name: str, description: str) -> dict:
    return {
        "name": name,
        "description": description,
        "local": True,
        "inputSchema": {
            "type": "object",
            "properties": {"symbol": {"type": "string", "description": "例如 AAPL，不要填 A 股代码"}},
            "required": ["symbol"],
        },
    }


def tool_defs() -> list[dict]:
    note = "只读全球财务。不要用于 A股行情、日线、估值或基金净值。"
    return [
        _tool("company_profile", f"公司画像，已去掉实时价格。{note}"),
        _tool("income_statement", f"利润表，最近几期。{note}"),
        _tool("balance_sheet", f"资产负债表，最近几期。{note}"),
        _tool("cash_flow", f"现金流量表，最近几期。{note}"),
        _tool("key_metrics", f"关键财务指标。{note}"),
    ]


def probe(api_key: str) -> None:
    parsed = _get("profile", api_key, {"symbol": "AAPL"})
    if isinstance(parsed, dict):
        message = str(parsed.get("Error Message") or parsed.get("message") or "")
        if "api key" in message.lower() or "apikey" in message.lower():
            raise ConnectorError(
                "API key 无效。请到 financialmodelingprep.com 的 Dashboard 复制完整 key。",
                status_code=400,
            )
        raise ConnectorError("FMP 暂时不可用，请稍后再试。", status_code=502)
    if not isinstance(parsed, list):
        raise ConnectorError("FMP 暂时不可用，请稍后再试。", status_code=502)


def invoke(name: str, arguments: dict | None, cred: dict) -> str:
    args = arguments if isinstance(arguments, dict) else {}
    symbol = _symbol(str(args.get("symbol") or ""))
    key = str(cred.get("api_key") or cred.get("access_token") or "")
    if name == "company_profile":
        return _profile(key, symbol)
    if name == "income_statement":
        return _table("income-statement", key, symbol, _STATEMENT_FIELDS, "利润表")
    if name == "balance_sheet":
        return _table("balance-sheet-statement", key, symbol, _STATEMENT_FIELDS[:1] + ("totalAssets", "totalLiabilities", "totalEquity", "cashAndCashEquivalents"), "资产负债表")
    if name == "cash_flow":
        return _table("cash-flow-statement", key, symbol, _CASH_FIELDS, "现金流量表")
    if name == "key_metrics":
        return _table("key-metrics", key, symbol, _METRIC_FIELDS, "关键指标")
    raise ConnectorError("这个工具不能调用", status_code=400)


def _profile(key: str, symbol: str) -> str:
    parsed = _expect_rows(_get("profile", key, {"symbol": symbol}), symbol)
    row = _strip_quote(parsed[0])
    lines = [f"{row.get('companyName') or symbol}（{symbol}）"]
    for field in _PROFILE_FIELDS:
        if field in {"symbol", "companyName"}:
            continue
        value = row.get(field)
        if value in (None, ""):
            continue
        text = str(value).replace("\n", " ")
        if field == "description":
            text = text[:500]
        lines.append(f"{field}: {text}")
    lines.append("已去掉实时价格。不要把这里当成 A股行情。")
    return "\n".join(lines)[:4000]


def _table(path: str, key: str, symbol: str, fields: tuple[str, ...], title: str) -> str:
    parsed = _expect_rows(_get(path, key, {"symbol": symbol, "limit": "4"}), symbol)
    lines = [f"{symbol} {title}"]
    for row in parsed[:4]:
        if not isinstance(row, dict):
            continue
        clean = _strip_quote(row)
        bits = [f"{field}={clean.get(field)}" for field in fields if clean.get(field) not in (None, "")]
        if bits:
            lines.append("- " + " ".join(bits))
    if len(lines) == 1:
        return f"{symbol} 没有返回{title}。"
    lines.append("不要把这些数字用于 A股行情或基金净值。")
    return "\n".join(lines)[:4000]


def _get(path: str, api_key: str, params: dict[str, str]) -> Any:
    query = urlencode(params)
    status, data, text = http_request(
        "GET",
        f"{_HOST}/{path}?{query}",
        headers={"apikey": api_key, "Accept": "application/json"},
        secrets=[api_key],
        text_limit=100000,
    )
    parsed = data
    if parsed is None and text.strip():
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
    if status in {401, 403}:
        raise ConnectorError(
            "API key 无效。请到 financialmodelingprep.com 的 Dashboard 复制完整 key。",
            status_code=400,
        )
    if status != 200:
        raise ConnectorError("FMP 暂时不可用，请稍后再试。", status_code=502)
    return parsed


def _expect_rows(parsed: Any, symbol: str) -> list[dict]:
    if isinstance(parsed, dict):
        message = str(parsed.get("Error Message") or parsed.get("message") or "")
        if "api key" in message.lower():
            raise ConnectorError(
                "API key 无效。请到 financialmodelingprep.com 的 Dashboard 复制完整 key。",
                status_code=400,
            )
        raise ConnectorError("FMP 暂时不可用，请稍后再试。", status_code=502)
    if not isinstance(parsed, list) or not parsed:
        raise ConnectorError(f"FMP 没有 {symbol} 的数据。", status_code=502)
    rows = [row for row in parsed if isinstance(row, dict)]
    if not rows:
        raise ConnectorError(f"FMP 没有 {symbol} 的数据。", status_code=502)
    return rows


def _symbol(raw: str) -> str:
    symbol = (raw or "").strip().upper()
    if _A_SHARE_RE.fullmatch(symbol) or symbol.endswith((".SS", ".SZ", ".SH", ".BJ")):
        raise ConnectorError("A股行情、日线和估值请用内置数据，不要用 FMP。", status_code=400)
    if not _SYMBOL_RE.fullmatch(symbol):
        raise ConnectorError("代码格式不正确。请使用例如 AAPL 这样的全球代码。", status_code=400)
    return symbol


def _strip_quote(row: dict) -> dict:
    return {key: value for key, value in row.items() if key not in _QUOTE_FIELDS}
