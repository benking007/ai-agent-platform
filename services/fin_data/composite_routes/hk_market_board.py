"""
/api/v1/composite/hk-market-board/* — 港股市场全貌看板（MVP）。

设计约束（与美股看板一致）：
  - 优先复用 fin-data 现有能力：腾讯实时（指数/个股/ETF/外汇）、Tushare（恒指历史/南向资金）、
    FRED（美元指数/美债）、东财 7×24 快讯；
  - 港股特有维度：南向资金（港股通净买入+十大成交股）、VHSI 波幅、行业成分股均值代理、
    简易情绪温度（VHSI+南向+动量加权，非官方指标，界面标注）；
  - 数据缺口如实标注：卖空比例、AH 溢价、涨跌家数暂无免费源（二期）；
  - 任何单项失败置空，整体仍 200；数字全部来自上游，不编造；
  - 解读 = 规则 blocks + DeepSeek 100-200 字「今日港股回顾」（LLM 失败降级规则拼接）。

数据源：
  指数实时    腾讯 qt（hkHSI/hkHSTECH/hkHSCEI）       → /api/v1/realtime/quotes
  恒指历史     Tushare index_global（HSI 5/20 日/YTD） → /api/v1/tushare/index/quote/global
  VHSI        腾讯 qt（hkVHSI）
  南向资金     Tushare hk ggt（daily 净额 + top10 成交股）
  板块代理     行业代表性成分股腾讯批量 → 按行业分组均值（界面标注）
  热门个股     权重股池腾讯批量 → 领涨/领跌
  外汇         腾讯 whUSDHKD / whHKDCNY
  美债10Y      Tushare us-tycr；美元指数 FRED DTWEXBGS
  新闻         东财 7×24 快讯关键词过滤（aspd/news/global）
  AI 回顾     DeepSeek（复用 onepage.interpret._call_llm，失败降级规则文）

缓存：overview 盘中成功 30s / 盘后成功 5min / 失败 60s；ai-summary 成功 30min / 失败 120s。
交易日：盘中 hk_trade_date = 港股交易日历今日（腾讯 time 为空不阻塞）；
        Tushare 恒指日线末日只放 daily_as_of。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter

from core.overseas_session import (
    hk_session_date,
    is_hk_market_open,
    overview_ttl,
    resolve_session_trade_date,
    tencent_quote_date,
)
from ._fetchers import fetch_json
from onepage.interpret import _call_llm

log = logging.getLogger("fin-data.hk-market-board")

router = APIRouter()

BJ_TZ = timezone(timedelta(hours=8))
SUMMARY_TTL_OK = 30 * 60
SUMMARY_TTL_FAIL = 2 * 60
_CAL_TTL = 6 * 3600

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SUMMARY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_HK_CAL_CACHE: tuple[float, list[str]] = (0.0, [])

# 腾讯实时符号
TENCENT_INDICES = [
    ("HSI", "hkHSI", "恒生指数"),
    ("HSTECH", "hkHSTECH", "恒生科技"),
    ("HSCEI", "hkHSCEI", "国企指数"),
]
TENCENT_VHSI = "hkVHSI"
TENCENT_FX = [("USDHKD", "whUSDHKD", "美元兑港币"), ("HKDCNY", "whHKDCNY", "港元兑人民币")]

# 行业代理池：{行业: [(腾讯符号, 名称), ...]}（成分股均值代理，界面标注）
SECTOR_POOL: dict[str, list[tuple[str, str]]] = {
    "科技": [
        ("hk00700", "腾讯控股"), ("hk09988", "阿里巴巴"), ("hk03690", "美团"),
        ("hk01810", "小米集团"), ("hk09618", "京东集团"), ("hk01024", "快手"),
    ],
    "金融": [
        ("hk00005", "汇丰控股"), ("hk01299", "友邦保险"), ("hk00939", "建设银行"),
        ("hk02318", "中国平安"), ("hk00388", "港交所"),
    ],
    "能源": [
        ("hk00883", "中国海油"), ("hk00857", "中国石油"), ("hk00386", "中国石化"),
    ],
    "医药": [
        ("hk02269", "药明生物"), ("hk01093", "石药集团"), ("hk06160", "百济神州"),
    ],
    "消费": [
        ("hk02020", "安踏体育"), ("hk02331", "李宁"), ("hk09633", "农夫山泉"),
    ],
    "地产": [
        ("hk00016", "新鸿基地产"), ("hk00012", "恒基地产"), ("hk01109", "华润置地"),
    ],
    "电信公用": [
        ("hk00941", "中国移动"), ("hk00728", "中国电信"), ("hk00002", "中电控股"),
    ],
}

# 领涨/领跌股票池（含指数权重 + 行业代表，去重）
STOCK_POOL = [
    "hk00700", "hk09988", "hk03690", "hk01810", "hk09618", "hk01024",
    "hk00005", "hk01299", "hk00939", "hk02318", "hk00388",
    "hk00883", "hk00857", "hk00386", "hk02269", "hk01093", "hk06160",
    "hk02020", "hk02331", "hk09633", "hk00016", "hk00012", "hk01109",
    "hk00941", "hk00728", "hk00002", "hk09999", "hk09626", "hk09888", "hk01024",
]

NEWS_STRONG = [
    "港股", "恒指", "恒生", "南向", "港股通", "中概", "H股", "AH股",
    "港交所", "金管局", "港元", "港币", "香港",
]
NEWS_WEAK = ["高股息", "红利", "腾讯", "阿里", "美团", "小米", "港股IPO", "二次上市"]
NEWS_EXCLUDE = ["A股", "沪指", "深成指", "创业板", "科创板", "北交所", "沪深", "陆股通", "北向"]
NEWS_LIMIT = 8

FRED_DXY = "DTWEXBGS"


def _now_bj() -> datetime:
    return datetime.now(BJ_TZ)


def _cache_get(cache: dict, key: str, ttl: float) -> dict[str, Any] | None:
    hit = cache.get(key)
    if not hit:
        return None
    at, payload = hit
    if time.time() - at > ttl:
        return None
    return payload


def _cache_put(cache: dict, key: str, payload: dict[str, Any]) -> None:
    cache[key] = (time.time(), payload)


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        n = float(value)
        if n != n or n in (float("inf"), float("-inf")):
            return None
        return n
    except (TypeError, ValueError):
        return None


def _date_text(d: Any) -> str:
    s = str(d or "")
    if len(s) >= 8 and s[:8].isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _pct_from_close(base: float, cur: float) -> float | None:
    if base is None or cur is None or base == 0:
        return None
    return (cur - base) / base * 100.0


async def _fetch_tencent(symbols: list[str]) -> dict[str, dict[str, Any]]:
    if not symbols:
        return {}
    try:
        d = await fetch_json(
            "/api/v1/realtime/quotes",
            {"symbols": ",".join(symbols)},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("hk-board tencent fail: %s", exc)
        return {}
    items = (d or {}).get("items") or []
    out: dict[str, dict[str, Any]] = {}
    for it in items:
        sym = str(it.get("symbol") or "")
        if sym in symbols:
            out[sym] = it
    return out


async def _fetch_hk_open_dates() -> list[str]:
    """港股交易日历开市日（内存缓存 6h）。失败返回旧缓存或空。"""
    global _HK_CAL_CACHE
    at, cached = _HK_CAL_CACHE
    if cached and time.time() - at < _CAL_TTL:
        return cached
    now = _now_bj()
    start = (now - timedelta(days=40)).strftime("%Y%m%d")
    end = now.strftime("%Y%m%d")
    try:
        d = await fetch_json(
            "/api/v1/tushare/hk/trade-cal",
            {"start_date": start, "end_date": end, "is_open": "1"},
        )
        out: list[str] = []
        for it in (d or {}).get("items") or []:
            raw = (it or {}).get("cal_date") or (it or {}).get("trade_date")
            s = str(raw or "")
            if len(s) >= 8 and s[:8].isdigit():
                out.append(f"{s[0:4]}-{s[4:6]}-{s[6:8]}")
        if out:
            _HK_CAL_CACHE = (time.time(), out)
            return out
    except Exception as exc:  # noqa: BLE001
        log.warning("hk-board tradecal fail: %s", exc)
    return cached


async def _fetch_hsi_history(start: str, end: str) -> list[dict[str, Any]]:
    try:
        d = await fetch_json(
            "/api/v1/tushare/index/quote/global",
            {"ts_code": "HSI", "start_date": start, "end_date": end, "limit": 600},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("hk-board hsi hist fail: %s", exc)
        return []
    items = (d or {}).get("items") or []
    items.sort(key=lambda x: str(x.get("trade_date") or ""))
    return items


async def _fetch_ggt_daily(start: str, end: str) -> list[dict[str, Any]]:
    try:
        d = await fetch_json(
            "/api/v1/tushare/hk/ggt/daily",
            {"start_date": start, "end_date": end, "limit": 20},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("hk-board ggt daily fail: %s", exc)
        return []
    items = (d or {}).get("items") or []
    items.sort(key=lambda x: str(x.get("trade_date") or ""))
    return items


async def _fetch_ggt_top10(trade_date: str) -> list[dict[str, Any]]:
    try:
        d = await fetch_json(
            "/api/v1/tushare/hk/ggt/top10",
            {"trade_date": trade_date},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("hk-board ggt top10 fail: %s", exc)
        return []
    return (d or {}).get("items") or []


async def _fetch_fred_dxy() -> dict[str, Any]:
    key = os.getenv("FRED_API_KEY", "").strip()
    if not key:
        return {"available": False}
    url = (
        "https://api.stlouisfed.org/fred/series/observations"
        f"?series_id={FRED_DXY}&api_key={key}&file_type=json"
        "&sort_order=desc&limit=5"
    )
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(url)
            r.raise_for_status()
            d = r.json()
        obs = [o for o in d.get("observations", []) if o.get("value") not in (None, "", ".")]
        if not obs:
            return {"available": False}
        val = _as_float(obs[0].get("value"))
        return {
            "available": val is not None,
            "value": val,
            "date": _date_text(obs[0].get("date")),
            "source": "FRED（滞后数日）",
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("hk-board fred dxy fail: %s", exc)
        return {"available": False}


def _build_index_items(
    tencent: dict[str, dict[str, Any]],
    hsi_hist: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    closes = [_as_float(h.get("close")) for h in hsi_hist if _as_float(h.get("close")) is not None]
    p5 = pct_20 = pct_ytd = None
    if closes:
        if len(closes) >= 6:
            p5 = _pct_from_close(closes[-6], closes[-1])
        if len(closes) >= 21:
            pct_20 = _pct_from_close(closes[-21], closes[-1])
        ytd_base = None
        for h in hsi_hist:
            td = str(h.get("trade_date") or "")
            if td[:4] == str(_now_bj().year):
                if ytd_base is None:
                    ytd_base = _as_float(h.get("pre_close"))
                break
        if ytd_base is not None and closes:
            pct_ytd = _pct_from_close(ytd_base, closes[-1])
    for key, sym, name in TENCENT_INDICES:
        it = tencent.get(sym)
        items.append({
            "key": key,
            "name": name,
            "symbol": sym,
            "price": _as_float(it.get("last") if it else None),
            "change": _as_float(it.get("change") if it else None),
            "change_pct": _as_float(it.get("change_percent") if it else None),
            "pct_5d": p5 if key == "HSI" else None,
            "pct_20d": pct_20 if key == "HSI" else None,
            "pct_ytd": pct_ytd if key == "HSI" else None,
            "source": "腾讯实时" + ("" if key != "HSI" else "（历史 Tushare）"),
        })
    return items


def _build_sectors(tencent: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name, members in SECTOR_POOL.items():
        pcts: list[float] = []
        total_pct = 0.0
        for sym, _label in members:
            it = tencent.get(sym)
            pct = _as_float(it.get("change_percent") if it else None)
            if pct is not None:
                pcts.append(pct)
                total_pct += pct
        if not pcts:
            out.append({"name": name, "change_pct": None, "member_count": len(members), "avg": None})
            continue
        out.append({
            "name": name,
            "change_pct": round(total_pct / len(pcts), 2),
            "member_count": len(pcts),
            "avg": True,
        })
    return out


def _build_stocks(tencent: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    for tsym in STOCK_POOL:
        it = tencent.get(tsym)
        if not it:
            continue
        pct = _as_float(it.get("change_percent"))
        price = _as_float(it.get("last"))
        if pct is None or price is None:
            continue
        rows.append({
            "symbol": tsym[2:],
            "name": str(it.get("name") or tsym[2:]),
            "price": price,
            "change_pct": pct,
        })
    rows.sort(key=lambda r: r["change_pct"], reverse=True)
    return {
        "gainers": rows[:5],
        "losers": list(reversed(rows[-5:])) if len(rows) >= 5 else list(reversed(rows)),
    }


def _build_southbound(
    ggt_daily: list[dict[str, Any]],
    top10: list[dict[str, Any]],
) -> dict[str, Any]:
    out: dict[str, Any] = {"available": False}
    if not ggt_daily:
        return out
    latest = ggt_daily[-1]
    buy = _as_float(latest.get("buy_amount"))
    sell = _as_float(latest.get("sell_amount"))
    if buy is None or sell is None:
        return out
    net = round(buy - sell, 2)
    history = []
    for row in ggt_daily[-10:]:
        b = _as_float(row.get("buy_amount"))
        s = _as_float(row.get("sell_amount"))
        if b is None or s is None:
            continue
        history.append({
            "date": _date_text(row.get("trade_date")),
            "buy": b,
            "sell": s,
            "net": round(b - s, 2),
        })
    # 十大成交股：合并沪/深通道，按净额排序
    merged: dict[str, dict[str, Any]] = {}
    for row in top10:
        code = str(row.get("ts_code") or "")
        if not code:
            continue
        m = merged.setdefault(code, {
            "ts_code": code,
            "name": row.get("name"),
            "close": _as_float(row.get("close")),
            "p_change": _as_float(row.get("p_change")),
            "net": 0.0,
        })
        m["net"] += _as_float(row.get("sh_net_amount")) or 0.0
        m["net"] += _as_float(row.get("sz_net_amount")) or 0.0
    ranked = sorted(merged.values(), key=lambda x: x["net"], reverse=True)
    out = {
        "available": True,
        "trade_date": _date_text(latest.get("trade_date")),
        "buy_amount": buy,
        "sell_amount": sell,
        "net_amount": net,
        "unit": "亿港元",
        "history": history,
        "top10": {
            "buy_top": [{"name": r["name"], "ts_code": r["ts_code"], "net": round(r["net"] / 1e8, 2)} for r in ranked[:3]],
            "sell_top": [{"name": r["name"], "ts_code": r["ts_code"], "net": round(r["net"] / 1e8, 2)} for r in ranked[-3:] if r["net"] < 0],
        },
        "source": "Tushare 港股通（T+1 口径，沪+深合并）",
    }
    return out


def _build_sentiment(
    vhsi: dict[str, Any],
    southbound: dict[str, Any],
    indices: list[dict[str, Any]],
) -> dict[str, Any]:
    """简易情绪温度（0-100）：VHSI 35% + 南向净买入 25% + HSI 5日 20% + HSI 20日 20%。非官方指标。"""
    scores: list[tuple[float, float]] = []  # (score, weight)
    vhsi_val = _as_float(vhsi.get("last")) if vhsi else None
    if vhsi_val is not None:
        if vhsi_val < 17:
            v_score = 90
        elif vhsi_val < 20:
            v_score = 75
        elif vhsi_val < 24:
            v_score = 60
        elif vhsi_val < 28:
            v_score = 40
        else:
            v_score = 20
        scores.append((v_score, 0.35))
    if southbound.get("available"):
        net = _as_float(southbound.get("net_amount"))
        if net is not None:
            if net > 0:
                s_score = 70
            elif net > -50:
                s_score = 50
            else:
                s_score = 30
            scores.append((s_score, 0.25))
    by_key = {i.get("key"): i for i in indices if isinstance(i, dict)}
    hsi = by_key.get("HSI") or {}
    p5 = _as_float(hsi.get("pct_5d"))
    p20 = _as_float(hsi.get("pct_20d"))
    if p5 is not None:
        scores.append((70 if p5 > 2 else 55 if p5 > 0 else 45 if p5 > -2 else 30, 0.2))
    if p20 is not None:
        scores.append((70 if p20 > 4 else 55 if p20 > 0 else 45 if p20 > -4 else 30, 0.2))
    if not scores:
        return {"available": False}
    total_w = sum(w for _, w in scores)
    score = round(sum(s * w for s, w in scores) / total_w, 1) if total_w else None
    zone = None
    if score is not None:
        if score < 25:
            zone = "极恐"
        elif score < 40:
            zone = "偏恐"
        elif score <= 60:
            zone = "中性"
        elif score <= 75:
            zone = "偏贪"
        else:
            zone = "极贪"
    return {
        "available": score is not None,
        "score": score,
        "zone": zone,
        "vhsi": vhsi_val,
        "method": "简易情绪温度 = VHSI 35% + 南向净买入 25% + 恒指5日动量 20% + 恒指20日动量 20%（非官方指标）",
    }


def _filter_news(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for rec in records:
        title = str(rec.get("title") or "")
        summary = str(rec.get("summary") or "")
        if any(k in title for k in NEWS_EXCLUDE) or any(k in summary for k in NEWS_EXCLUDE):
            continue
        strong = any(k in title or k in summary for k in NEWS_STRONG)
        weak_title = any(k in title for k in NEWS_WEAK)
        if not (strong or weak_title):
            continue
        out.append({"title": title, "summary": summary[:160], "time": rec.get("time")})
        if len(out) >= NEWS_LIMIT:
            break
    return out


def _summary_block(card: str, label: str, text: str, tone: str) -> dict[str, Any]:
    return {"card": card, "label": label, "text": text, "tone": tone}


def _build_blocks(items: dict[str, Any]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    indices = items.get("indices") or []
    by_key = {i.get("key"): i for i in indices if isinstance(i, dict)}
    hsi = by_key.get("HSI") or {}
    hstech = by_key.get("HSTECH") or {}
    hscei = by_key.get("HSCEI") or {}
    hsi_pct = _as_float(hsi.get("change_pct"))
    hstech_pct = _as_float(hstech.get("change_pct"))
    hscei_pct = _as_float(hscei.get("change_pct"))

    if None not in (hsi_pct, hstech_pct, hscei_pct):
        ups = sum(1 for v in (hsi_pct, hstech_pct, hscei_pct) if v > 0)
        downs = sum(1 for v in (hsi_pct, hstech_pct, hscei_pct) if v < 0)
        if ups == 3:
            blocks.append(_summary_block("indices", "大盘", "恒指/恒生科技/国企指数集体收涨，港股情绪偏暖", "bullish"))
        elif downs == 3:
            blocks.append(_summary_block("indices", "大盘", "恒指/恒生科技/国企指数集体收跌，港股承压", "bearish"))
        else:
            blocks.append(_summary_block("indices", "大盘", "港股主要指数涨跌互现，结构分化", "neutral"))

    if hstech_pct is not None and hsi_pct is not None:
        diff = hstech_pct - hsi_pct
        if diff >= 0.5:
            blocks.append(_summary_block("indices", "科技", f"恒生科技 {hstech_pct:+.2f}% 跑赢恒指 {diff:+.2f}pct，科技领涨", "bullish"))
        elif diff <= -0.5:
            blocks.append(_summary_block("indices", "科技", f"恒生科技 {hstech_pct:+.2f}% 跑输恒指 {diff:+.2f}pct，科技走弱", "bearish"))

    p5 = _as_float(hsi.get("pct_5d"))
    p20 = _as_float(hsi.get("pct_20d"))
    if p5 is not None and p20 is not None:
        if p5 > 0 and p20 > 0:
            blocks.append(_summary_block("trend", "中期趋势", f"恒指近5日 {p5:+.2f}% / 近20日 {p20:+.2f}%，中期趋势向上", "bullish"))
        elif p5 < 0 and p20 < 0:
            blocks.append(_summary_block("trend", "中期趋势", f"恒指近5日 {p5:+.2f}% / 近20日 {p20:+.2f}%，中期趋势走弱", "bearish"))
        else:
            blocks.append(_summary_block("trend", "中期趋势", f"恒指近5日 {p5:+.2f}% / 近20日 {p20:+.2f}%，中期震荡", "neutral"))

    sb = items.get("southbound") if isinstance(items.get("southbound"), dict) else {}
    if sb.get("available"):
        net = _as_float(sb.get("net_amount"))
        if net is not None:
            tone = "bullish" if net > 0 else "bearish"
            blocks.append(_summary_block(
                "southbound", "南向资金",
                f"港股通净{'买入' if net >= 0 else '卖出'} {abs(net):.1f} 亿港元（{sb.get('trade_date')}）",
                tone,
            ))

    vhsi = _as_float((items.get("sentiment") or {}).get("vhsi"))
    if vhsi is not None:
        zone = "低位" if vhsi < 20 else "中性" if vhsi < 25 else "偏高"
        blocks.append(_summary_block("sentiment", "VHSI", f"恒指波幅 VHSI {vhsi:.1f}（{zone}）", "bullish" if vhsi < 20 else ("bearish" if vhsi >= 25 else "neutral")))

    sent = items.get("sentiment") if isinstance(items.get("sentiment"), dict) else {}
    if sent.get("available") and _as_float(sent.get("score")) is not None:
        score = _as_float(sent.get("score"))
        blocks.append(_summary_block("sentiment", "情绪温度", f"港股情绪温度 {score:.0f}/100（{sent.get('zone')}，简易模型）", "bullish" if score >= 60 else ("bearish" if score <= 40 else "neutral")))

    sectors = items.get("sectors") or []
    valid = [s for s in sectors if isinstance(s, dict) and _as_float(s.get("change_pct")) is not None]
    if valid:
        top = max(valid, key=lambda s: _as_float(s.get("change_pct")) or 0)
        bottom = min(valid, key=lambda s: _as_float(s.get("change_pct")) or 0)
        top_pct = _as_float(top.get("change_pct"))
        bot_pct = _as_float(bottom.get("change_pct"))
        if top_pct is not None and bot_pct is not None:
            blocks.append(_summary_block(
                "sectors", "板块轮动",
                f"领涨 {top.get('name')} {top_pct:+.2f}% / 领跌 {bottom.get('name')} {bot_pct:+.2f}%（成分股均值代理）",
                "neutral",
            ))

    rates = items.get("rates") if isinstance(items.get("rates"), dict) else {}
    us10 = _as_float(rates.get("us10y"))
    if us10 is not None:
        blocks.append(_summary_block("rates", "利率环境", f"美债10Y {us10:.2f}%（{'高位，压制港股估值' if us10 >= 4.5 else '中性区间'}）", "bearish" if us10 >= 4.5 else "neutral"))
    return blocks


async def _build_overview() -> dict[str, Any]:
    now = _now_bj()
    today = now.strftime("%Y%m%d")
    start_hist = f"{now.year - 1}1101"
    ggt_start = (now - timedelta(days=15)).strftime("%Y%m%d")

    all_syms = (
        [sym for _, sym, _ in TENCENT_INDICES]
        + [TENCENT_VHSI]
        + [sym for _, sym, _ in TENCENT_FX]
        + list({sym for members in SECTOR_POOL.values() for sym, _ in members})
    )

    async def _tencent_task():
        return await _fetch_tencent(all_syms)

    async def _hist_task():
        return await _fetch_hsi_history(start_hist, today)

    async def _ggt_task():
        daily = await _fetch_ggt_daily(ggt_start, today)
        top10: list[dict[str, Any]] = []
        if daily:
            # top10 用最近交易日查询（当日可能无数据，如周末）
            top10 = await _fetch_ggt_top10(str(daily[-1].get("trade_date") or ""))
        return daily, top10

    async def _rates_task():
        try:
            d = await fetch_json(
                "/api/v1/tushare/rate/us-tycr",
                {"start_date": f"{now.year}0101", "end_date": today},
            )
            items = (d or {}).get("items") or []
            items.sort(key=lambda x: str(x.get("date") or ""))
            return items[-1] if items else {}
        except Exception as exc:  # noqa: BLE001
            log.warning("hk-board rates fail: %s", exc)
            return {}

    async def _dxy_task():
        return await _fetch_fred_dxy()

    async def _news_task():
        try:
            d = await fetch_json("/api/v1/aspd/news/global", {"page_size": 80})
            return _filter_news((d or {}).get("records") or [])
        except Exception as exc:  # noqa: BLE001
            log.warning("hk-board news fail: %s", exc)
            return []

    async def _cal_task():
        return await _fetch_hk_open_dates()

    tencent, hsi_hist, (ggt_daily, ggt_top10), rates, dxy, news, open_dates = await asyncio.gather(
        _tencent_task(), _hist_task(), _ggt_task(), _rates_task(),
        _dxy_task(), _news_task(), _cal_task(),
    )

    indices = _build_index_items(tencent, hsi_hist)
    sectors = _build_sectors(tencent)
    stocks = _build_stocks(tencent)
    southbound = _build_southbound(ggt_daily, ggt_top10)

    vhsi_item = tencent.get(TENCENT_VHSI) or {}
    sentiment = _build_sentiment(vhsi_item, southbound, indices)

    usd_hkd = (tencent.get("whUSDHKD") or {}).get("last")
    hkd_cny = (tencent.get("whHKDCNY") or {}).get("last")
    rates_payload = {
        "available": True,
        "usd_hkd": _as_float(usd_hkd),
        "hkd_cny": _as_float(hkd_cny),
        "us10y": _as_float(rates.get("y10")),
        "us10y_date": _date_text(rates.get("date")),
        "dxy": dxy.get("value") if dxy.get("available") else None,
        "dxy_date": dxy.get("date") if dxy.get("available") else None,
        "source": "腾讯外汇实时 / Tushare 美债 T+1 / FRED",
    }

    items = {
        "indices": indices,
        "southbound": southbound,
        "sectors": sectors,
        "stocks": stocks,
        "sentiment": sentiment,
        "rates": rates_payload,
        "news": news,
    }
    blocks = _build_blocks(items)

    notes = [
        "指数/个股/外汇：腾讯行情（盘中实时；收盘后为最近收盘价）",
        "南向资金：Tushare 港股通（T+1 口径，沪+深合并，单位亿港元）",
        "板块为代表性成分股涨跌幅均值代理，非官方行业指数",
        "卖空比例 / AH溢价 / 涨跌家数暂无免费数据源（二期）",
        "港股无涨跌幅限制，波动可能剧烈，注意风险",
    ]
    daily_as_of = _date_text(hsi_hist[-1].get("trade_date")) if hsi_hist else None
    session = hk_session_date(now)
    clock_open = is_hk_market_open(now)
    cal_today_open = (session in set(open_dates)) if open_dates else None
    market_open = bool(clock_open and (cal_today_open is not False))
    hk_trade_date = resolve_session_trade_date(
        session_date=session,
        market_open=market_open,
        open_dates=open_dates,
        daily_as_of=daily_as_of,
        quote_date=tencent_quote_date(tencent, "hkHSI"),
    )
    return {
        "success": True,
        "as_of": now.strftime("%Y-%m-%d %H:%M:%S"),
        "hk_trade_date": hk_trade_date,
        "daily_as_of": daily_as_of,
        "market_open": market_open,
        "items": items,
        "blocks": blocks,
        "notes": notes,
        "meta": {
            "sources": ["tencent", "tushare", "fred", "eastmoney"],
            "generated_at": now.isoformat(),
            "quote_mode": "live" if market_open else "close",
            "daily_as_of": daily_as_of,
        },
    }


def _overview_cached() -> dict[str, Any] | None:
    hit = _CACHE.get("overview")
    if not hit:
        return None
    at, payload = hit
    ok = isinstance(payload, dict) and payload.get("success") is not False
    if time.time() - at > overview_ttl(ok, is_hk_market_open()):
        return None
    return payload


@router.get("/hk-market-board/overview")
async def hk_market_board_overview():
    """港股市场全貌看板聚合数据 + 规则解读。"""
    cached = _overview_cached()
    if cached is not None:
        return cached
    try:
        payload = await _build_overview()
    except Exception as exc:  # noqa: BLE001
        log.exception("hk-board overview build failed")
        payload = {"success": False, "error": str(exc)[:300]}
    _cache_put(_CACHE, "overview", payload)
    return payload


def _summary_fallback(items: dict[str, Any]) -> str:
    parts: list[str] = []
    indices = items.get("indices") or []
    by_key = {i.get("key"): i for i in indices if isinstance(i, dict)}
    hsi = by_key.get("HSI") or {}
    hstech = by_key.get("HSTECH") or {}
    hsi_pct = _as_float(hsi.get("change_pct"))
    hstech_pct = _as_float(hstech.get("change_pct"))
    if hsi_pct is not None:
        parts.append(f"恒指{'收涨' if hsi_pct > 0 else '收跌'} {abs(hsi_pct):.2f}%")
    if hstech_pct is not None:
        parts.append(f"恒生科技 {hstech_pct:+.2f}%")
    sb = items.get("southbound") if isinstance(items.get("southbound"), dict) else {}
    if sb.get("available") and _as_float(sb.get("net_amount")) is not None:
        net = _as_float(sb.get("net_amount"))
        parts.append(f"南向净{'买入' if net >= 0 else '卖出'} {abs(net):.1f} 亿港元")
    sent = items.get("sentiment") if isinstance(items.get("sentiment"), dict) else {}
    if sent.get("available") and _as_float(sent.get("score")) is not None:
        parts.append(f"情绪温度 {_as_float(sent.get('score')):.0f}/100（{sent.get('zone')}）")
    sectors = items.get("sectors") or []
    valid = [s for s in sectors if isinstance(s, dict) and _as_float(s.get("change_pct")) is not None]
    if valid:
        top = max(valid, key=lambda s: _as_float(s.get("change_pct")) or 0)
        parts.append(f"领涨板块 {top.get('name')} {_as_float(top.get('change_pct')):+.2f}%")
    rates = items.get("rates") if isinstance(items.get("rates"), dict) else {}
    us10 = _as_float(rates.get("us10y"))
    if us10 is not None:
        parts.append(f"美债10Y {us10:.2f}%")
    return "；".join(parts) + "。数据仅供参考，不构成投资建议。"


async def _build_ai_summary() -> dict[str, Any]:
    ov = await hk_market_board_overview()
    if not isinstance(ov, dict) or ov.get("success") is False:
        return {"success": False, "note": "overview 失败，未生成市场回顾"}
    items = ov.get("items") or {}
    date_label = ov.get("hk_trade_date") or ""
    blocks = ov.get("blocks") or []
    block_text = "；".join(f"{b.get('label')}:{b.get('text')}" for b in blocks if isinstance(b, dict))

    context_lines = [
        f"数据日期：{date_label}（{'港股盘中' if ov.get('market_open') else '港股收盘'}）",
        "指数：" + "，".join(
            f"{i.get('name')} {_as_float(i.get('price')) or '--'} ({_as_float(i.get('change_pct')) or 0:+.2f}%)"
            for i in (items.get("indices") or []) if isinstance(i, dict)
        ),
    ]
    sb = items.get("southbound") if isinstance(items.get("southbound"), dict) else {}
    if sb.get("available"):
        net = _as_float(sb.get("net_amount"))
        if net is not None:
            context_lines.append(
                f"南向资金净额 {net:+.1f} 亿港元（负值=净卖出，正值=净买入，数据日期 {sb.get('trade_date')}）；"
                "十大成交净买入前三：" + "、".join(
                    f"{r.get('name')} {r.get('net'):+.1f}亿" for r in (sb.get("top10") or {}).get("buy_top") or []
                ) or "无"
            )
    sent = items.get("sentiment") if isinstance(items.get("sentiment"), dict) else {}
    if sent.get("available"):
        context_lines.append(f"情绪温度 {_as_float(sent.get('score')):.0f}/100（{sent.get('zone')}），VHSI {_as_float(sent.get('vhsi')):.1f}")
    sectors = items.get("sectors") or []
    if sectors:
        context_lines.append("板块（成分股均值）：" + "，".join(
            f"{s.get('name')}{_as_float(s.get('change_pct')):+.2f}%"
            for s in sectors if isinstance(s, dict) and _as_float(s.get("change_pct")) is not None
        ))
    rates = items.get("rates") if isinstance(items.get("rates"), dict) else {}
    parts_r = []
    if _as_float(rates.get("usd_hkd")) is not None:
        parts_r.append(f"美元兑港币 {_as_float(rates.get('usd_hkd')):.4f}")
    if _as_float(rates.get("us10y")) is not None:
        parts_r.append(f"美债10Y {_as_float(rates.get('us10y')):.2f}%")
    if parts_r:
        context_lines.append("汇率/利率：" + "，".join(parts_r))
    news = items.get("news") or []
    if news:
        context_lines.append("重要快讯：" + "；".join(str(n.get("title"))[:60] for n in news[:4]))

    user_prompt = "\n".join(context_lines)
    system_prompt = (
        "你是港股市场分析师。根据给定数据写一段 100-200 字的「今日港股回顾」，要求：\n"
        "1. 只使用给定数据，不得编造任何数字或事件；南向资金净额为负值表示净卖出，严禁颠倒方向；\n"
        "2. 结构：先给当日大盘结论（涨/跌/分化），再点出关键驱动（科技/南向资金/板块轮动/利率），最后给一句前瞻判断；\n"
        "3. 语言简洁克制，面向 A 股投资者的中文表述；\n"
        "4. 不要使用列表和标题，输出连续段落；\n"
        "5. 末尾不附加免责声明。"
    )
    try:
        content, _model, _usage = await _call_llm(system_prompt, user_prompt)
        content = (content or "").strip()
        if len(content) < 40:
            raise ValueError("llm summary too short")
        return {
            "success": True,
            "date_label": date_label,
            "summary": content,
            "fallback": False,
            "note": "AI 生成，仅供参考",
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("hk-board llm summary fail: %s", exc)
        return {
            "success": True,
            "date_label": date_label,
            "summary": _summary_fallback(items),
            "fallback": True,
            "note": "AI 生成失败，降级为规则摘要",
        }


@router.get("/hk-market-board/ai-summary")
async def hk_market_board_ai_summary():
    """AI 生成 100-200 字今日港股回顾（LLM 失败降级规则拼接）。"""
    cached = _cache_get(_SUMMARY_CACHE, "summary", SUMMARY_TTL_OK)
    if cached is not None:
        return cached
    payload = await _build_ai_summary()
    ttl = SUMMARY_TTL_FAIL if payload.get("success") is False else SUMMARY_TTL_OK
    _cache_put(_SUMMARY_CACHE, "summary", payload)
    return payload
