"""
/api/v1/composite/us-market-board/* — 美股市场一览看板（MVP）。

目标：一屏回答三个问题——行情如何 / 市场发生了什么 / 最新消息。
设计约束（产品需求 + 工程现实）：
  - 优先复用 fin-data 现有能力，缺项才引外部源；
  - 免费源标注延迟（腾讯实时 / Tushare 日频 / FRED T+1 / CBOE T+1 / 东财快讯）；
  - 任何单项失败置空，整体仍 200；数字全部来自上游，不编造；
  - 解读 = 规则 blocks（bond 面板同款风格）+ DeepSeek 100-200 字市场回顾（LLM 失败降级规则拼接）。

数据源：
  指数实时    腾讯 qt（usDJI/usINX/usIXIC/usNDX）      → /api/v1/realtime/quotes
  指数历史     Tushare index_global（SPX/IXIC/DJI/RUT） → /api/v1/tushare/index/quote/global
  费半代理     SMH ETF（腾讯）
  行业 ETF     11 个 Select Sector SPDR（腾讯）
  热门个股     Mag7+ 权重股批量（腾讯）
  VIX          FRED VIXCLS（T+1，本模块自算 5 年分位）
  美元指数     FRED DTWEXBGS（滞后数日，标注）
  Put/Call     CBOE 日度（复用 us-temperature/put-call-ratio）
  美债曲线     Tushare us-tycr（T+1）
  温度/情绪    复用 us-temperature/snapshot（SPX/NDX）
  新闻         东财 7×24 全球快讯关键词过滤（aspd/news/global）
  AI 回顾     DeepSeek（复用 onepage.interpret._call_llm，失败降级规则文）

缓存：overview 盘中成功 30s / 盘后成功 5min / 失败 60s；ai-summary 成功 30min / 失败 120s。
交易日：盘中 us_trade_date = 美股交易日历会话日；Tushare 日线末日只放 daily_as_of。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter

from core.overseas_session import (
    is_us_market_open,
    overview_ttl,
    resolve_session_trade_date,
    tencent_quote_date,
    us_session_date,
)
from ._fetchers import fetch_json
from onepage.interpret import _call_llm

log = logging.getLogger("fin-data.us-market-board")

router = APIRouter()

BJ_TZ = timezone(timedelta(hours=8))
SUMMARY_TTL_OK = 30 * 60
SUMMARY_TTL_FAIL = 2 * 60
_CAL_TTL = 6 * 3600

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SUMMARY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_US_CAL_CACHE: tuple[float, list[str]] = (0.0, [])

# 腾讯实时符号
TENCENT_INDICES = [
    ("DJI", "usDJI", "道琼斯"),
    ("SPX", "usINX", "标普500"),
    ("IXIC", "usIXIC", "纳斯达克"),
    ("NDX", "usNDX", "纳斯达克100"),
    ("RUT", "usIWM", "罗素2000"),
    ("SOX", "usSMH", "费城半导体*"),
]
TENCENT_SECTORS = [
    ("XLK", "usXLK", "科技"),
    ("XLF", "usXLF", "金融"),
    ("XLE", "usXLE", "能源"),
    ("XLV", "usXLV", "医疗"),
    ("XLY", "usXLY", "可选消费"),
    ("XLP", "usXLP", "必需消费"),
    ("XLI", "usXLI", "工业"),
    ("XLU", "usXLU", "公用事业"),
    ("XLRE", "usXLRE", "地产"),
    ("XLC", "usXLC", "通信"),
    ("XLB", "usXLB", "材料"),
]
TENCENT_EXTRA = [
    ("TLT", "usTLT", "美债20年+"),
    ("HYG", "usHYG", "高收益债"),
]
TENCENT_STOCKS = [
    "usAAPL", "usMSFT", "usNVDA", "usGOOGL", "usAMZN", "usMETA",
    "usTSLA", "usAVGO", "usJPM", "usLLY", "usBRK.B", "usWMT", "usXOM", "usNFLX",
]

# Tushare 国际指数历史可用代码（NDX/SOX 无，用腾讯实时兜底）
TUSHARE_INDEX_HISTORY = ["SPX", "IXIC", "DJI", "RUT"]

NEWS_STRONG = [
    "美股", "纳指", "标普", "道指", "美联储", "美债", "华尔街", "VIX",
    "鲍威尔", "FOMC", "CPI", "非农", "PCE", "盘前", "收盘",
]
NEWS_WEAK = ["美元", "关税", "财报", "加息", "降息", "纳斯达克", "高盛", "摩根"]
NEWS_EXCLUDE = ["海南", "国内", "A股", "沪指", "深成指", "创业板", "央行", "楼市", "基金定投", "银行理财", "人民币汇率", "离岸人民币"]
NEWS_LIMIT = 8

FRED_SERIES = {
    "vix": "VIXCLS",
    "dxy": "DTWEXBGS",
}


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


async def _fetch_us_open_dates() -> list[str]:
    """美股交易日历开市日（内存缓存 6h）。失败返回旧缓存或空。"""
    global _US_CAL_CACHE
    at, cached = _US_CAL_CACHE
    if cached and time.time() - at < _CAL_TTL:
        return cached
    now = _now_bj()
    start = (now - timedelta(days=40)).strftime("%Y%m%d")
    end = (now + timedelta(days=1)).strftime("%Y%m%d")
    try:
        d = await fetch_json(
            "/api/v1/tushare/us/trade-cal",
            {"start_date": start, "end_date": end, "is_open": "1"},
        )
        out: list[str] = []
        for it in (d or {}).get("items") or []:
            raw = (it or {}).get("cal_date") or (it or {}).get("trade_date")
            s = str(raw or "")
            if len(s) >= 8 and s[:8].isdigit():
                out.append(f"{s[0:4]}-{s[4:6]}-{s[6:8]}")
        if out:
            _US_CAL_CACHE = (time.time(), out)
            return out
    except Exception as exc:  # noqa: BLE001
        log.warning("us-board tradecal fail: %s", exc)
    return cached


async def _fetch_tencent(symbols: list[str]) -> dict[str, dict[str, Any]]:
    """批量拉腾讯实时，返回 {symbol: item}。"""
    if not symbols:
        return {}
    try:
        d = await fetch_json(
            "/api/v1/realtime/quotes",
            {"symbols": ",".join(symbols)},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("us-board tencent fail: %s", exc)
        return {}
    items = (d or {}).get("items") or []
    out: dict[str, dict[str, Any]] = {}
    for it in items:
        sym = str(it.get("symbol") or "")
        if sym.startswith("us"):
            out[sym] = it
    return out


async def _fetch_tushare_index_history(ts_code: str, start: str, end: str) -> list[dict[str, Any]]:
    try:
        d = await fetch_json(
            "/api/v1/tushare/index/quote/global",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": 600},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("us-board tushare hist fail %s: %s", ts_code, exc)
        return []
    items = (d or {}).get("items") or []
    items.sort(key=lambda x: str(x.get("trade_date") or ""))
    return items


def _pct_from_close(base: float, cur: float) -> float | None:
    if base is None or cur is None or base == 0:
        return None
    return (cur - base) / base * 100.0


async def _fetch_fred(series: str, limit: int) -> list[dict[str, str]]:
    """FRED observations（最新在前）。返回 [{"date": "YYYY-MM-DD", "value": "x"}]。"""
    import os

    key = os.getenv("FRED_API_KEY", "").strip()
    if not key:
        return []
    url = (
        "https://api.stlouisfed.org/fred/series/observations"
        f"?series_id={series}&api_key={key}&file_type=json"
        f"&sort_order=desc&limit={limit}"
    )
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(url)
            r.raise_for_status()
            d = r.json()
        obs = [o for o in d.get("observations", []) if o.get("value") not in (None, "", ".")]
        return obs[:limit]
    except Exception as exc:  # noqa: BLE001
        log.warning("us-board fred fail %s: %s", series, exc)
        return []


def _vix_zone(value: float) -> str:
    if value < 15:
        return "极低"
    if value < 18:
        return "低位"
    if value < 25:
        return "中性"
    if value < 30:
        return "偏高"
    return "高位"


def _build_index_items(
    tencent: dict[str, dict[str, Any]],
    history: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for key, sym, name in TENCENT_INDICES:
        it = tencent.get(sym)
        price = _as_float(it.get("last") if it else None)
        pct = _as_float(it.get("change_percent") if it else None)
        change = _as_float(it.get("change") if it else None)
        hist = history.get(key) or []
        cur_close = _as_float(hist[-1].get("close")) if hist else None
        source_note = "腾讯实时"
        # RUT：腾讯只有 IWM ETF，指数点位/涨跌幅以 Tushare 日线为准（实时缺失时）
        if key == "RUT" and hist and cur_close is not None:
            price = cur_close
            tush_pct = _as_float(hist[-1].get("pct_chg"))
            if tush_pct is not None:
                pct = tush_pct
            source_note = "Tushare 日线（IWM 实时兜底）"
        # 5/20 交易日前收盘 + YTD
        p5 = pct_20 = pct_ytd = None
        if hist:
            closes = [_as_float(h.get("close")) for h in hist if _as_float(h.get("close")) is not None]
            if len(closes) >= 6:
                p5 = _pct_from_close(closes[-6], closes[-1])
            if len(closes) >= 21:
                pct_20 = _pct_from_close(closes[-21], closes[-1])
            ytd_base = None
            for h in hist:
                td = str(h.get("trade_date") or "")
                if td[:4] == str(_now_bj().year):
                    if ytd_base is None:
                        ytd_base = _as_float(h.get("pre_close"))
                    break
            if ytd_base is not None and cur_close is not None:
                pct_ytd = _pct_from_close(ytd_base, cur_close)
        if key == "SOX":
            source_note = "腾讯实时（SMH 代理费半）"
        items.append({
            "key": key,
            "name": name,
            "symbol": sym,
            "price": price,
            "change": change,
            "change_pct": pct,
            "pct_5d": p5,
            "pct_20d": pct_20,
            "pct_ytd": pct_ytd,
            "source": source_note,
        })
    return items


def _build_sectors(tencent: dict[str, dict[str, Any]], spx_pct: float | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for sym, tsym, name in TENCENT_SECTORS:
        it = tencent.get(tsym)
        pct = _as_float(it.get("change_percent") if it else None)
        rel = None
        if pct is not None and spx_pct is not None:
            rel = round(pct - spx_pct, 2)
        out.append({
            "symbol": sym,
            "name": name,
            "price": _as_float(it.get("last") if it else None),
            "change_pct": pct,
            "rel_spx": rel,
        })
    return out


def _build_stocks(tencent: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    for tsym in TENCENT_STOCKS:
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
        out.append({
            "title": title,
            "summary": summary[:160],
            "time": rec.get("time"),
        })
        if len(out) >= NEWS_LIMIT:
            break
    return out


def _summary_block(card: str, label: str, text: str, tone: str) -> dict[str, Any]:
    return {"card": card, "label": label, "text": text, "tone": tone}


def _build_blocks(items: dict[str, Any]) -> list[dict[str, Any]]:
    """规则解读：缺项跳过，数字全部来自 items，不编造。"""
    blocks: list[dict[str, Any]] = []
    indices = items.get("indices") or []
    by_key = {i.get("key"): i for i in indices if isinstance(i, dict)}

    spx = by_key.get("SPX") or {}
    ixic = by_key.get("IXIC") or {}
    dji = by_key.get("DJI") or {}
    rut = by_key.get("RUT") or {}
    sox = by_key.get("SOX") or {}
    spx_pct = _as_float(spx.get("change_pct"))
    ixic_pct = _as_float(ixic.get("change_pct"))
    dji_pct = _as_float(dji.get("change_pct"))
    rut_pct = _as_float(rut.get("change_pct"))
    sox_pct = _as_float(sox.get("change_pct"))

    # 1. 大盘当日
    if spx_pct is not None and ixic_pct is not None and dji_pct is not None:
        ups = sum(1 for v in (spx_pct, ixic_pct, dji_pct) if v > 0)
        downs = sum(1 for v in (spx_pct, ixic_pct, dji_pct) if v < 0)
        if ups == 3:
            blocks.append(_summary_block("indices", "大盘", "美股三大指数集体收涨，市场风险偏好回升", "bullish"))
        elif downs == 3:
            blocks.append(_summary_block("indices", "大盘", "美股三大指数集体收跌，市场承压", "bearish"))
        else:
            blocks.append(_summary_block("indices", "大盘", "美股三大指数涨跌互现，结构分化明显", "neutral"))

    # 2. 科技 vs 大盘
    if sox_pct is not None and spx_pct is not None:
        diff = sox_pct - spx_pct
        if diff >= 1:
            blocks.append(_summary_block("indices", "半导体", f"费半(SMH) {sox_pct:+.2f}% 跑赢标普 {diff:+.2f}pct，科技风险偏好强", "bullish"))
        elif diff <= -1:
            blocks.append(_summary_block("indices", "半导体", f"费半(SMH) {sox_pct:+.2f}% 跑输标普 {diff:+.2f}pct，科技股走弱", "bearish"))
        else:
            blocks.append(_summary_block("indices", "半导体", f"费半(SMH) {sox_pct:+.2f}% 与大盘基本同步", "neutral"))

    # 3. 小盘 vs 大盘（广度代理）
    if rut_pct is not None and spx_pct is not None:
        rel = rut_pct - spx_pct
        if rel >= 0.5:
            blocks.append(_summary_block("indices", "广度", f"罗素2000 {rut_pct:+.2f}% 跑赢标普 {rel:+.2f}pct，小盘补涨、广度改善", "bullish"))
        elif rel <= -0.5:
            blocks.append(_summary_block("indices", "广度", f"罗素2000 {rut_pct:+.2f}% 跑输标普 {rel:+.2f}pct，资金集中大盘，广度偏弱", "bearish"))

    # 4. 中期动能
    spx_5d = _as_float(spx.get("pct_5d"))
    spx_20d = _as_float(spx.get("pct_20d"))
    if spx_5d is not None and spx_20d is not None:
        if spx_5d > 0 and spx_20d > 0:
            blocks.append(_summary_block("trend", "中期趋势", f"标普近5日 {spx_5d:+.2f}% / 近20日 {spx_20d:+.2f}%，中期趋势向上", "bullish"))
        elif spx_5d < 0 and spx_20d < 0:
            blocks.append(_summary_block("trend", "中期趋势", f"标普近5日 {spx_5d:+.2f}% / 近20日 {spx_20d:+.2f}%，中期趋势走弱", "bearish"))
        else:
            blocks.append(_summary_block("trend", "中期趋势", f"标普近5日 {spx_5d:+.2f}% / 近20日 {spx_20d:+.2f}%，中期震荡", "neutral"))

    # 5. VIX
    vix = items.get("vix") if isinstance(items.get("vix"), dict) else {}
    vix_val = _as_float(vix.get("value"))
    if vix_val is not None:
        blocks.append(_summary_block("sentiment", "VIX", f"VIX {vix_val:.2f}（{_vix_zone(vix_val)}）", "bullish" if vix_val < 18 else ("bearish" if vix_val >= 25 else "neutral")))

    # 6. PCR
    pcr = items.get("pcr") if isinstance(items.get("pcr"), dict) else {}
    pcr_val = _as_float(pcr.get("pcr_ratio"))
    if pcr_val is not None:
        if pcr_val >= 1.0:
            blocks.append(_summary_block("sentiment", "期权情绪", f"Put/Call {pcr_val:.2f} 偏防御，期权市场情绪谨慎", "bearish"))
        elif pcr_val <= 0.7:
            blocks.append(_summary_block("sentiment", "期权情绪", f"Put/Call {pcr_val:.2f} 偏低，期权市场情绪偏乐观", "bullish"))
        else:
            blocks.append(_summary_block("sentiment", "期权情绪", f"Put/Call {pcr_val:.2f} 中性区间", "neutral"))

    # 7. 温度
    temp = items.get("temperature") if isinstance(items.get("temperature"), dict) else {}
    spx_temp = temp.get("spx") if isinstance(temp.get("spx"), dict) else {}
    t_score = _as_float(spx_temp.get("temperature"))
    t_zone = spx_temp.get("zone_label")
    if t_score is not None:
        tone = "bullish" if t_score >= 60 else ("bearish" if t_score <= 40 else "neutral")
        blocks.append(_summary_block("sentiment", "市场温度", f"标普温度 {t_score:.0f}/100（{t_zone or '—'}）", tone))

    # 8. 美债
    rates = items.get("rates") if isinstance(items.get("rates"), dict) else {}
    y10 = _as_float(rates.get("y10"))
    y2 = _as_float(rates.get("y2"))
    if y10 is not None:
        tone = "bearish" if y10 >= 4.5 else "neutral"
        blocks.append(_summary_block("rates", "利率环境", f"美债10Y {y10:.2f}%{'（高位，压制估值）' if y10 >= 4.5 else '（中性区间）'}", tone))
    if y10 is not None and y2 is not None:
        spread = y10 - y2
        if spread >= 0.3:
            blocks.append(_summary_block("rates", "曲线形态", f"10Y-2Y {spread:.2f}pct 正常陡峭", "neutral"))
        elif 0 <= spread < 0.3:
            blocks.append(_summary_block("rates", "曲线形态", f"10Y-2Y {spread:.2f}pct 逼近持平，增长预期偏弱", "bearish"))
        else:
            blocks.append(_summary_block("rates", "曲线形态", f"10Y-2Y {spread:.2f}pct 倒挂，衰退警示", "bearish"))

    # 9. 美元
    dxy = _as_float(rates.get("dxy"))
    if dxy is not None:
        blocks.append(_summary_block("rates", "美元", f"DXY {dxy:.1f}（{'偏强' if dxy >= 105 else '中性' if dxy >= 100 else '偏弱'}，滞后数据）", "neutral"))

    # 10. 板块轮动
    sectors = items.get("sectors") or []
    valid = [s for s in sectors if isinstance(s, dict) and _as_float(s.get("change_pct")) is not None]
    if valid:
        top = max(valid, key=lambda s: _as_float(s.get("change_pct")) or 0)
        bottom = min(valid, key=lambda s: _as_float(s.get("change_pct")) or 0)
        top_pct = _as_float(top.get("change_pct"))
        bot_pct = _as_float(bottom.get("change_pct"))
        if top_pct is not None and bot_pct is not None and (top_pct - bot_pct) >= 1.0:
            blocks.append(_summary_block(
                "sectors", "板块轮动",
                f"领涨 {top.get('name')} {top_pct:+.2f}% / 领跌 {bottom.get('name')} {bot_pct:+.2f}%，行业分化明显",
                "neutral",
            ))
    return blocks


async def _build_overview() -> dict[str, Any]:
    now = _now_bj()
    today = now.strftime("%Y%m%d")
    start_hist = f"{now.year - 1}1101"

    # 并发拉取各源
    tencent_syms = (
        [sym for _, sym, _ in TENCENT_INDICES]
        + [sym for _, sym, _ in TENCENT_SECTORS]
        + [sym for _, sym, _ in TENCENT_EXTRA]
        + TENCENT_STOCKS
    )
    hist_codes = TUSHARE_INDEX_HISTORY

    async def _tencent_task():
        return await _fetch_tencent(tencent_syms)

    async def _hist_task():
        results: dict[str, list[dict[str, Any]]] = {}
        for code in hist_codes:
            results[code] = await _fetch_tushare_index_history(code, start_hist, today)
        return results

    async def _fred_task():
        vix, dxy = await asyncio.gather(
            _fetch_fred(FRED_SERIES["vix"], 1300),
            _fetch_fred(FRED_SERIES["dxy"], 40),
        )
        return vix, dxy

    async def _pcr_task():
        try:
            d = await fetch_json("/api/v1/composite/us-temperature/put-call-ratio", {"days": 2})
            return d if isinstance(d, dict) else {}
        except Exception as exc:  # noqa: BLE001
            log.warning("us-board pcr fail: %s", exc)
            return {}

    async def _temp_task():
        try:
            d = await fetch_json("/api/v1/composite/us-temperature/snapshot", {"index": "SPX"})
            return d if isinstance(d, dict) else {}
        except Exception as exc:  # noqa: BLE001
            log.warning("us-board temp fail: %s", exc)
            return {}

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
            log.warning("us-board rates fail: %s", exc)
            return {}

    async def _news_task():
        try:
            d = await fetch_json("/api/v1/aspd/news/global", {"page_size": 60})
            return _filter_news((d or {}).get("records") or [])
        except Exception as exc:  # noqa: BLE001
            log.warning("us-board news fail: %s", exc)
            return []

    async def _cal_task():
        return await _fetch_us_open_dates()

    tencent, history, (vix_obs, dxy_obs), pcr, temp, rates, news, open_dates = await asyncio.gather(
        _tencent_task(), _hist_task(), _fred_task(), _pcr_task(),
        _temp_task(), _rates_task(), _news_task(), _cal_task(),
    )

    # ---- VIX：FRED 最新 + 5 年分位 ----
    vix_payload: dict[str, Any] = {"available": False}
    if vix_obs:
        latest = vix_obs[0]
        vix_val = _as_float(latest.get("value"))
        if vix_val is not None:
            values = [v for o in vix_obs if (v := _as_float(o.get("value"))) is not None]
            rank = 0
            if values:
                rank = sum(1 for v in values if v <= vix_val) / len(values) * 100.0
            vix_payload = {
                "available": True,
                "value": vix_val,
                "date": _date_text(latest.get("date")),
                "percentile_5y": round(rank, 1),
                "zone": _vix_zone(vix_val),
                "source": "FRED T+1",
            }

    # ---- DXY ----
    dxy_payload: dict[str, Any] = {"available": False}
    if dxy_obs:
        latest = dxy_obs[0]
        dxy_val = _as_float(latest.get("value"))
        if dxy_val is not None:
            dxy_payload = {
                "available": True,
                "value": dxy_val,
                "date": _date_text(latest.get("date")),
                "source": "FRED（滞后数日）",
            }

    # ---- 美债曲线 ----
    rates_payload: dict[str, Any] = {"available": False}
    if rates:
        y2 = _as_float(rates.get("y2"))
        y10 = _as_float(rates.get("y10"))
        y30 = _as_float(rates.get("y30"))
        tlt = (tencent.get("usTLT") or {}).get("change_percent")
        hyg = (tencent.get("usHYG") or {}).get("change_percent")
        rates_payload = {
            "available": True,
            "date": _date_text(rates.get("date")),
            "y2": y2,
            "y10": y10,
            "y30": y30,
            "spread_10_2": round(y10 - y2, 2) if (y10 is not None and y2 is not None) else None,
            "tlt_pct": _as_float(tlt),
            "hyg_pct": _as_float(hyg),
            "dxy": dxy_payload.get("value") if dxy_payload.get("available") else None,
            "dxy_date": dxy_payload.get("date") if dxy_payload.get("available") else None,
            "source": "Tushare us-tycr T+1",
        }

    indices = _build_index_items(tencent, history)
    spx_pct = None
    for i in indices:
        if i.get("key") == "SPX":
            spx_pct = i.get("change_pct")
            break
    sectors = _build_sectors(tencent, spx_pct)
    stocks = _build_stocks(tencent)

    # ---- 温度（复用 us-temperature snapshot）----
    temp_payload: dict[str, Any] = {"available": False}
    if temp and temp.get("temperature") is not None:
        t_score = _as_float(temp.get("temperature"))
        zone_label = temp.get("zone_label") or (
            ("偏冷" if t_score <= 40 else "中性" if t_score <= 60 else "偏热")
            if t_score is not None else None
        )
        temp_payload = {
            "available": True,
            "temperature": t_score,
            "zone_label": zone_label,
            "quality_grade": temp.get("quality_grade"),
            "date": temp.get("date"),
            "sentiment_score": (temp.get("sentiment") or {}).get("score") if isinstance(temp.get("sentiment"), dict) else None,
            "sentiment_zone": (temp.get("sentiment") or {}).get("zone") if isinstance(temp.get("sentiment"), dict) else None,
        }

    items = {
        "indices": indices,
        "vix": vix_payload,
        "pcr": pcr,
        "temperature": temp_payload,
        "rates": rates_payload,
        "sectors": sectors,
        "stocks": stocks,
        "news": news,
    }
    blocks = _build_blocks(items)

    notes = [
        "指数/ETF/个股：腾讯行情（盘中实时；收盘后为最近收盘价）",
        "VIX/美元指数：FRED（T+1 或滞后数日）",
        "Put/Call：CBOE 日度（T+1）",
        "美债：Tushare Treasury（T+1）",
        "费城半导体为 SMH ETF 代理",
    ]
    daily_as_of = None
    if history.get("SPX"):
        daily_as_of = _date_text(history["SPX"][-1].get("trade_date"))
    session = us_session_date(now)
    clock_open = is_us_market_open(now)
    cal_today_open = (session in set(open_dates)) if open_dates else None
    market_open = bool(clock_open and (cal_today_open is not False))
    us_trade_date = resolve_session_trade_date(
        session_date=session,
        market_open=market_open,
        open_dates=open_dates,
        daily_as_of=daily_as_of,
        quote_date=tencent_quote_date(tencent, "usINX"),
    )
    return {
        "success": True,
        "as_of": now.strftime("%Y-%m-%d %H:%M:%S"),
        "us_trade_date": us_trade_date,
        "daily_as_of": daily_as_of,
        "market_open": market_open,
        "items": items,
        "blocks": blocks,
        "notes": notes,
        "meta": {
            "sources": ["tencent", "tushare", "fred", "cboe", "eastmoney"],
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
    if time.time() - at > overview_ttl(ok, is_us_market_open()):
        return None
    return payload


@router.get("/us-market-board/overview")
async def us_market_board_overview():
    """美股市场一览看板聚合数据 + 规则解读。"""
    cached = _overview_cached()
    if cached is not None:
        return cached
    try:
        payload = await _build_overview()
    except Exception as exc:  # noqa: BLE001
        log.exception("us-board overview build failed")
        payload = {"success": False, "error": str(exc)[:300]}
    _cache_put(_CACHE, "overview", payload)
    return payload


def _summary_fallback(items: dict[str, Any]) -> str:
    """LLM 不可用时的规则拼接摘要。"""
    parts: list[str] = []
    indices = items.get("indices") or []
    by_key = {i.get("key"): i for i in indices if isinstance(i, dict)}
    spx = by_key.get("SPX") or {}
    ixic = by_key.get("IXIC") or {}
    dji = by_key.get("DJI") or {}
    spx_pct = _as_float(spx.get("change_pct"))
    ixic_pct = _as_float(ixic.get("change_pct"))
    dji_pct = _as_float(dji.get("change_pct"))
    if None not in (spx_pct, ixic_pct, dji_pct):
        ups = sum(1 for v in (spx_pct, ixic_pct, dji_pct) if v > 0)
        if ups == 3:
            parts.append("美股三大指数集体收涨")
        elif ups == 0:
            parts.append("美股三大指数集体收跌")
        else:
            parts.append("美股三大指数涨跌互现")
        parts.append(f"标普500 {spx_pct:+.2f}%、纳指 {ixic_pct:+.2f}%、道指 {dji_pct:+.2f}%")
    sox = by_key.get("SOX") or {}
    sox_pct = _as_float(sox.get("change_pct"))
    if sox_pct is not None and spx_pct is not None:
        parts.append("半导体跑赢大盘" if sox_pct - spx_pct >= 0.5 else "半导体跑输大盘" if sox_pct - spx_pct <= -0.5 else "半导体与大盘同步")
    vix = items.get("vix") if isinstance(items.get("vix"), dict) else {}
    vix_val = _as_float(vix.get("value"))
    if vix_val is not None:
        parts.append(f"VIX {vix_val:.1f}，波动率{('低位' if vix_val < 18 else '中性' if vix_val < 25 else '偏高')}")
    rates = items.get("rates") if isinstance(items.get("rates"), dict) else {}
    y10 = _as_float(rates.get("y10"))
    if y10 is not None:
        parts.append(f"美债10Y {y10:.2f}%")
    sectors = items.get("sectors") or []
    valid = [s for s in sectors if isinstance(s, dict) and _as_float(s.get("change_pct")) is not None]
    if valid:
        top = max(valid, key=lambda s: _as_float(s.get("change_pct")) or 0)
        parts.append(f"领涨板块 {top.get('name')} {_as_float(top.get('change_pct')):+.2f}%")
    return "；".join(parts) + "。数据仅供参考，不构成投资建议。"


async def _build_ai_summary() -> dict[str, Any]:
    ov = await us_market_board_overview()
    if not isinstance(ov, dict) or ov.get("success") is False:
        return {"success": False, "note": "overview 失败，未生成市场回顾"}
    items = ov.get("items") or {}
    date_label = ov.get("us_trade_date") or ""
    blocks = ov.get("blocks") or []
    block_text = "；".join(f"{b.get('label')}:{b.get('text')}" for b in blocks if isinstance(b, dict))

    context_lines = [
        f"数据日期：{date_label}（{'美股盘中' if ov.get('market_open') else '美东收盘'}）",
        "指数（当日/5日/20日%）：" + "，".join(
            f"{i.get('name')} {_as_float(i.get('price')) or '--'} ({_as_float(i.get('change_pct')) or 0:+.2f}%/{_as_float(i.get('pct_5d')) or 0:+.2f}%/{_as_float(i.get('pct_20d')) or 0:+.2f}%)"
            for i in (items.get("indices") or []) if isinstance(i, dict) and i.get("key") in ("DJI", "SPX", "IXIC", "NDX", "RUT", "SOX")
        ),
    ]
    vix = items.get("vix") if isinstance(items.get("vix"), dict) else {}
    if vix.get("available"):
        context_lines.append(f"VIX {_as_float(vix.get('value')):.2f}（5年分位 {_as_float(vix.get('percentile_5y')):.0f}%）")
    pcr = items.get("pcr") if isinstance(items.get("pcr"), dict) else {}
    if _as_float(pcr.get("pcr_ratio")) is not None:
        context_lines.append(f"Put/Call {_as_float(pcr.get('pcr_ratio')):.2f}")
    rates = items.get("rates") if isinstance(items.get("rates"), dict) else {}
    if _as_float(rates.get("y10")) is not None:
        context_lines.append(
            f"美债 2Y {_as_float(rates.get('y2')):.2f}% / 10Y {_as_float(rates.get('y10')):.2f}% / 30Y {_as_float(rates.get('y30')):.2f}%"
        )
    sectors = items.get("sectors") or []
    if sectors:
        context_lines.append("行业ETF：" + "，".join(
            f"{s.get('name')}{_as_float(s.get('change_pct')):+.2f}%"
            for s in sectors if isinstance(s, dict) and _as_float(s.get("change_pct")) is not None
        ))
    news = items.get("news") or []
    if news:
        context_lines.append("重要快讯：" + "；".join(str(n.get("title"))[:60] for n in news[:4]))

    user_prompt = "\n".join(context_lines)
    system_prompt = (
        "你是美股市场分析师。根据给定数据写一段 100-200 字的「今日美股市场回顾」，要求：\n"
        "1. 只使用给定数据，不得编造任何数字或事件；\n"
        "2. 结构：先给当日大盘结论（涨/跌/分化），再点出关键驱动（板块/科技/利率/情绪），最后给一句前瞻判断；\n"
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
        log.warning("us-board llm summary fail: %s", exc)
        return {
            "success": True,
            "date_label": date_label,
            "summary": _summary_fallback(items),
            "fallback": True,
            "note": "AI 生成失败，降级为规则摘要",
        }


@router.get("/us-market-board/ai-summary")
async def us_market_board_ai_summary():
    """AI 生成 100-200 字今日美股市场回顾（LLM 失败降级规则拼接）。"""
    cached = _cache_get(_SUMMARY_CACHE, "summary", SUMMARY_TTL_OK)
    if cached is not None:
        return cached
    payload = await _build_ai_summary()
    ttl = SUMMARY_TTL_FAIL if payload.get("success") is False else SUMMARY_TTL_OK
    _cache_put(_SUMMARY_CACHE, "summary", payload)
    return payload
