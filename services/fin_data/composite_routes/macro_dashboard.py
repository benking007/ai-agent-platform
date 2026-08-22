"""/api/v1/composite/macro-* — 宏观分析看板阶段 1。

读库优先；库空则实时拉 FRED/汇聚中国宏观并落库；实时失败空+note。
模块级缓存：成功 30min / 失败 5min。口径：美国季调 / 中国未季调。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter

from core.macro_store import (
    ensure_cn_if_empty,
    ensure_us_if_empty,
    latest_map,
    pack_indicator,
    read_series,
)

log = logging.getLogger("fin-data.macro-dashboard")

router = APIRouter()

TTL_OK = 30 * 60
TTL_FAIL = 5 * 60
NOTE_US = "美国季调"
NOTE_CN = "中国未季调"

_cache: dict[str, dict[str, Any]] = {}

GROWTH_SPECS = [
    ("cn_macro_monthly", "gdp_yoy", "中国GDP同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "iavg_yoy", "中国工业增加值同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "retail_yoy", "中国社零同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "fai_yoy", "中国固投累计同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "pmi", "中国官方制造业PMI", "cn", NOTE_CN),
    ("us_macro_monthly", "gdp_qoq_ann", "美国GDP环比折年率", "us", NOTE_US),
    ("us_macro_monthly", "gdp_yoy", "美国GDP同比", "us", NOTE_US),
    ("us_macro_monthly", "retail_sales_mom", "美国零售销售环比", "us", NOTE_US),
    ("us_macro_monthly", "industrial_prod_yoy", "美国工业产出同比", "us", NOTE_US),
    ("us_macro_monthly", "ism_mfg", "美国ISM制造业PMI", "us", NOTE_US),
    ("us_macro_monthly", "umich_sentiment", "密歇根消费者信心", "us", NOTE_US),
]

INFLATION_SPECS = [
    ("cn_macro_monthly", "cpi_yoy", "中国CPI同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "ppi_yoy", "中国PPI同比", "cn", NOTE_CN),
    ("us_macro_monthly", "cpi_yoy", "美国CPI同比", "us", NOTE_US),
    ("us_macro_monthly", "core_cpi_yoy", "美国核心CPI同比", "us", NOTE_US),
    ("us_macro_monthly", "pce_yoy", "美国PCE同比", "us", NOTE_US),
    ("us_macro_monthly", "core_pce_yoy", "美国核心PCE同比", "us", NOTE_US),
    ("us_macro_monthly", "ppi_yoy", "美国PPI同比", "us", NOTE_US),
]

EMPLOYMENT_SPECS = [
    ("us_macro_monthly", "nfp", "美国非农就业变动", "us", NOTE_US),
    ("us_macro_monthly", "unemp_rate", "美国失业率", "us", NOTE_US),
    ("us_macro_monthly", "labor_force_part", "美国劳动参与率", "us", NOTE_US),
    ("us_macro_monthly", "avg_hourly_yoy", "美国平均时薪同比", "us", NOTE_US),
]

MONEY_SPECS = [
    ("cn_macro_monthly", "m1_yoy", "中国M1同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "m2_yoy", "中国M2同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "sf_yoy", "中国社融存量同比", "cn", NOTE_CN),
    ("us_macro_monthly", "ffr_target", "联邦基金利率", "us", NOTE_US),
    ("us_macro_monthly", "fed_balance_sheet", "美联储资产负债表", "us", NOTE_US),
    ("us_macro_monthly", "t10y2y", "美债10Y-2Y利差", "us", NOTE_US),
]

OVERVIEW_CARDS = [
    ("growth", "增长", [
        ("cn", "gdp_yoy", "GDP同比"),
        ("cn", "iavg_yoy", "工业增加值同比"),
        ("us", "gdp_qoq_ann", "GDP环比折年"),
        ("us", "gdp_yoy", "GDP同比"),
    ]),
    ("inflation", "通胀", [
        ("cn", "cpi_yoy", "CPI同比"),
        ("cn", "ppi_yoy", "PPI同比"),
        ("us", "cpi_yoy", "CPI同比"),
        ("us", "core_pce_yoy", "核心PCE同比"),
    ]),
    ("employment", "就业", [
        ("us", "nfp", "非农变动"),
        ("us", "unemp_rate", "失业率"),
    ]),
    ("money", "货币", [
        ("cn", "m2_yoy", "M2同比"),
        ("cn", "sf_yoy", "社融同比"),
        ("us", "fed_balance_sheet", "美联储表"),
    ]),
    ("rate", "利率", [
        ("us", "ffr_target", "联邦基金利率"),
        ("us", "t10y2y", "10Y-2Y"),
    ]),
]


def _cache_get(key: str) -> Any | None:
    ent = _cache.get(key)
    if not ent:
        return None
    if time.time() - float(ent["ts"]) > float(ent["ttl"]):
        return None
    return ent.get("data")


def _cache_put(key: str, data: Any, ttl: float) -> None:
    _cache[key] = {"ts": time.time(), "ttl": ttl, "data": data}


def _with_cached_flag(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    out["_cached"] = True
    return out


async def _cached_endpoint(key: str, builder) -> dict[str, Any]:
    hit = _cache_get(key)
    if isinstance(hit, dict):
        return _with_cached_flag(hit)
    try:
        data = await builder()
        if not isinstance(data, dict):
            raise RuntimeError("empty builder result")
        ok = data.get("success", True) is not False
        _cache_put(key, data, TTL_OK if ok else TTL_FAIL)
        return data
    except Exception as exc:  # noqa: BLE001
        log.exception("macro endpoint fail key=%s", key)
        fail = {
            "success": False,
            "error": str(exc)[:300],
            "items": [],
            "cards": {},
            "tags": [],
            "summary": "",
            "note": "聚合失败，未伪造数据",
        }
        _cache_put(key, fail, TTL_FAIL)
        return fail


def _latest_val(mmap: dict[str, dict[str, Any]], key: str) -> float | None:
    item = mmap.get(key) or {}
    return item.get("value")


def _yoy_change(table: str, indicator: str) -> float | None:
    pts = read_series(table, indicator)
    lag = 4 if indicator.startswith("gdp") else 12
    if len(pts) <= lag:
        return None
    a = pts[-1].get("value")
    b = pts[-(lag + 1)].get("value")
    if a is None or b is None:
        return None
    return float(a) - float(b)


def _arrow(cur: float | None, prev: float | None) -> str:
    if cur is None or prev is None:
        return "→"
    if cur > prev:
        return "↑"
    if cur < prev:
        return "↓"
    return "→"


def _card_item(country: str, indicator: str, label: str, mmap: dict[str, dict[str, Any]], table: str) -> dict[str, Any]:
    row = mmap.get(indicator) or {}
    pts = read_series(table, indicator)
    prev = pts[-2] if len(pts) >= 2 else None
    cur = row.get("value")
    prev_v = (prev or {}).get("value")
    note = ""
    if row.get("date"):
        note = f"库，{row.get('date')}"
    else:
        note = "库空"
    season = NOTE_CN if country == "cn" else NOTE_US
    note = f"{note}；{season}"
    return {
        "country": country,
        "indicator": indicator,
        "label": label,
        "value": cur,
        "prev": prev_v,
        "arrow": _arrow(cur, prev_v),
        "date": row.get("date"),
        "unit": row.get("unit") or "",
        "note": note,
    }


def _build_tags(cn: dict[str, dict[str, Any]], us: dict[str, dict[str, Any]]) -> list[str]:
    tags: list[str] = []
    cn_ppi = _latest_val(cn, "ppi_yoy")
    cn_cpi = _latest_val(cn, "cpi_yoy")
    us_unemp_chg = _yoy_change("us_macro_monthly", "unemp_rate")
    us_t10y2y = _latest_val(us, "t10y2y")
    us_core_pce = _latest_val(us, "core_pce_yoy")
    us_ffr = _latest_val(us, "ffr_target")
    cn_m1 = _latest_val(cn, "m1_yoy")
    if cn_ppi is not None and cn_ppi < 0:
        tags.append("通缩压力")
    if cn_cpi is not None and cn_cpi < 1:
        tags.append("内需不足")
    if us_unemp_chg is not None and us_unemp_chg > 0:
        tags.append("就业降温")
    if us_t10y2y is not None and us_t10y2y < 0:
        tags.append("曲线倒挂")
    if us_core_pce is not None and us_core_pce > 2.5:
        tags.append("美国通胀韧性")
    if us_ffr is not None and us_ffr >= 4.0:
        tags.append("利率高位")
    if cn_m1 is not None and cn_m1 < 0:
        tags.append("资金活化不足")
    return tags


def _build_summary(
    cn: dict[str, dict[str, Any]],
    us: dict[str, dict[str, Any]],
    tags: list[str],
) -> str:
    bits: list[str] = []
    cn_gdp = _latest_val(cn, "gdp_yoy")
    cn_cpi = _latest_val(cn, "cpi_yoy")
    cn_ppi = _latest_val(cn, "ppi_yoy")
    cn_m2 = _latest_val(cn, "m2_yoy")
    us_gdp = _latest_val(us, "gdp_qoq_ann")
    us_cpi = _latest_val(us, "cpi_yoy")
    us_unemp = _latest_val(us, "unemp_rate")
    us_ffr = _latest_val(us, "ffr_target")
    if cn_gdp is not None:
        bits.append(f"中国GDP同比{cn_gdp:.1f}%")
    if cn_cpi is not None and cn_ppi is not None:
        bits.append(f"CPI/PPI同比{cn_cpi:.1f}%/{cn_ppi:.1f}%")
    elif cn_cpi is not None:
        bits.append(f"CPI同比{cn_cpi:.1f}%")
    if cn_m2 is not None:
        bits.append(f"M2同比{cn_m2:.1f}%")
    if us_gdp is not None:
        bits.append(f"美国GDP环比折年{us_gdp:.1f}%")
    if us_cpi is not None:
        bits.append(f"CPI同比{us_cpi:.1f}%")
    if us_unemp is not None:
        bits.append(f"失业率{us_unemp:.1f}%")
    if us_ffr is not None:
        bits.append(f"联邦基金利率{us_ffr:.2f}%")
    head = "；".join(bits) if bits else "中美核心宏观数据暂缺"
    tag_txt = "当前标签：" + "、".join(tags) if tags else "未触发问题标签"
    text = (
        f"{head}。口径：中国未季调、美国季调。{tag_txt}。"
        "数据来自官方序列落库，修订覆盖初值；仅供研究参考，不构成投资建议。"
    )
    if len(text) < 100:
        text += "增长看GDP与工业/零售，通胀看CPI与核心PCE，就业看非农与失业率，货币看社融/M2与美联储资产负债表。"
    if len(text) > 200:
        text = text[:200]
    return text


def _ensure_db() -> list[str]:
    notes: list[str] = []
    notes.extend(ensure_us_if_empty())
    notes.extend(ensure_cn_if_empty())
    return notes


async def _build_overview() -> dict[str, Any]:
    extra = _ensure_db()
    cn = latest_map("cn_macro_monthly")
    us = latest_map("us_macro_monthly")
    cards: dict[str, list[dict[str, Any]]] = {}
    for key, _label, specs in OVERVIEW_CARDS:
        items: list[dict[str, Any]] = []
        for country, indicator, lab in specs:
            table = "cn_macro_monthly" if country == "cn" else "us_macro_monthly"
            mmap = cn if country == "cn" else us
            items.append(_card_item(country, indicator, lab, mmap, table))
        cards[key] = items
    tags = _build_tags(cn, us)
    summary = _build_summary(cn, us, tags)
    any_ok = any(
        it.get("value") is not None
        for group in cards.values()
        for it in group
    )
    notes = ["读库优先", f"{NOTE_CN} / {NOTE_US}"]
    notes.extend(extra)
    return {
        "success": any_ok,
        "cards": cards,
        "tags": tags,
        "summary": summary,
        "notes": notes,
        "note": "；".join(notes),
    }


def _build_module(specs: list[tuple[str, str, str, str, str]]) -> dict[str, Any]:
    extra = _ensure_db()
    items = [
        pack_indicator(table, indicator, label, country, season)
        for table, indicator, label, country, season in specs
    ]
    any_ok = any(it.get("latest") for it in items)
    notes = [f"{NOTE_CN} / {NOTE_US}"]
    notes.extend(extra)
    for it in items:
        if it.get("latest") is None:
            notes.append(f"{it.get('label') or it.get('indicator')}：库空")
    uniq: list[str] = []
    for n in notes:
        if n not in uniq:
            uniq.append(n)
    return {
        "success": any_ok,
        "items": items,
        "notes": uniq,
        "note": "；".join(uniq),
    }


@router.get("/macro-overview")
async def macro_overview():
    """中美双列核心指标卡 + 问题标签 + 规则摘要。"""
    return await _cached_endpoint("overview", _build_overview)


@router.get("/macro-growth")
async def macro_growth():
    return await _cached_endpoint("growth", lambda: _async_module(GROWTH_SPECS))


@router.get("/macro-inflation")
async def macro_inflation():
    return await _cached_endpoint("inflation", lambda: _async_module(INFLATION_SPECS))


@router.get("/macro-employment")
async def macro_employment():
    return await _cached_endpoint("employment", lambda: _async_module(EMPLOYMENT_SPECS))


@router.get("/macro-money")
async def macro_money():
    return await _cached_endpoint("money", lambda: _async_module(MONEY_SPECS))


async def _async_module(specs: list[tuple[str, str, str, str, str]]) -> dict[str, Any]:
    return _build_module(specs)
