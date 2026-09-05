"""/api/v1/composite/macro-* — 宏观分析看板阶段 1+2+3。

读库优先；库空则实时拉 FRED/汇聚中国宏观并落库；实时失败空+note。
模块级缓存：成功 30min / 失败 5min。口径：美国季调 / 中国未季调。
阶段 3：评分 / 美林时钟 / 异动归因 / 简报入口（规则引擎，无 LLM）。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query

from core._timeutil import BJ_TZ
from core.gold_reference_data import DXY_SOURCE, latest_reference
from core.macro_diagnostics import (
    diagnose_all,
    interpret_policy_news,
    latest_brief,
    scan_attribution,
)
from core.macro_store import (
    count_indicators,
    ensure_cn_if_empty,
    ensure_us_if_empty,
    inversion_monitor,
    latest_map,
    pack_indicator,
    percentile_1y,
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
    ("fiscal", "财政", [
        ("us", "fiscal_deficit", "联邦赤字"),
        ("us", "gov_debt", "联邦债务"),
        ("cn", "fiscal_rev", "一般公共预算收入同比"),
        ("cn", "gov_fund_rev", "政府性基金收入同比"),
    ]),
    ("property", "房地产", [
        ("us", "housing_start", "新屋开工"),
        ("us", "mortgage_30y", "30年抵押利率"),
        ("cn", "house_sales_yoy", "商品房销售面积同比"),
        ("cn", "house_inv_yoy", "开发投资同比"),
    ]),
]

FISCAL_SPECS = [
    ("cn_macro_monthly", "fiscal_rev", "中国一般公共预算收入同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "fiscal_exp", "中国一般公共预算支出同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "gov_fund_rev", "中国政府性基金收入同比", "cn", NOTE_CN),
    ("us_macro_monthly", "fiscal_receipts", "美国联邦财政收入", "us", NOTE_US),
    ("us_macro_monthly", "fiscal_outlays", "美国联邦财政支出", "us", NOTE_US),
    ("us_macro_monthly", "fiscal_deficit", "美国联邦财政赤字", "us", NOTE_US + "；负值=赤字；FRED MTSDS133FMS"),
    ("us_macro_monthly", "gov_debt", "美国联邦政府债务", "us", NOTE_US),
]

PROPERTY_SPECS = [
    ("cn_macro_monthly", "house_sales_yoy", "中国商品房销售面积同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "house_inv_yoy", "中国房地产开发投资同比", "cn", NOTE_CN),
    ("us_macro_monthly", "housing_start", "美国新屋开工", "us", NOTE_US),
    ("us_macro_monthly", "permits", "美国营建许可", "us", NOTE_US),
    ("us_macro_monthly", "new_home_sales", "美国新屋销售", "us", NOTE_US),
    ("us_macro_monthly", "existing_home_sales", "美国成屋销售", "us", NOTE_US),
    ("us_macro_monthly", "case_shiller_20", "Case-Shiller 20城房价", "us", NOTE_US),
    ("us_macro_monthly", "mortgage_30y", "美国30年抵押利率", "us", NOTE_US + "；周频取月末"),
]

EXTERNAL_SPECS = [
    ("cn_macro_monthly", "export_yoy", "中国出口同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "import_yoy", "中国进口同比", "cn", NOTE_CN),
    ("cn_macro_monthly", "usdcny", "USDCNY", "cn", "实时/缓存，三级降级"),
    ("us_macro_monthly", "trade_balance", "美国贸易差额", "us", NOTE_US + "；负值=逆差"),
    ("us_macro_monthly", "current_account", "美国经常账户", "us", NOTE_US + "；季频；IEABC（BOPBCA 已停更）"),
    ("us_macro_monthly", "dxy", "美元指数 DXY", "us", "优先 gold-extra；FRED DTWEXBGS 备"),
    ("us_macro_monthly", "dxy_fred", "FRED 广义美元指数", "us", "DTWEXBGS"),
]

FINCOND_SPECS = [
    ("cn_macro_monthly", "hs300", "沪深300", "cn", "tushare 指数日线"),
    ("cn_macro_monthly", "cn_10y", "中国10Y国债", "cn", "中债官网到期"),
    ("cn_macro_monthly", "cn_credit_spread", "中国AAA信用利差", "cn", "中债 MTN AAA 10Y-国债10Y"),
    ("cn_macro_monthly", "usdcny", "USDCNY", "cn", "实时/缓存"),
    ("us_macro_monthly", "sp500", "标普500", "us", NOTE_US),
    ("us_macro_monthly", "nasdaq", "纳斯达克综合", "us", NOTE_US),
    ("us_macro_monthly", "ig_spread", "美国IG信用利差", "us", "ICE BofA OAS"),
    ("us_macro_monthly", "hy_spread", "美国HY信用利差", "us", "ICE BofA OAS"),
    ("us_macro_monthly", "vix", "VIX", "us", "CBOE / FRED VIXCLS"),
    ("us_macro_monthly", "nfci", "芝加哥联储NFCI", "us", "周频"),
    ("us_macro_monthly", "t10y2y", "美债10Y-2Y", "us", NOTE_US),
]

LEADING_SPECS = [
    ("cn_macro_monthly", "pmi", "中国官方制造业PMI", "cn", NOTE_CN + "；官方制造业PMI"),
    ("us_macro_monthly", "ism_mfg", "美国ISM制造业PMI", "us", NOTE_US + "；TradingEconomics manufacturing-pmi"),
    ("us_macro_monthly", "ism_nfm", "美国ISM服务业PMI", "us", NOTE_US + "；TradingEconomics services-pmi"),
    ("us_macro_monthly", "umich_sentiment", "密歇根消费者信心", "us", NOTE_US + "；UMCSENT"),
    ("us_macro_monthly", "t10y2y", "美债10Y-2Y", "us", NOTE_US),
    ("us_macro_monthly", "t10y3m", "美债10Y-3M", "us", NOTE_US),
    ("us_macro_monthly", "oecd_cli_us", "OECD美国领先指标", "us", "FRED 旧值保留；OECD SDMX 无则跳过"),
    ("cn_macro_monthly", "oecd_cli_cn", "OECD中国领先指标", "cn", "OECD SDMX；无则跳过"),
]

HEATMAP_SPECS = [
    ("cn_macro_monthly", "hs300", "沪深300", "cn", "low"),
    ("cn_macro_monthly", "cn_10y", "中国10Y", "cn", "high"),
    ("cn_macro_monthly", "cn_credit_spread", "中国信用利差", "cn", "high"),
    ("cn_macro_monthly", "usdcny", "USDCNY", "cn", "high"),
    ("us_macro_monthly", "sp500", "标普500", "us", "low"),
    ("us_macro_monthly", "nasdaq", "纳指", "us", "low"),
    ("us_macro_monthly", "ig_spread", "IG利差", "us", "high"),
    ("us_macro_monthly", "hy_spread", "HY利差", "us", "high"),
    ("us_macro_monthly", "vix", "VIX", "us", "high"),
    ("us_macro_monthly", "nfci", "NFCI", "us", "high"),
    ("us_macro_monthly", "t10y2y", "10Y-2Y", "us", "low"),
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
    from core.macro_diagnostics import build_problem_tags

    return build_problem_tags(cn, us)


def _build_summary(
    cn: dict[str, dict[str, Any]],
    us: dict[str, dict[str, Any]],
    tags: list[str],
    matrix: dict[str, Any] | None = None,
) -> str:
    from core.macro_diagnostics import build_summary

    return build_summary(cn, us, tags, matrix)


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
    try:
        diag = diagnose_all()
    except Exception as exc:  # noqa: BLE001
        log.warning("macro diagnose_all fail err=%s", exc)
        diag = {}
        extra.append(f"诊断降级：{str(exc)[:120]}")
    tags = list(diag.get("tags") or _build_tags(cn, us))
    summary = str(diag.get("summary") or _build_summary(cn, us, tags, diag.get("matrix")))
    any_ok = any(
        it.get("value") is not None
        for group in cards.values()
        for it in group
    )
    notes = ["读库优先", f"{NOTE_CN} / {NOTE_US}", "阶段3规则引擎"]
    notes.extend(extra)
    if diag.get("deficit_ratio") and diag["deficit_ratio"].get("note"):
        notes.append(str(diag["deficit_ratio"]["note"]))
    return {
        "success": any_ok,
        "as_of": datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "cards": cards,
        "tags": tags,
        "summary": summary,
        "score": diag.get("score"),
        "level": diag.get("level"),
        "dimension_scores": diag.get("dimension_scores"),
        "radar": diag.get("radar"),
        "matrix": diag.get("matrix"),
        "us": {"score": (diag.get("us") or {}).get("score"), "level": (diag.get("us") or {}).get("level"),
               "radar": (diag.get("us") or {}).get("radar"), "matrix": (diag.get("us") or {}).get("matrix")},
        "cn": {"score": (diag.get("cn") or {}).get("score"), "level": (diag.get("cn") or {}).get("level"),
               "radar": (diag.get("cn") or {}).get("radar"), "matrix": (diag.get("cn") or {}).get("matrix")},
        "brief": latest_brief(),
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
    """中美双列核心指标卡 + 问题标签 + 规则摘要 + 评分/象限。"""
    return await _cached_endpoint("overview", _build_overview)


@router.get("/macro-diagnostics")
async def macro_diagnostics():
    """5 维评分 + 美林时钟（规则引擎）。"""
    return await _cached_endpoint("diagnostics", _build_diagnostics)


@router.get("/macro-attribution")
async def macro_attribution(days: int = Query(7, ge=1, le=31)):
    """近 N 日超阈值异动 + 关联快讯。"""
    return await _cached_endpoint(f"attribution:{int(days)}", lambda: _build_attribution(days))


@router.get("/macro-brief")
async def macro_brief():
    """最新宏观简报入口（落盘 reports/macro_brief_*.md）。"""
    pack = latest_brief()
    pack["success"] = bool(pack.get("available"))
    return pack


async def _build_diagnostics() -> dict[str, Any]:
    extra = _ensure_db()
    diag = diagnose_all()
    diag["success"] = diag.get("score") is not None or bool((diag.get("matrix") or {}).get("us") or (diag.get("matrix") or {}).get("cn"))
    notes = list(diag.get("notes") or []) if isinstance(diag.get("notes"), list) else []
    notes.extend(extra)
    diag["notes"] = notes
    diag["note"] = "；".join(str(n) for n in notes if n) or "规则引擎评分"
    return diag


async def _build_attribution(days: int) -> dict[str, Any]:
    extra = _ensure_db()
    news: list[dict[str, Any]] = []
    try:
        from ._fetchers import fetch_json

        raw = await fetch_json("/api/v1/aspd/news/global", {"limit": 50, "page_size": 50})
        news = [r for r in (raw or {}).get("records") or [] if isinstance(r, dict)]
    except Exception as exc:  # noqa: BLE001
        log.warning("attribution news fail err=%s", exc)
    data = scan_attribution(days=days, news_records=news)
    policy = interpret_policy_news(news, top=5)
    data["policy"] = policy
    notes = list(data.get("notes") or [])
    notes.extend(extra)
    if not news:
        notes.append("快讯源空或拉取失败，异动未关联新闻")
    data["notes"] = notes
    data["note"] = "；".join(str(n) for n in notes if n) or data.get("note") or ""
    return data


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


@router.get("/macro-fiscal")
async def macro_fiscal():
    return await _cached_endpoint("fiscal", lambda: _async_module(FISCAL_SPECS))


@router.get("/macro-property")
async def macro_property():
    return await _cached_endpoint("property", lambda: _async_module(PROPERTY_SPECS))


@router.get("/macro-external")
async def macro_external():
    return await _cached_endpoint("external", _build_external)


@router.get("/macro-fincond")
async def macro_fincond():
    return await _cached_endpoint("fincond", _build_fincond)


@router.get("/macro-leading")
async def macro_leading():
    return await _cached_endpoint("leading", _build_leading)


async def _async_module(specs: list[tuple[str, str, str, str, str]]) -> dict[str, Any]:
    return _build_module(specs)


def _prefer_dxy(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """DXY 强制使用 gold 快照权威副本；宏观副本只参与一致性检查。"""
    by_key = {it.get("indicator"): it for it in items}
    dxy = by_key.get("dxy")
    fred = by_key.get("dxy_fred")
    canonical = latest_reference("dxy")
    if canonical.get("available"):
        clone = dict(dxy or {})
        clone.update({
            "indicator": "dxy",
            "label": "美元指数 DXY",
            "country": "us",
            "latest": {
                "date": canonical.get("as_of"),
                "value": canonical.get("value"),
            },
            "as_of": canonical.get("as_of"),
            "source": DXY_SOURCE,
            "unit": "指数",
        })
        points = list(clone.get("points") or [])
        current_point = clone["latest"]
        if points and points[-1].get("date") == current_point["date"]:
            points[-1] = current_point
        else:
            points.append(current_point)
        clone["points"] = points
        clone["prev"] = points[-2] if len(points) >= 2 else None
        clone["mom"] = (
            round(float(current_point["value"]) - float(points[-2]["value"]), 4)
            if len(points) >= 2 and points[-2].get("value") is not None
            else None
        )
        replica = (dxy or {}).get("latest") or {}
        replica_value = replica.get("value")
        diff = None
        try:
            if replica_value is not None:
                diff = round(abs(float(canonical["value"]) - float(replica_value)), 4)
        except (TypeError, ValueError):
            diff = None
        same_date = replica.get("date") == canonical.get("as_of")
        consistent = bool(same_date and diff is not None and diff <= 0.2)
        clone["replica_check"] = {
            "replica": "us_macro_monthly.dxy",
            "replica_as_of": replica.get("date"),
            "replica_value": replica_value,
            "abs_diff": diff,
            "threshold": 0.2,
            "consistent": consistent,
            "warning": None if consistent else "replica_stale_or_value_diff",
        }
        clone["note"] = (
            f"权威副本 {DXY_SOURCE}，as-of {canonical.get('as_of')}；"
            "us_macro_monthly.dxy 仅作副本校验"
        )
        out: list[dict[str, Any]] = []
        for item in items:
            if item.get("indicator") == "dxy":
                out.append(clone)
            elif item.get("indicator") == "dxy_fred":
                fallback = dict(item)
                fallback["role"] = "fallback_not_same_index"
                out.append(fallback)
            else:
                out.append(item)
        return out
    if dxy and dxy.get("latest"):
        dxy["source"] = "db:us_macro_monthly.dxy (replica)"
        return items
    if fred and fred.get("latest"):
        clone = dict(fred)
        clone["indicator"] = "dxy"
        clone["label"] = "美元指数（FRED 广义，备）"
        clone["note"] = (clone.get("note") or "") + "；gold-extra DXY 库空，FRED DTWEXBGS 备"
        out = []
        for it in items:
            if it.get("indicator") == "dxy":
                out.append(clone)
            else:
                out.append(it)
        return out
    return items


def _oecd_cn_note(notes: list[str], items: list[dict[str, Any]] | None = None) -> None:
    oecd_cn = next((it for it in (items or []) if it.get("indicator") == "oecd_cli_cn"), None)
    if oecd_cn and oecd_cn.get("latest"):
        return
    notes.append("OECD 中国 CLI：SDMX 9-key 结构错误，跳过")


async def _build_external() -> dict[str, Any]:
    data = _build_module(EXTERNAL_SPECS)
    data["items"] = _prefer_dxy(list(data.get("items") or []))
    return data


def _heatmap_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for table, indicator, label, country, tight_when in HEATMAP_SPECS:
        pack = percentile_1y(table, indicator)
        rows.append(
            {
                "indicator": indicator,
                "label": label,
                "country": country,
                "value": pack.get("value"),
                "percentile": pack.get("percentile"),
                "n": pack.get("n"),
                "unit": pack.get("unit") or "",
                "date": pack.get("date"),
                "tight_when": tight_when,
                "note": pack.get("note") or "",
            }
        )
    return rows


async def _build_fincond() -> dict[str, Any]:
    data = _build_module(FINCOND_SPECS)
    heatmap = _heatmap_rows()
    data["heatmap"] = heatmap
    heat_ok = any(r.get("percentile") is not None for r in heatmap)
    if not heat_ok:
        notes = list(data.get("notes") or [])
        notes.append("金融条件热力图：1年分位样本不足或库空")
        data["notes"] = notes
        data["note"] = "；".join(notes)
    return data


async def _build_leading() -> dict[str, Any]:
    data = _build_module(LEADING_SPECS)
    inv = {
        "t10y2y": inversion_monitor("t10y2y"),
        "t10y3m": inversion_monitor("t10y3m"),
    }
    data["inversion"] = inv
    notes = list(data.get("notes") or [])
    items = list(data.get("items") or [])
    _oecd_cn_note(notes, items)
    ism = next((it for it in items if it.get("indicator") == "ism_mfg"), None)
    if ism and not ism.get("latest"):
        notes.append("ISM：TradingEconomics 解析失败或页面无有效点")
    ism_n = next((it for it in items if it.get("indicator") == "ism_nfm"), None)
    if ism_n and not ism_n.get("latest"):
        notes.append("ISM 服务业：TradingEconomics 解析失败或页面无有效点")
    oecd = next((it for it in items if it.get("indicator") == "oecd_cli_us"), None)
    if oecd and not oecd.get("latest"):
        notes.append("OECD 美国 CLI：FRED 旧值空且 OECD SDMX 失败，跳过")
    uniq: list[str] = []
    for n in notes:
        if n not in uniq:
            uniq.append(n)
    data["notes"] = uniq
    data["note"] = "；".join(uniq)
    return data


def _norm_country(country: str) -> tuple[str, str] | None:
    c = (country or "").strip().lower()
    if c not in {"us", "cn"}:
        return None
    return c, ("cn_macro_monthly" if c == "cn" else "us_macro_monthly")


def _probe_table(table: str) -> str | None:
    """连通性探测。失败返回错误串，成功返回 None。不吞掉读库异常。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return str(exc)[:200]
    return None


