"""/api/v1/composite/commodity-dossier — 贵金属综述。

支持品种（?type=...）：
  gold       (默认)  - 伦敦金 (hf_XAU) + 上海金 Au99.99 + 518880 ETF
  silver               伦敦银 (hf_XAG) + 上海银 Ag(T+D) + 161226 ETF
  platinum             铂金   (hf_XPT) + 上海铂 Pt99.95
  palladium            钯金   (hf_XPD)（仅国际盘）

字段：
  realtime_intl   国际现货实时报价（黄金价格网）
  sh_spot_5d      上金所对应合约近 5 个交易日 K 线
  peers           其它贵金属现价对照
  etf             相关境内 ETF 当前快照（gold/silver only）

basic preset 默认包含全部 4 字段。
"""

from __future__ import annotations

import functools
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.error_contract import value_error_response

from ._fetchers import fetch_json, gather_fields

router = APIRouter()

VALID_FIELDS = {"realtime_intl", "sh_spot_5d", "peers", "etf"}
PRESETS = {
    "basic": sorted(VALID_FIELDS),
    "minimal": ["realtime_intl", "peers"],
}

# 品种映射：intl_key=黄金价格网 product_key, sh_code=上金所合约, etf=对应境内 ETF
TYPE_MAP = {
    "gold":      {"intl_key": "hf_XAU", "intl_name": "伦敦金",   "sh_code": "Au99.99", "etf": "518880", "etf_name": "黄金ETF"},
    "silver":    {"intl_key": "hf_XAG", "intl_name": "伦敦银",   "sh_code": "Ag(T+D)", "etf": "161226", "etf_name": "白银LOF"},
    "platinum":  {"intl_key": "hf_XPT", "intl_name": "铂金",     "sh_code": "Pt99.95", "etf": None,     "etf_name": None},
    "palladium": {"intl_key": "hf_XPD", "intl_name": "钯金",     "sh_code": None,      "etf": None,     "etf_name": None},
}


async def _fetch_realtime_intl(ctype: str) -> dict[str, Any]:
    """国际现货报价 — 从黄金价格网拉全部金属后按 type 过滤。"""
    cfg = TYPE_MAP[ctype]
    data = await fetch_json("/api/v1/realtime/precious-metals", {})
    items = (data or {}).get("items") or []
    hit = next((it for it in items if it.get("product_key") == cfg["intl_key"]), None)
    if not hit:
        return {"error": "intl_quote_not_found", "type": ctype, "intl_key": cfg["intl_key"],
                "_source": "realtime/precious-metals"}
    return {
        "name": hit.get("name"),
        "current_price": hit.get("current_price"),
        "change": hit.get("change"),
        "change_percent": hit.get("change_percent"),
        "high": hit.get("high_price"),
        "low": hit.get("low_price"),
        "open": hit.get("open_price"),
        "last_close": hit.get("last_close"),
        "unit": hit.get("unit"),
        "update_time": hit.get("update_time"),
        "date": hit.get("date"),
        "_source": "realtime/precious-metals (黄金价格网)",
    }


async def _fetch_sh_spot_5d(ctype: str) -> dict[str, Any]:
    """上金所对应合约近 5 个交易日。"""
    cfg = TYPE_MAP[ctype]
    if not cfg["sh_code"]:
        return {"error": "no_sh_contract", "type": ctype, "_note": "该品种无对应上金所合约"}
    end = datetime.now()
    start = end - timedelta(days=14)  # 多拉两周保证有 5 个交易日
    data = await fetch_json("/api/v1/tushare/spot/gold/daily",
                            {"ts_code": cfg["sh_code"],
                             "start_date": start.strftime("%Y%m%d"),
                             "end_date": end.strftime("%Y%m%d")})
    items = (data or {}).get("items") or []
    items = items[:5]  # 已倒序，取最近 5 条
    if not items:
        return {"error": "no_sh_data", "ts_code": cfg["sh_code"],
                "_source": "tushare/spot/gold/daily"}
    return {
        "ts_code": cfg["sh_code"],
        "count": len(items),
        "items": [
            {
                "trade_date": it.get("trade_date"),
                "close": it.get("close"),
                "open": it.get("open"),
                "high": it.get("high"),
                "low": it.get("low"),
                "pct_change": it.get("pct_change"),
                "vol": it.get("vol"),
                "amount": it.get("amount"),
            }
            for it in items
        ],
        "_source": "tushare/spot/gold/daily (上金所)",
        "_unit": "元/克",
    }


