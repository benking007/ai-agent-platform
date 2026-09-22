#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
贵金属实时价格查询：
- 从黄金价格网 http://res.huangjinjiage.com.cn/jin.js 拉取最新贵金属报价，不落库。
- 供 FastAPI 路由 /api/v1/realtime/precious-metals 使用。
- 字段结构见 workspace/skills/precious-metals-report/贵金属API结构化说明.md
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests

DATA_URL = "http://res.huangjinjiage.com.cn/jin.js"
BEIJING_TZ = timezone(timedelta(hours=8))

# 产品键 -> 中文名、单位、类型（简报常用 6 种 + 纽约金银期货）
PRODUCT_MAP: Dict[str, Dict[str, str]] = {
    "hf_XAU": {"name": "伦敦金", "unit": "美元/盎司", "type": "现货黄金"},
    "hf_XAG": {"name": "伦敦银", "unit": "美元/盎司", "type": "现货白银"},
    "hf_XPT": {"name": "铂金", "unit": "美元/盎司", "type": "现货铂金"},
    "hf_XPD": {"name": "钯金", "unit": "美元/盎司", "type": "现货钯金"},
    "hf_GC": {"name": "纽约黄金", "unit": "美元/盎司", "type": "期货黄金"},
    "hf_SI": {"name": "纽约白银", "unit": "美元/盎司", "type": "期货白银"},
    "gds_AUTD": {"name": "黄金T+D", "unit": "元/克", "type": "延期交收"},
    "gds_AGTD": {"name": "白银T+D", "unit": "元/千克", "type": "延期交收"},
}

# 默认返回的产品键（与贵金属简报一致：6 种）
DEFAULT_PRODUCT_KEYS: List[str] = [
    "hf_XAU",
    "hf_XAG",
    "hf_XPT",
    "hf_XPD",
    "gds_AUTD",
    "gds_AGTD",
]


def _safe_float(values: List[str], index: int) -> Optional[float]:
    if index >= len(values) or not values[index] or values[index] in ("--", ""):
        return None
    try:
        return float(values[index])
    except ValueError:
        return None


def _parse_js_data(js_text: str) -> Dict[str, List[str]]:
    """解析 jin.js 中 var hq_str_xxx=\"...\" 得到 产品键 -> 字段列表。"""
    pattern = re.compile(r'var hq_str_([^=]+)="([^"]*)"')
    out: Dict[str, List[str]] = {}
    for key, value in pattern.findall(js_text):
        out[key] = [s.strip() for s in value.split(",")]
    return out


def _parse_one(
    product_key: str,
    values: List[str],
    meta: Dict[str, str],
) -> Optional[Dict[str, Any]]:
    """将一条产品的字段列表解析为结构化 dict。hf_ / gds_ 通用索引 0-8, 6=时间, 12=日期, 13=中文名。"""
    if len(values) < 9:
        return None
    current = _safe_float(values, 0)
    if current is None:
        return None
    open_price = _safe_float(values, 1)
    high = _safe_float(values, 2)
    low = _safe_float(values, 3)
    bid = _safe_float(values, 4)
    ask = _safe_float(values, 5)
    update_time = values[6] if len(values) > 6 else None
    last_close = _safe_float(values, 7)
    settlement = _safe_float(values, 8)
    date_str = values[12] if len(values) > 12 else None

    # jin.js 的 2/3、4/5 字段在部分产品上长期出现反序。现价本身仍可用，
    # 但未经约束的日内区间和盘口会让下游生成自相矛盾的结论。
    field_flags: Dict[str, Dict[str, Any]] = {
        "current_price": {"trusted": True, "status": "source_value"},
        "day_range": {"trusted": True, "status": "source_value"},
        "bid_ask": {"trusted": True, "status": "source_value"},
    }
    range_actions: List[str] = []
    if high is not None and low is not None and high < low:
        high, low = low, high
        range_actions.append("swapped_high_low")
    if high is not None and current > high:
        high = current
        range_actions.append("raised_high_to_current")
    if low is not None and current < low:
        low = current
        range_actions.append("lowered_low_to_current")
    if range_actions:
        field_flags["day_range"] = {
            "trusted": True,
            "status": "corrected",
            "actions": range_actions,
        }
    if bid is not None and ask is not None and bid > ask:
        # 上游没有稳定字段说明，不能擅自把二者当成可互换买卖盘；拒绝这组字段。
        bid = ask = None
        field_flags["bid_ask"] = {
            "trusted": False,
            "status": "rejected",
            "issue": "bid_gt_ask",
            "action": "nulled",
        }

    change: Optional[float] = None
    change_percent: Optional[float] = None
    change_from_open: Optional[float] = None
    change_percent_from_open: Optional[float] = None
    if last_close is not None and last_close != 0:
        change = current - last_close
        change_percent = (change / last_close) * 100
    if open_price is not None and open_price != 0:
        change_from_open = current - open_price
        change_percent_from_open = (change_from_open / open_price) * 100

    return {
        "product_key": product_key,
        "name": meta["name"],
        "type": meta["type"],
        "unit": meta["unit"],
        "current_price": round(current, 4),
        "open_price": round(open_price, 4) if open_price is not None else None,
        "high_price": round(high, 4) if high is not None else None,
        "low_price": round(low, 4) if low is not None else None,
        "bid_price": round(bid, 4) if bid is not None else None,
        "ask_price": round(ask, 4) if ask is not None else None,
        "last_close": round(last_close, 4) if last_close is not None else None,
        "settlement": round(settlement, 4) if settlement is not None else None,
        "update_time": update_time,
        "date": date_str,
        "change": round(change, 4) if change is not None else None,
        "change_percent": (
            round(change_percent, 2) if change_percent is not None else None
        ),
        "change_from_open": (
            round(change_from_open, 4) if change_from_open is not None else None
        ),
        "change_percent_from_open": (
            round(change_percent_from_open, 2)
            if change_percent_from_open is not None
            else None
        ),
        "field_flags": field_flags,
    }


