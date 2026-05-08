# -*- coding: utf-8 -*-
"""
给 strategies/ 调用的便捷接口：
- get_leaders_by_industry(industry_code)  取某行业在池龙头
- get_industries_by_stock(stock_code)     反查股票所属行业龙头映射
- enrich_with_leader_tag(items, code_key) 给任意股票列表补 leader_tag/leader_tier 字段

便于现有策略（org_consensus / popular_org / topic_leaders / emo_strength）
直接叠加"是否行业龙头"维度做加权。
"""

from __future__ import annotations

from typing import Iterable, Optional

from .store import (
    list_active_leaders_by_industry,
    list_industries_by_stock,
    _norm_code,
)


def get_leaders_by_industry(industry_code: str) -> list[dict]:
    return list_active_leaders_by_industry(industry_code)


def get_industries_by_stock(stock_code: str) -> list[dict]:
    return list_industries_by_stock(stock_code, active_only=True)


def enrich_with_leader_tag(
    items: Iterable[dict],
    code_key: str = "stock_code",
) -> list[dict]:
    """对一批股票项追加 is_leader / leader_tier / leader_industries 字段。"""
    out = []
    for it in items:
        code = _norm_code(it.get(code_key) or it.get("symbol") or it.get("code") or "")
        if not code:
            it = dict(it)
            it["is_leader"] = False
            out.append(it)
            continue
        # A 股策略层默认只匹配 CN；港股龙头请显式传 listing=HK 查询
        inds = list_industries_by_stock(code, active_only=True, listing="CN")
        it = dict(it)
        if inds:
            best = min(inds, key=lambda x: x.get("tier", 99))
            it["is_leader"] = True
            it["leader_tier"] = best.get("tier")
            it["leader_industries"] = [
                {"code": x["industry_code"], "name": x.get("industry_name"), "tier": x["tier"]}
                for x in inds
            ]
        else:
            it["is_leader"] = False
        out.append(it)
    return out
