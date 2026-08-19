#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上海黄金交易所（SGE）现货合约实时报价 —— 东方财富 push2。

填补 Tushare `sge_daily` 只能拿收盘日线、上金所现货无盘中实时接口的缺口。
区别于 `realtime_precious_metals.py`（黄金价格网，只有 T+D / 伦敦金等）。

策略：
- 默认走批量端点 `ulist.np/get`（单次拿多个合约的 current+open+pct），
  字段简（f2/f3/f17），但请求少，稳定性高。
- 通过 `aspd_em_client.em_get()` 走统一节流 + session 复用 + 防封 IP。

字段（×100 整数还原元/克）：
  f2 现价 / f17 开盘 / f3 涨跌幅
"""

from __future__ import annotations

import time as _time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from clients.aspd_em_client import em_get, EmHttpError

BEIJING_TZ = timezone(timedelta(hours=8))

ULIST_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
SINGLE_URL = "https://push2.eastmoney.com/api/qt/stock/get"
UT_TOKEN = "fa5fd1943c7b386f172d6893dbfba10b"

# 批量端点的字段集（SGE 现货 ulist.np 只有 f2/f3/f17 有意义）
ULIST_FIELDS = "f2,f3,f12,f14,f17"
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

# 进程级 TTL 缓存（1.5s）—— 防止前端 1Hz 轮询打爆东财
_SGE_CACHE: Dict[str, tuple] = {}
_SGE_CACHE_TTL = 1.5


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


def _fetch_batch(secids: List[str], retries: int = 6) -> Optional[List[Dict[str, Any]]]:
    """通过 ulist.np 批量拉取。push2 nginx LB 经常返回 502，靠 retries 兜底。"""
    import logging
    log = logging.getLogger(__name__)
    secid_str = ",".join(secids)
    last_status: Optional[int] = None
    for attempt in range(retries):
        try:
            resp = em_get(
                ULIST_URL,
                params={"secids": secid_str, "fields": ULIST_FIELDS, "ut": UT_TOKEN},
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


def _parse_ulist_item(
    raw: Dict[str, Any],
    meta: Dict[str, str],
    ts_code: str,
) -> Optional[Dict[str, Any]]:
    """从 ulist 单行解析出结构化字段（数据较少：现价 / 开盘 / 涨跌幅）。"""
    current = _scale_price(raw.get("f2"))
    if current is None:
        return None
    open_p = _scale_price(raw.get("f17"))
    pct = _scale_pct(raw.get("f3"))

    change = None
    if open_p is not None:
        change = round(current - open_p, 4)

    now = datetime.now(BEIJING_TZ)
    return {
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
        "last_close": None,
        "change": change,
        "change_percent": pct,
        "amplitude": None,
        "update_time": now.strftime("%H:%M:%S"),
        "date": now.strftime("%Y-%m-%d"),
        "_data_level": "ulist",
    }


def fetch_realtime_sge(
    product_keys: Optional[List[str]] = None,
    timeout: float = 6.0,  # noqa: ARG001 — 透传保留，em_get 自管 timeout
) -> Dict[str, Any]:
    """拉取 SGE 现货合约的实时报价（批量端点）。

    :param product_keys: 要返回的合约 ts_code list；为空用 DEFAULT_PRODUCT_KEYS。
    :param timeout: 兼容旧签名，实际 HTTP timeout 走 aspd_em_client 配置。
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
    diff = _fetch_batch(secids)

    items: List[Dict[str, Any]] = []
    data: Dict[str, Dict[str, Any]] = {}
    failed: List[str] = []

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

    result: Dict[str, Any] = {
        "success": len(items) > 0,
        "source": "eastmoney/push2 ulist.np (SGE)",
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