def fetch_realtime_precious_metals(
    product_keys: Optional[List[str]] = None,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """
    拉取贵金属实时价格并返回结构化 JSON。
    :param product_keys: 要返回的产品键列表，如 ["hf_XAU","hf_XAG"]；为空则使用 DEFAULT_PRODUCT_KEYS。
    :param timeout: 请求超时秒数。
    :return: {"success", "source", "timestamp", "items", "data", "total_products"}
    """
    keys = product_keys if product_keys else DEFAULT_PRODUCT_KEYS
    keys = [k for k in keys if k in PRODUCT_MAP]
    if not keys:
        keys = DEFAULT_PRODUCT_KEYS

    # 进程级短 TTL（60s）：对齐贵金属页 60s 轮询 + 总览卡并打。
    # 同一组 keys 在 TTL 内复用上次结果，避免黄金价格网被多端点打爆。
    import time as _time
    global _PM_CACHE
    cache_key = tuple(sorted(keys))
    now = _time.time()
    cached = _PM_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _PM_CACHE_TTL:
        hit = dict(cached[1])
        hit["_cached"] = True
        return hit

    try:
        resp = requests.get(DATA_URL, timeout=timeout)
        resp.encoding = "utf-8"
        resp.raise_for_status()
        js_text = resp.text
    except Exception as e:
        return {
            "success": False,
            "error": "upstream_error",
            "detail": str(e),
            "source": "黄金价格网",
            "timestamp": datetime.now(BEIJING_TZ).isoformat(),
            "items": [],
            "data": {},
            "total_products": 0,
        }

    raw = _parse_js_data(js_text)
    items: List[Dict[str, Any]] = []
    data: Dict[str, Dict[str, Any]] = {}

    for pk in keys:
        if pk not in raw or pk not in PRODUCT_MAP:
            continue
        parsed = _parse_one(pk, raw[pk], PRODUCT_MAP[pk])
        if parsed:
            items.append(parsed)
            data[pk] = parsed

    result = {
        "success": True,
        "source": "黄金价格网",
        "timestamp": datetime.now(BEIJING_TZ).isoformat(),
        "items": items,
        "data": data,
        "total_products": len(items),
        "field_quality": {
            "validated": True,
            "rules": [
                "high_price>=low_price",
                "low_price<=current_price<=high_price",
                "bid_price<=ask_price",
            ],
        },
        "_cached": False,
    }
    _PM_CACHE[cache_key] = (now, result)
    return result


# ---- 进程级 TTL 缓存 ----
_PM_CACHE: Dict[tuple, tuple] = {}
_PM_CACHE_TTL = 60.0  # 秒；盘中 60s 短缓存，与前端 setInterval 对齐


__all__ = [
    "fetch_realtime_precious_metals",
    "PRODUCT_MAP",
    "DEFAULT_PRODUCT_KEYS",
    "DATA_URL",
]