def _indicator_meta(table: str) -> dict[str, dict[str, Any]]:
    """每指标点数 + 最近 collected_at（latest_map 不含这两列）。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                f"SELECT indicator, COUNT(*) AS n, MAX(collected_at) AS collected_at "
                f"FROM {table} GROUP BY indicator"
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("macro indicator meta fail table=%s err=%s", table, exc)
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        key = str(data.get("indicator") or "").strip()
        if not key:
            continue
        out[key] = {
            "points": int(data.get("n") or 0),
            "collected_at": str(data.get("collected_at") or ""),
        }
    return out


def _month_lag(latest_date: str | None) -> int:
    """当前月 − 最新 obs 月的自然月差；无法解析或为负时按 0。"""
    if not latest_date:
        return 0
    try:
        y = int(str(latest_date)[:4])
        m = int(str(latest_date)[5:7])
    except (TypeError, ValueError):
        return 0
    now = datetime.now(BJ_TZ)
    return max(0, (now.year - y) * 12 + (now.month - m))


async def _build_macro_series(country: str, indicator: str, limit: int) -> dict[str, Any]:
    parsed = _norm_country(country)
    if not parsed:
        return {
            "success": False,
            "country": country,
            "indicator": indicator,
            "unit": "",
            "points": [],
            "note": "country 仅支持 us 或 cn",
        }
    c, table = parsed
    err = _probe_table(table)
    if err:
        return {
            "success": False,
            "country": c,
            "indicator": indicator,
            "unit": "",
            "points": [],
            "note": f"读库失败：{err}",
        }
    lim = max(1, min(int(limit or 240), 1200))
    pts = read_series(table, indicator, lim)
    if not pts:
        return {
            "success": True,
            "country": c,
            "indicator": indicator,
            "unit": "",
            "points": [],
            "note": f"指标 {indicator} 不存在或无数据",
        }
    return {
        "success": True,
        "country": c,
        "indicator": indicator,
        "unit": str(pts[0].get("unit") or ""),
        "points": pts,
        "note": "",
    }


async def _build_macro_indicators(country: str) -> dict[str, Any]:
    parsed = _norm_country(country)
    if not parsed:
        return {
            "success": False,
            "country": country,
            "items": [],
            "note": "country 仅支持 us 或 cn",
        }
    c, table = parsed
    err = _probe_table(table)
    if err:
        return {
            "success": False,
            "country": c,
            "items": [],
            "note": f"读库失败：{err}",
        }
    mmap = latest_map(table)
    n_ind, _n_row = count_indicators(table)
    meta = _indicator_meta(table)
    keys = sorted(mmap.keys()) if mmap else sorted(meta.keys())
    if n_ind == 0 and not keys:
        return {"success": True, "country": c, "items": []}
    items: list[dict[str, Any]] = []
    for key in keys:
        row = mmap.get(key) or {}
        info = meta.get(key) or {}
        items.append(
            {
                "indicator": key,
                "label": key,
                "unit": str(row.get("unit") or ""),
                "latest_date": row.get("date") or "",
                "latest_value": row.get("value"),
                "points": int(info.get("points") or 0),
                "source": str(row.get("source") or ""),
                "collected_at": str(info.get("collected_at") or ""),
            }
        )
    return {"success": True, "country": c, "items": items}


async def _build_macro_freshness(country: str, months: int) -> dict[str, Any]:
    parsed = _norm_country(country)
    m = max(0, min(int(months if months is not None else 6), 36))
    if not parsed:
        return {
            "success": False,
            "country": country,
            "months": m,
            "items": [],
            "note": "country 仅支持 us 或 cn",
        }
    c, table = parsed
    err = _probe_table(table)
    if err:
        return {
            "success": False,
            "country": c,
            "months": m,
            "items": [],
            "note": f"读库失败：{err}",
        }
    mmap = latest_map(table)
    items: list[dict[str, Any]] = []
    for key, row in mmap.items():
        latest_date = row.get("date")
        has_point = bool(latest_date) and row.get("value") is not None
        if not has_point:
            items.append(
                {
                    "indicator": key,
                    "latest_date": latest_date or "",
                    "lag_months": 0,
                    "status": "empty",
                    "latest_value": None,
                    "unit": "",
                    "source": "",
                }
            )
            continue
        lag = _month_lag(str(latest_date))
        items.append(
            {
                "indicator": key,
                "latest_date": latest_date,
                "lag_months": lag,
                "status": "fresh" if lag <= m else "stale",
                "latest_value": row.get("value"),
                "unit": row.get("unit") or "",
                "source": row.get("source") or "",
            }
        )
    items.sort(key=lambda it: int(it.get("lag_months") or 0), reverse=True)
    return {"success": True, "country": c, "months": m, "items": items}


@router.get("/macro-series")
async def macro_series(
    country: str = Query("us"),
    indicator: str = Query(..., min_length=1),
    limit: int = Query(240, ge=1, le=1200),
):
    """原始历史序列（只读库，不触发采集）。"""
    key = f"series:{(country or '').strip().lower()}:{indicator}:{int(limit)}"
    return await _cached_endpoint(key, lambda: _build_macro_series(country, indicator, int(limit)))


@router.get("/macro-indicators")
async def macro_indicators(country: str = Query("us")):
    """指标目录（只读库）。"""
    key = f"indicators:{(country or '').strip().lower()}"
    return await _cached_endpoint(key, lambda: _build_macro_indicators(country))


@router.get("/macro-freshness")
async def macro_freshness(
    country: str = Query("us"),
    months: int = Query(6, ge=0, le=36),
):
    """数据新鲜度（只读库）。lag ≤ months 为 fresh。"""
    key = f"freshness:{(country or '').strip().lower()}:{int(months)}"
    return await _cached_endpoint(key, lambda: _build_macro_freshness(country, int(months)))
