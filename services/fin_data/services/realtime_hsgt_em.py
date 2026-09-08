#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""沪深港通（北向 + 南向）净买额数据 —— 多源 fallback。

填补 Tushare `moneyflow_hsgt` 4+ 天空数据的缺口。

数据源（按优先级）：
1. 东财 datacenter `RPT_MUTUAL_DEAL_HISTORY` —— 历史回溯 + 盘后定型，主源
2. 东财 push2 `kamt/get`                     —— 盘中实时（盘后 status=3 归零）

MUTUAL_TYPE 编码（实测确认）：
- 001 = 北向沪股通    002 = 南向港股通沪
- 003 = 南向港股通深  004 = 北向深股通
- 006 = 不明合计

EM 的 hsgt 字段单位是 **万元**。本模块对外统一转成 **亿元**。
"""

from __future__ import annotations

import time as _time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from clients.aspd_em_client import em_get, EmHttpError
from core.eastmoney_config import eastmoney_ut_token

BEIJING_TZ = timezone(timedelta(hours=8))

DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
PUSH2_KAMT_URL = "https://push2.eastmoney.com/api/qt/kamt/get"
UT_TOKEN = eastmoney_ut_token()

# 进程级缓存（5s TTL — datacenter 数据日级，缓存可拉长）
_HSGT_CACHE: Dict[str, tuple] = {}
_HSGT_CACHE_TTL = 5.0


def _datacenter_to_yi(v) -> Optional[float]:
    """EM datacenter RPT_MUTUAL_DEAL_HISTORY 字段实测单位是**百万元**，÷100 转亿。

    对照验证：6/10 NET_DEAL_AMT=9019.19 ↔ ggt_daily net=90.19亿，比值=100。
    """
    if v is None:
        return None
    try:
        return round(float(v) / 100.0, 4)
    except (TypeError, ValueError):
        return None


def _kamt_to_yi(v) -> Optional[float]:
    """EM push2 kamt/get 的 dayNetAmtIn / dayAmtThreshold 单位是**万元**，÷10000 转亿。

    对照验证：dayAmtThreshold=5,200,000 ↔ 港股通日额度 520 亿，比值=10000。
    """
    if v is None:
        return None
    try:
        return round(float(v) / 10000.0, 4)
    except (TypeError, ValueError):
        return None


# 兼容旧名，保留指向 datacenter（聚合默认源）
_wan_to_yi = _datacenter_to_yi


def _fetch_from_datacenter(start_date: str, end_date: str, retries: int = 4) -> Optional[List[Dict[str, Any]]]:
    """拉 RPT_MUTUAL_DEAL_HISTORY [start_date, end_date]，YYYY-MM-DD 格式。"""
    filter_str = f"(TRADE_DATE>='{start_date}')(TRADE_DATE<='{end_date}')"
    for attempt in range(retries):
        try:
            resp = em_get(
                DATACENTER_URL,
                params={
                    "reportName": "RPT_MUTUAL_DEAL_HISTORY",
                    "columns": "TRADE_DATE,MUTUAL_TYPE,NET_DEAL_AMT,BUY_AMT,SELL_AMT,HOLD_MARKET_CAP",
                    "filter": filter_str,
                    "pageSize": "200",
                    "sortColumns": "TRADE_DATE",
                    "sortTypes": "-1",
                },
            )
        except EmHttpError:
            continue
        if resp.status_code >= 500:
            _time.sleep(0.1 * (attempt + 1))
            continue
        if resp.status_code != 200:
            return None
        try:
            body = resp.json()
        except ValueError:
            continue
        data = (body.get("result") or {}).get("data")
        if data:
            return data
    return None


def _aggregate_by_date(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """按 trade_date 聚合 north/south 净买（亿元）。

    映射规则：
        北向合计 = MUTUAL_TYPE 001 + 004 的 NET_DEAL_AMT（北向沪股通 + 深股通）
        南向合计 = MUTUAL_TYPE 002 + 003 的 NET_DEAL_AMT（南向沪市 + 深市）

    EM datacenter 当前实测 001/003 经常为 None，按"有数据则累加，全 None 则保留 None"处理。
    """
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        td_raw = r.get("TRADE_DATE")
        if not td_raw:
            continue
        td = td_raw[:10].replace("-", "")  # YYYYMMDD
        mt = r.get("MUTUAL_TYPE")
        net_wan = r.get("NET_DEAL_AMT")
        buy_wan = r.get("BUY_AMT")
        sell_wan = r.get("SELL_AMT")
        hold_wan = r.get("HOLD_MARKET_CAP")

        slot = out.setdefault(td, {
            "trade_date": td,
            "north_money_yi": None,    # 001 + 004
            "south_money_yi": None,    # 002 + 003
            "north_buy_yi": None,
            "south_buy_yi": None,
            "hgt_yi": None,            # 001 沪股通
            "sgt_yi": None,            # 004 深股通
            "ggt_sh_yi": None,         # 002 港股通沪
            "ggt_sz_yi": None,         # 003 港股通深
        })

        net_yi = _wan_to_yi(net_wan)
        buy_yi = _wan_to_yi(buy_wan)

        if mt == "001":
            slot["hgt_yi"] = net_yi
        elif mt == "002":
            slot["ggt_sh_yi"] = net_yi
        elif mt == "003":
            slot["ggt_sz_yi"] = net_yi
        elif mt == "004":
            slot["sgt_yi"] = net_yi

        # 累加：只有数值才加，None 跳过
        if mt in ("001", "004") and net_yi is not None:
            cur = slot["north_money_yi"] or 0.0
            slot["north_money_yi"] = round(cur + net_yi, 4)
        if mt in ("002", "003") and net_yi is not None:
            cur = slot["south_money_yi"] or 0.0
            slot["south_money_yi"] = round(cur + net_yi, 4)
        if mt in ("001", "004") and buy_yi is not None:
            cur = slot["north_buy_yi"] or 0.0
            slot["north_buy_yi"] = round(cur + buy_yi, 4)
        if mt in ("002", "003") and buy_yi is not None:
            cur = slot["south_buy_yi"] or 0.0
            slot["south_buy_yi"] = round(cur + buy_yi, 4)
    return out


def _yyyymmdd_to_dashed(yyyymmdd: str) -> str:
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}"


def fetch_hsgt_history(start_yyyymmdd: str, end_yyyymmdd: str) -> Dict[str, Any]:
    """拉 [start, end] 区间的 hsgt 日数据，按 trade_date desc 排序。

    Returns:
        {
          "success": bool,
          "source": "eastmoney/datacenter RPT_MUTUAL_DEAL_HISTORY",
          "timestamp": "...",
          "items": [
            {"trade_date":"20260610","north_money_yi": -7.76, "south_money_yi": 90.19, ...},
            ...
          ],
          "by_date": {"20260610": {...}}
        }
    """
    cache_key = f"hist_{start_yyyymmdd}_{end_yyyymmdd}"
    now = _time.time()
    cached = _HSGT_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _HSGT_CACHE_TTL:
        return cached[1]

    rows = _fetch_from_datacenter(
        _yyyymmdd_to_dashed(start_yyyymmdd),
        _yyyymmdd_to_dashed(end_yyyymmdd),
    )
    if rows is None:
        result = {
            "success": False,
            "source": "eastmoney/datacenter RPT_MUTUAL_DEAL_HISTORY",
            "error": "upstream_unavailable",
            "items": [],
            "by_date": {},
        }
    else:
        by_date = _aggregate_by_date(rows)
        items = sorted(by_date.values(), key=lambda x: x["trade_date"], reverse=True)
        result = {
            "success": True,
            "source": "eastmoney/datacenter RPT_MUTUAL_DEAL_HISTORY",
            "timestamp": datetime.now(BEIJING_TZ).isoformat(),
            "count": len(items),
            "items": items,
            "by_date": by_date,
            "_field_unit": "亿元（CNY）",
            "_schema_note": "north_money_yi=北向合计（沪+深股通）; south_money_yi=南向合计（港股通沪+深）; 子项 hgt/sgt/ggt_sh/ggt_sz 单独提供",
        }

    _HSGT_CACHE[cache_key] = (now, result)
    return result


def fetch_hsgt_today(trade_date_yyyymmdd: Optional[str] = None) -> Dict[str, Any]:
    """拿单日 hsgt 数据（默认 today）。

    主源 datacenter。datacenter 失败时无 fallback（push2 kamt 盘后会归零，无法替代）。
    """
    if trade_date_yyyymmdd is None:
        trade_date_yyyymmdd = datetime.now(BEIJING_TZ).strftime("%Y%m%d")

    hist = fetch_hsgt_history(trade_date_yyyymmdd, trade_date_yyyymmdd)
    if not hist.get("success"):
        return {
            "success": False,
            "trade_date": trade_date_yyyymmdd,
            "error": hist.get("error", "upstream_unavailable"),
            "source": hist.get("source"),
        }

    by_date = hist.get("by_date") or {}
    today_row = by_date.get(trade_date_yyyymmdd)
    if not today_row:
        return {
            "success": False,
            "trade_date": trade_date_yyyymmdd,
            "error": "no_data_for_date",
            "source": hist.get("source"),
            "_note": "数据可能尚未发布（A 股 17:00 后才有定型）",
        }

    out = dict(today_row)
    out["success"] = True
    out["source"] = hist.get("source")
    out["timestamp"] = datetime.now(BEIJING_TZ).isoformat()
    return out


# ---- push2 kamt 盘中实时（备用接口）----
def fetch_hsgt_realtime_kamt() -> Dict[str, Any]:
    """从 push2 kamt 拉盘中实时（4 方向：hk2sh/sh2hk/hk2sz/sz2hk）。

    盘后 status=3 时 dayNetAmtIn 归零，需配合 fetch_hsgt_today 使用。
    """
    try:
        resp = em_get(
            PUSH2_KAMT_URL,
            params={
                "fields1": "f1,f2,f3,f4,f5,f6,f7,f8",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60",
                "ut": UT_TOKEN,
            },
        )
    except EmHttpError as e:
        return {"success": False, "error": f"upstream_exception: {e}"}

    if resp.status_code != 200:
        return {"success": False, "error": f"http_{resp.status_code}"}
    try:
        body = resp.json()
    except ValueError:
        return {"success": False, "error": "bad_json"}
    if body.get("rc") != 0:
        return {"success": False, "error": f"bad_rc={body.get('rc')}"}

    d = body.get("data") or {}
    hk2sh = d.get("hk2sh") or {}
    sh2hk = d.get("sh2hk") or {}
    hk2sz = d.get("hk2sz") or {}
    sz2hk = d.get("sz2hk") or {}

    def _yi(v):  # kamt 单位是万元
        return _kamt_to_yi(v)

    north_yi = round((_yi(hk2sh.get("dayNetAmtIn")) or 0) + (_yi(hk2sz.get("dayNetAmtIn")) or 0), 4)
    south_yi = round((_yi(sh2hk.get("dayNetAmtIn")) or 0) + (_yi(sz2hk.get("dayNetAmtIn")) or 0), 4)

    return {
        "success": True,
        "source": "eastmoney/push2 kamt (intraday)",
        "trade_date": (hk2sh.get("date2") or sh2hk.get("date2") or "").replace("-", "")[:8],
        "timestamp": datetime.now(BEIJING_TZ).isoformat(),
        "north_money_yi": north_yi,
        "south_money_yi": south_yi,
        "hgt_yi": _yi(hk2sh.get("dayNetAmtIn")),     # 北向沪股通
        "sgt_yi": _yi(hk2sz.get("dayNetAmtIn")),     # 北向深股通
        "ggt_sh_yi": _yi(sh2hk.get("dayNetAmtIn")),  # 南向港股通沪
        "ggt_sz_yi": _yi(sz2hk.get("dayNetAmtIn")),  # 南向港股通深
        "_status": {
            "hk2sh_status": hk2sh.get("status"),
            "sh2hk_status": sh2hk.get("status"),
            "_note": "status=3 通常意味盘后归零状态，dayNetAmtIn 不可信，请用 fetch_hsgt_today 走 datacenter 历史接口",
        },
    }


__all__ = [
    "fetch_hsgt_today",
    "fetch_hsgt_history",
    "fetch_hsgt_realtime_kamt",
]
