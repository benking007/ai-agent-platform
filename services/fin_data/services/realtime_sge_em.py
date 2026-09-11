#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上海黄金交易所（SGE）现货合约实时报价 —— 东方财富 push2。

填补 Tushare `sge_daily` 只能拿收盘日线、上金所现货无盘中实时接口的缺口。
区别于 `realtime_precious_metals.py`（黄金价格网，只有 T+D / 伦敦金等）。

策略：
- 默认走批量端点 `ulist.np/get`（单次拿多个合约的 current+open+pct），
  字段简（f2/f3/f17），但请求少，稳定性高。
- 通过 `aspd_em_client.em_get()` 走统一节流 + session 复用 + 防封 IP。
- 东财短超时失败后，回退同一生产已用的黄金价格网 jin.js SGE 字段；
  响应显式标注 fallback，不与 Tushare 日线混用。

字段（×100 整数还原元/克）：
  f2 现价 / f17 开盘 / f3 涨跌幅 / f18 昨收（SGE 现货无独立结算价，昨结算=昨收）
"""

from __future__ import annotations

import time as _time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests

from clients.aspd_em_client import EmHttpError, em_get
from core.eastmoney_config import eastmoney_ut_token
from services.realtime_precious_metals import DATA_URL as HJJ_DATA_URL
from services.realtime_precious_metals import _parse_js_data

BEIJING_TZ = timezone(timedelta(hours=8))

ULIST_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
SINGLE_URL = "https://push2.eastmoney.com/api/qt/stock/get"
UT_TOKEN = eastmoney_ut_token()

# 批量端点：f18 为东财昨收（与 crawl_kline_stats 同字段）。SGE 现货无独立结算价。
ULIST_FIELDS = "f2,f3,f12,f14,f17,f18"
# 单只端点的字段集（数据更全）
SINGLE_FIELDS = "f43,f44,f45,f46,f60,f86,f169,f170,f171"

# SGE 现货品种映射：ts_code -> 东财 secid + 元数据
# secid 前缀 118 = 上海黄金交易所；东财已收录
PRODUCT_MAP: Dict[str, Dict[str, str]] = {
    "AU9999":  {"secid": "118.AU9999",  "name": "黄金9999",      "unit": "元/克",  "type": "现货"},
    "AU9995":  {"secid": "118.AU9995",  "name": "黄金9995",      "unit": "元/克",  "type": "现货"},
    "AU100G":  {"secid": "118.AU100G",  "name": "黄金100g",      "unit": "元/克",  "type": "现货"},
    "iAu999":  {"secid": "118.iAu999",  "name": "国际版黄金999",  "unit": "元/克",  "type": "现货"},
    "iAu9999": {"secid": "118.iAu9999", "name": "国际版黄金9999", "unit": "元/克",  "type": "现货"},
    "iAu995":  {"secid": "118.iAu995",  "name": "国际版黄金995",  "unit": "元/克",  "type": "现货"},
    "PT9995":  {"secid": "118.PT9995",  "name": "铂金9995",       "unit": "元/克",  "type": "现货"},
    "Ag9999":  {"secid": "118.Ag9999",  "name": "白银9999",       "unit": "元/千克", "type": "现货"},
    "Ag999":   {"secid": "118.Ag999",   "name": "白银999",        "unit": "元/千克", "type": "现货"},
}

DEFAULT_PRODUCT_KEYS: List[str] = ["AU9999", "AU9995", "iAu995", "PT9995"]

# 黄金价格网的同一生产上游也暴露部分 SGE 合约。它只在东财快速失败时启用，
# 不改变首选源，也不涉及 Tushare。
HJJ_PRODUCT_KEYS = {
    "AU9999": "SGE_AU9999",
    "AU9995": "SGE_AU9995",
    "iAu9999": "SGE_IAU99_99",
}

# 进程级短缓存。东财故障期不应每秒重复走超时 + fallback。
_SGE_CACHE: Dict[str, tuple] = {}
_SGE_CACHE_TTL = 15.0
_SGE_EM_TIMEOUT = 1.2


def _scale_price(v) -> Optional[float]:
    """push2 价格字段都是 ×100 后的整数，÷100 还原。"""
    if v is None or v == "" or v == "-":
        return None
    try:
        f = float(v)
        if f == 0:
            return None
        return round(f / 100.0, 4)
    except (TypeError, ValueError):
        return None


def _scale_pct(v) -> Optional[float]:
    """涨跌幅 / 振幅字段都是 ×100（例如 -262 表示 -2.62%）。"""
    if v is None or v == "" or v == "-":
        return None
    try:
        return round(float(v) / 100.0, 4)
    except (TypeError, ValueError):
        return None


def _fetch_batch(
    secids: List[str],
    retries: int = 1,
    timeout: float = _SGE_EM_TIMEOUT,
) -> Optional[List[Dict[str, Any]]]:
    """通过 ulist.np 批量拉取；短超时快速交给同源 fallback。"""
    import logging
    log = logging.getLogger(__name__)
    secid_str = ",".join(secids)
    last_status: Optional[int] = None
    for attempt in range(retries):
        try:
            resp = em_get(
                ULIST_URL,
                params={"secids": secid_str, "fields": ULIST_FIELDS, "ut": UT_TOKEN},
                timeout=timeout,
            )
        except EmHttpError:
            continue
        last_status = resp.status_code
        if resp.status_code >= 500:
            # nginx 502/503/504 都视为 LB 抖动，短暂等待后重试
            _time.sleep(0.1 * (attempt + 1))
            continue
        if resp.status_code != 200:
            return None
        try:
            body = resp.json()
        except ValueError:
            continue
        if body.get("rc") != 0:
            continue
        diff = (body.get("data") or {}).get("diff")
        if diff:
            return diff
    if last_status and last_status >= 500:
        log.info("sge_fetch_batch exhausted retries, last_status=%d secids=%s", last_status, secid_str)
    return None


def _hjj_float(values: List[str], index: int) -> Optional[float]:
    if index >= len(values):
        return None
    raw = str(values[index] or "").strip().removesuffix("%")
    if not raw or raw in {"--", "NaN"}:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _fetch_hjj_sge(keys: List[str], timeout: float = 2.0) -> Dict[str, Dict[str, Any]]:
    """从现有 jin.js 上游解析 SGE 现货；仅作为东财失败后的已标注 fallback。"""
    wanted = {key: HJJ_PRODUCT_KEYS[key] for key in keys if key in HJJ_PRODUCT_KEYS}
    if not wanted:
        return {}
    try:
        resp = requests.get(HJJ_DATA_URL, timeout=timeout)
        resp.encoding = "utf-8"
        resp.raise_for_status()
        raw = _parse_js_data(resp.text)
    except requests.RequestException:
        return {}

    out: Dict[str, Dict[str, Any]] = {}
    for key, raw_key in wanted.items():
        values = raw.get(raw_key) or []
        current = _hjj_float(values, 3)
        if current is None or current <= 0:
            continue
        previous = _hjj_float(values, 5)
        open_price = _hjj_float(values, 6)
        high = _hjj_float(values, 7)
        low = _hjj_float(values, 8)
        if high is not None and low is not None and high < low:
            high, low = low, high
        high = max(high, current) if high is not None else current
        low = min(low, current) if low is not None else current
        raw_as_of = str(values[16] or "").strip() if len(values) > 16 else ""
        date_part, _, time_part = raw_as_of.partition(" ")
        pct = _hjj_float(values, 17)
        change = current - previous if previous is not None else None
        meta = PRODUCT_MAP[key]
        out[key] = {
            "product_key": key,
            "ts_code": key,
            "secid": meta["secid"],
            "name": meta["name"],
            "type": meta["type"],
            "unit": meta["unit"],
            "current_price": round(current, 4),
            "open_price": open_price,
            "high_price": high,
            "low_price": low,
            "last_close": previous,
            "change": round(change, 4) if change is not None else None,
            "change_percent": pct,
            "amplitude": None,
            "update_time": time_part or None,
            "date": date_part or None,
            "_data_level": "jin.js_sge_fallback",
            "field_flags": {
                "current_price": {"trusted": True, "status": "source_value"},
                "day_range": {"trusted": True, "status": "validated"},
            },
        }
    return out


def _imply_last_close(current: float, pct: Optional[float]) -> Optional[float]:
    """用同源涨跌幅反推昨收。pct 已是百分数（如 -1.41）。"""
    if pct is None or pct <= -100:
        return None
    implied = current / (1.0 + pct / 100.0)
    if implied <= 0:
        return None
    return round(implied, 4)


def _apply_last_close(item: Dict[str, Any], last_close: float, status: str) -> None:
    item["last_close"] = last_close
    current = item.get("current_price")
    if current is not None:
        item["change"] = round(float(current) - last_close, 4)
    flags = item.setdefault("field_flags", {})
    flags["last_close"] = {
        "trusted": status in {"source_value", "jin.js_overlay"},
        "status": status,
    }


def _parse_ulist_item(
    raw: Dict[str, Any],
    meta: Dict[str, str],
    ts_code: str,
) -> Optional[Dict[str, Any]]:
    """从 ulist 单行解析：现价 / 开盘 / 涨跌幅 / 昨收(f18)。"""
    current = _scale_price(raw.get("f2"))
    if current is None:
        return None
    open_p = _scale_price(raw.get("f17"))
    pct = _scale_pct(raw.get("f3"))
    last_close = _scale_price(raw.get("f18"))

    change = None
    if last_close is not None:
        change = round(current - last_close, 4)
    elif open_p is not None:
        change = round(current - open_p, 4)

    now = datetime.now(BEIJING_TZ)
    item: Dict[str, Any] = {
        "product_key": ts_code,
        "ts_code": ts_code,
        "secid": meta["secid"],
        "name": meta["name"],
        "type": meta["type"],
        "unit": meta["unit"],
        "current_price": current,
        "open_price": open_p,
        "high_price": None,
        "low_price": None,
        "last_close": last_close,
        "change": change,
        "change_percent": pct,
        "amplitude": None,
        "update_time": now.strftime("%H:%M:%S"),
        "date": now.strftime("%Y-%m-%d"),
        "_data_level": "ulist",
    }
    if last_close is not None:
        _apply_last_close(item, last_close, "source_value")
    return item


def fetch_realtime_sge(
    product_keys: Optional[List[str]] = None,
    timeout: float = 6.0,
) -> Dict[str, Any]:
    """拉取 SGE 现货合约的实时报价（批量端点）。

    :param product_keys: 要返回的合约 ts_code list；为空用 DEFAULT_PRODUCT_KEYS。
    :param timeout: 东财腿超时上限，服务内再收紧到 1.2 秒。
    :return: 标准结构（success / source / timestamp / items / data / total_products）。
    """
    keys = product_keys if product_keys else DEFAULT_PRODUCT_KEYS
    keys = [k for k in keys if k in PRODUCT_MAP]
    if not keys:
        keys = DEFAULT_PRODUCT_KEYS

    cache_key = ",".join(sorted(keys))
    now = _time.time()
    cached = _SGE_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _SGE_CACHE_TTL:
        return cached[1]

    secids = [PRODUCT_MAP[k]["secid"] for k in keys]
    diff = _fetch_batch(secids, timeout=min(max(float(timeout), 0.2), _SGE_EM_TIMEOUT))

    items: List[Dict[str, Any]] = []
    data: Dict[str, Dict[str, Any]] = {}
    failed: List[str] = []

    used_eastmoney = diff is not None
    if diff is None:
        failed = list(keys)
    else:
        # 按 f12（合约代码）反查我们的 ts_code（大小写敏感）
        by_code = {row.get("f12"): row for row in diff if row.get("f12")}
        for k in keys:
            meta = PRODUCT_MAP[k]
            # secid 形如 118.AU9999；f12 是 AU9999
            raw_code = meta["secid"].split(".", 1)[-1]
            row = by_code.get(raw_code)
            if row is None:
                failed.append(k)
                continue
            parsed = _parse_ulist_item(row, meta, k)
            if parsed:
                items.append(parsed)
                data[k] = parsed
            else:
                failed.append(k)

    used_hjj = False
    missing_prev = [k for k, row in data.items() if row.get("last_close") is None]
    hjj_keys = list(dict.fromkeys([*failed, *missing_prev]))
    fallback = _fetch_hjj_sge(hjj_keys) if hjj_keys else {}
    if fallback:
        used_hjj = True
        for key in list(failed):
            parsed = fallback.get(key)
            if parsed:
                items.append(parsed)
                data[key] = parsed
                failed.remove(key)
        for key, parsed in fallback.items():
            target = data.get(key)
            prev = parsed.get("last_close")
            if target is None or prev is None or target.get("last_close") is not None:
                continue
            _apply_last_close(target, float(prev), "jin.js_overlay")

    for row in items:
        if row.get("last_close") is not None:
            continue
        current = row.get("current_price")
        pct = row.get("change_percent")
        if current is None:
            continue
        implied = _imply_last_close(float(current), pct)
        if implied is not None:
            _apply_last_close(row, implied, "implied_from_pct")

    if used_eastmoney and used_hjj:
        source = "eastmoney/push2 + 黄金价格网 jin.js fallback (SGE)"
    elif used_hjj:
        source = "黄金价格网 jin.js fallback (SGE)"
    else:
        source = "eastmoney/push2 ulist.np (SGE)"

    result: Dict[str, Any] = {
        "success": len(items) > 0,
        "source": source,
        "source_priority": ["eastmoney/push2", "黄金价格网 jin.js SGE fallback"],
        "timestamp": datetime.now(BEIJING_TZ).isoformat(),
        "items": items,
        "data": data,
        "total_products": len(items),
    }
    if failed:
        result["failed_products"] = failed

    _SGE_CACHE[cache_key] = (now, result)
    return result


__all__ = [
    "fetch_realtime_sge",
    "PRODUCT_MAP",
    "DEFAULT_PRODUCT_KEYS",
    "ULIST_URL",
]
