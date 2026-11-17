#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DealCharts 数据源（免费无key）：美国注册基金/ETF 完整持仓，来自 SEC NPORT-P 季度披露。
- 搜索（按基金名称/关键词，不是 ticker）：https://dealcharts.org/.netlify/functions/search?query=xxx
- 持仓：https://dealcharts.org/llm/facts/fund/{fund-key}.json
- 数据：issuer_name/cusip/value_usd/pct_val/asset_cat/inv_country；季度更新约滞后 60 天
- 许可 CC-BY 4.0，无鉴权无速率限制（2026-08 实测）"""

from .common import http_get_json, to_float

NAME = "dealcharts"
PRIORITY = 1
SEARCH_URL = "https://dealcharts.org/.netlify/functions/search"
FACTS_URL = "https://dealcharts.org/llm/facts/fund"

ASSET_CAT = {
    "EC": "普通股", "EP": "优先股", "DBT": "债券", "STIV": "短期投资",
    "DE": "衍生品", "PF": "合伙/基金", "CASH": "现金", "OT": "其他",
}


def search(query, limit=8):
    data = http_get_json(SEARCH_URL, params={"query": query}, timeout=30)
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"DealCharts 未找到基金: {query}（请用基金名称/关键词搜索，如 vanguard total stock / ishares semiconductor）")
    rows = [{
        "key": x.get("key"),
        "name": x.get("nameShort") or x.get("nameLong"),
        "asof": x.get("asof"),
        "facts_url": x.get("facts_url"),
    } for x in data[: int(limit)]]
    return rows, query


def holdings(query, limit=20):
    """按名称/关键词搜索基金并返回其完整持仓（按权重降序，前 limit 条）"""
    data = http_get_json(SEARCH_URL, params={"query": query}, timeout=30)
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"DealCharts 未找到基金: {query}（请用基金名称/关键词，如 ishares semiconductor / vanguard total stock）")
    fund = data[0]
    facts_url = fund.get("facts_url")
    if not facts_url:
        raise RuntimeError(f"DealCharts 无持仓链接: {fund.get('nameShort')}")
    facts = http_get_json(facts_url, timeout=60)
    holdings_list = facts.get("holdings", []) if isinstance(facts, dict) else []
    if not holdings_list:
        raise RuntimeError(f"DealCharts 无持仓数据: {fund.get('nameShort')}")
    holdings_list = sorted(holdings_list, key=lambda h: to_float(h.get("pct_val")) or 0, reverse=True)
    summary = (facts or {}).get("summary", {}) or {}
    rows = []
    for i, h in enumerate(holdings_list[: int(limit)], 1):
        cat = h.get("asset_cat") or ""
        rows.append({
            "rank": i,
            "issuer_name": h.get("issuer_name"),
            "title": h.get("title"),
            "isin": h.get("isin"),
            "value_usd": to_float(h.get("value_usd")),
            "pct_val": to_float(h.get("pct_val")),
            "units": to_float(h.get("units")),
            "asset_cat": f"{cat}({ASSET_CAT.get(cat, '')})",
            "inv_country": h.get("inv_country"),
        })
    meta_name = fund.get("nameShort") or facts.get("name", query)
    dates = (facts or {}).get("dates", {}) or {}
    meta_extra = f"{meta_name} | 总持仓 {summary.get('total_positions')} | 总规模 ${(summary.get('total_value_usd') or 0) / 1e9:.1f}B | 报告期 {dates.get('reporting_period_end')}"
    return rows, meta_extra
