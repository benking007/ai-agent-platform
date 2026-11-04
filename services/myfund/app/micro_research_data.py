"""Public-only data bridge. Callers never choose an internal endpoint or identity.

The same projections serve author previews, anonymous shares and generation.
Neither watchlists, holdings, credentials nor arbitrary proxy requests exist here.
"""
from __future__ import annotations

import asyncio
import json
import re

from fastapi import HTTPException

from .proxy import _proxy_get

METHOD_PERMISSIONS = {"quote": "quote", "basicAnalysis": "basic_analysis", "basic_analysis": "basic_analysis",
                      "web_read": "web_read", "mcp_read": "mcp_read"}
_METRIC_KEYS = frozenset({"key", "label", "name", "value", "unit", "period", "as_of", "currency", "available", "missing_reason"})
_QUOTE_KEYS = frozenset({"price", "change", "change_pct", "open", "high", "low", "prev_close", "volume", "amount", "as_of", "currency", "name", "unit", "available", "missing_reason", "delay_minutes"})


def permission_for(method: str) -> str:
    permission = METHOD_PERMISSIONS.get(method)
    if permission is None:
        raise HTTPException(422, "不支持的数据方法")
    return permission


def _scalar(value):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:500]
    return None


def _stock_params(params: dict) -> tuple[str, str]:
    if not isinstance(params, dict) or set(params) - {"symbol", "market"}:
        raise HTTPException(422, "只支持 symbol 与 market 参数")
    symbol = params.get("symbol")
    market = params.get("market", "CN")
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z0-9.:-]{1,32}", symbol):
        raise HTTPException(422, "产品代码格式无效")
    if not isinstance(market, str) or market.upper() not in {"CN", "HK", "US"}:
        raise HTTPException(422, "市场仅支持 CN、HK、US")
    return symbol.upper(), market.upper()


def _basic_projection(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("invalid response")
    instrument = payload.get("subject") or payload.get("instrument") or payload.get("identity") or {}
    result = {"status": payload.get("status", "partial"),
              "instrument": {key: _scalar(instrument[key]) for key in ("symbol", "code", "name", "market", "exchange", "currency") if key in instrument},
              "modules": {}}
    for name in ("quote", "fundamentals", "valuation"):
        module = (payload.get("modules") or {}).get(name)
        if not isinstance(module, dict):
            continue
        shown = {key: _scalar(module[key]) for key in ("status", "as_of", "stale", "available") if key in module}
        shown["metrics"] = [{key: _scalar(value) for key, value in metric.items() if key in _METRIC_KEYS}
                            for metric in module.get("metrics", [])[:80] if isinstance(metric, dict)]
        shown["missing"] = [value[:100] for value in module.get("missing", [])[:40]
                            if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_:-]+", value)]
        shown["limitations"] = [value[:500] for value in module.get("limitations", [])[:20]
                                if isinstance(value, str) and not re.search(r"https?://|fin.data|yahoo|tushare|akshare|eastmoney|雅虎", value, re.I)]
        shown["items"] = []
        for row in module.get("items", [])[:12]:
            if not isinstance(row, dict):
                continue
            item = {key: _scalar(row[key]) for key in ("kind", "period", "as_of", "currency", "unit", "basis", "comparison") if key in row}
            if isinstance(row.get("values"), dict):
                item["values"] = {key: value for key, value in list(row["values"].items())[:32]
                                  if re.fullmatch(r"[a-z][a-z0-9_]{0,60}", key) and (value is None or type(value) in {int, float})}
            if item:
                shown["items"].append(item)
        result["modules"][name] = shown
    return result


async def query_public_data(method: str, params: dict) -> dict:
    permission = permission_for(method)
    if permission in {"web_read", "mcp_read"}:
        from .micro_research_external import query_external_data
        return await query_external_data(method, params)
    symbol, market = _stock_params(params)
    try:
        if permission == "quote":
            from .instrument_detail import identity, instrument_quote
            asset = identity(symbol=symbol, type={"CN": "stock", "HK": "hk", "US": "us"}[market], market=market, exchange="")
            raw = await asyncio.wait_for(instrument_quote(asset), 12)
            result = {"instrument": {key: _scalar(value) for key, value in (raw.get("instrument") or {}).items()
                                     if key in {"symbol", "code", "name", "market", "exchange", "currency"}},
                      "quote": {key: _scalar(value) for key, value in (raw.get("quote") or {}).items() if key in _QUOTE_KEYS}}
            if raw.get("errors"):
                result["status"] = "partial"
                result["message"] = "部分行情暂不可用，请稍后刷新"
        else:
            raw = await asyncio.wait_for(_proxy_get("/api/v1/composite/product-analysis",
                                                    {"query": symbol, "market": market, "focus": "fundamental"}, timeout=15), 17)
            result = _basic_projection(raw)
        if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode()) > 65536:
            raise ValueError("response exceeds bridge limit")
        return result
    except asyncio.CancelledError:
        raise
    except Exception:
        # Raw HTTP bodies can contain internal hosts or provider credentials.
        raise HTTPException(502, "数据暂时无法读取，请稍后刷新") from None