async def _fetch_peers(ctype: str) -> dict[str, Any]:
    """同步展示其它金属对照，按需对比走势。"""
    data = await fetch_json("/api/v1/realtime/precious-metals", {})
    items = (data or {}).get("items") or []
    cfg = TYPE_MAP[ctype]
    self_key = cfg["intl_key"]
    peers = [it for it in items if it.get("product_key") != self_key
             and it.get("product_key", "").startswith("hf_X")]
    return {
        "count": len(peers),
        "items": [
            {
                "name": it.get("name"),
                "type": it.get("type"),
                "current_price": it.get("current_price"),
                "change_percent": it.get("change_percent"),
                "unit": it.get("unit"),
            }
            for it in peers[:6]
        ],
        "_source": "realtime/precious-metals (对照)",
    }


async def _fetch_etf(ctype: str) -> dict[str, Any]:
    """境内 ETF 快照（仅 gold/silver 有）。"""
    cfg = TYPE_MAP[ctype]
    if not cfg["etf"]:
        return {"error": "no_etf_for_type", "type": ctype,
                "_note": "该品种无主流境内 ETF"}
    symbol = ("sh" if cfg["etf"].startswith("5") else "sz") + cfg["etf"]
    data = await fetch_json("/api/v1/realtime/quotes", {"symbols": symbol})
    items = (data or {}).get("items") or data or []
    if not items:
        return {"error": "etf_quote_unavailable", "symbol": symbol,
                "_source": "realtime/quotes"}
    it = items[0] if isinstance(items, list) else items
    return {
        "code": cfg["etf"],
        "name": it.get("name") or cfg["etf_name"],
        "price": it.get("last") or it.get("price"),
        "change_percent": it.get("change_percent") or it.get("changePercent"),
        "volume": it.get("volume"),
        "_source": "realtime/quotes (腾讯)",
    }


_FETCHER_MAP: dict[str, tuple[Any, str]] = {
    "realtime_intl": (_fetch_realtime_intl, "realtime/precious-metals"),
    "sh_spot_5d":    (_fetch_sh_spot_5d,    "tushare/spot/gold/daily"),
    "peers":         (_fetch_peers,         "realtime/precious-metals"),
    "etf":           (_fetch_etf,           "realtime/quotes"),
}


def _resolve_includes(preset: str, include: str) -> tuple[list[str], JSONResponse | None]:
    if include:
        fields = [f.strip() for f in include.split(",") if f.strip()]
        bad = [f for f in fields if f not in VALID_FIELDS]
        if bad:
            return [], JSONResponse(
                status_code=400,
                content={"error": "bad_include", "detail": f"未知字段: {bad}",
                         "valid": sorted(VALID_FIELDS)},
            )
        return fields, None
    if preset not in PRESETS:
        valid = sorted(PRESETS.keys())
        detail = f"未知 preset: {preset!r}"
        return [], value_error_response(
            "bad_preset",
            detail,
            supported=valid,
            got=preset,
            hint="合法 preset 仅 basic / minimal；省略 preset 时默认 basic",
            extra={"detail": detail, "valid": valid},
        )
    return list(PRESETS[preset]), None


@router.get("/commodity-dossier")
async def commodity_dossier(
    type: str = Query("gold", description=f"贵金属品种：{'/'.join(TYPE_MAP.keys())}"),
    preset: str = Query("basic", description=f"预设组合：{'/'.join(PRESETS.keys())}"),
    include: str = Query("", description="逗号分隔字段，覆盖 preset；合法值：" + "/".join(sorted(VALID_FIELDS))),
):
    """贵金属综述 — 国际盘 + 上金所 + 对照 + 境内 ETF。

    用法：
        GET /api/v1/composite/commodity-dossier                    # gold + basic
        GET /api/v1/composite/commodity-dossier?type=silver        # 白银
        GET /api/v1/composite/commodity-dossier?type=gold&preset=minimal
    """
    if type not in TYPE_MAP:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_type", "detail": f"未知品种: {type!r}",
                     "valid": sorted(TYPE_MAP.keys())},
        )
    fields, err = _resolve_includes(preset, include)
    if err:
        return err

    plan = {
        f: (functools.partial(_FETCHER_MAP[f][0], type), _FETCHER_MAP[f][1])
        for f in fields
    }
    results, meta = await gather_fields(plan)

    return {
        "type": type,
        "name_cn": TYPE_MAP[type]["intl_name"],
        "preset": preset if not include else "(include-override)",
        **results,
        "_meta": meta,
    }
