"""/api/v1/composite/gold-miner-spread — 金价 vs 金矿股背离监控。

设计目标：监控伦敦金 (XAUUSD) 与金矿股指数/个股的涨跌背离，
当相关性跌破阈值时报警——防止"金价高位横盘但金矿股阴跌"的损失。

信号层次：
  1. 金矿指数背离：XAUUSD vs GDX（失败回退 GDXJ）滚动相关
  2. 个股背离：XAUUSD vs 赤峰/中金/西部/山金/湖南/恒邦 日涨跌幅相关
  3. 持仓基金跟踪：001302.OF NAV 与 XAUUSD 的 5/20/60 日相关
  4. 背离量级：当前累积偏离度（delta_pct）

告警阈值：
  - 5 日相关 < 0.3 → 🔴 严重背离
  - 5 日相关 < 0.5 → 🟡 弱背离
  - 累积偏离 > 5% → 金矿股大幅落后金价

输入：?window=90（历史窗口天数，默认 90）
输出：5 层背离信号 + 综合评分 + 中文解读
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query

from ._fetchers import fetch_json
from core.quote_cache import cache_quote, read_quote_cache

router = APIRouter()

BJ_TZ = timezone(timedelta(hours=8))

# 金矿股池（用户持仓 + 行业龙头）
MINER_STOCKS = [
    {"code": "600988.SH", "name": "赤峰黄金"},
    {"code": "600489.SH", "name": "中金黄金"},
    {"code": "601069.SH", "name": "西部黄金"},
    {"code": "000975.SZ", "name": "山金国际"},
    {"code": "002155.SZ", "name": "湖南黄金"},
    {"code": "002237.SZ", "name": "恒邦股份"},
]

# 美股金矿 ETF：tushare index/quote 无覆盖，改走 /web/history（yfinance）
GOLD_MINER_ETFS = [
    {"code": "GDX", "name": "VanEck Gold Miners ETF"},
    {"code": "GDXJ", "name": "VanEck Junior Gold Miners ETF"},
]

# 背离阈值
CORR_DANGER = 0.3   # 严重背离
CORR_WARN = 0.5     # 弱背离
DIVERGENCE_PCT_WARN = 5.0  # 累积偏离 > 5% 警告


def _today_str() -> str:
    return datetime.now(BJ_TZ).strftime("%Y%m%d")


def _back_str(days: int) -> str:
    return (datetime.now(BJ_TZ) - timedelta(days=days)).strftime("%Y%m%d")


def _to_iso_date(raw: Any) -> str:
    """统一成 YYYY-MM-DD（兼容 tushare YYYYMMDD / yfinance ISO）。"""
    s = str(raw or "").strip()
    if len(s) >= 10 and s[4] == "-":
        return s[:10]
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def _align_closes(
    left: list[tuple[str, float]],
    right: list[tuple[str, float]],
) -> tuple[list[float], list[float]]:
    """按 YYYY-MM-DD 交集对齐，保持日期升序。"""
    right_map = {d: c for d, c in right if d}
    xs: list[float] = []
    ys: list[float] = []
    for date, close in left:
        if date and date in right_map:
            xs.append(close)
            ys.append(right_map[date])
    return xs, ys


def _pct_change_series(prices: list[float]) -> list[float]:
    """价格序列 → 日涨跌幅序列。"""
    if len(prices) < 2:
        return []
    return [
        (prices[i] - prices[i - 1]) / prices[i - 1]
        for i in range(1, len(prices))
        if prices[i - 1] != 0
    ]


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    """Pearson 相关。"""
    if not xs or not ys or len(xs) != len(ys) or len(xs) < 3:
        return None
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = (sum((x - mx) ** 2 for x in xs)) ** 0.5
    dy = (sum((y - my) ** 2 for y in ys)) ** 0.5
    if dx == 0 or dy == 0:
        return None
    return round(num / (dx * dy), 4)


def _rolling_corr(xs: list[float], ys: list[float], window: int) -> float | None:
    """滚动 window 天相关。"""
    if len(xs) < window or len(ys) < window:
        return _pearson(xs, ys)
    return _pearson(xs[-window:], ys[-window:])


def _cumulative_divergence(xau_pct: list[float], miner_pct: list[float]) -> float:
    """累积偏离：sum(金矿日涨跌幅 - 金价日涨跌幅)。正数 = 金矿跑赢，负数 = 金矿落后。"""
    n = min(len(xau_pct), len(miner_pct))
    if n == 0:
        return 0.0
    return round(sum(miner_pct[-n:][i] - xau_pct[-n:][i] for i in range(n)) * 100, 2)


async def _fetch_web_history_points(symbol: str, days: int) -> list[tuple[str, float]]:
    """拉 yfinance 日线 (date, close)；ReadTimeout/429 重试一次；仍失败返回空。"""
    for attempt in (1, 2):
        try:
            d = await fetch_json(
                "/api/v1/web/history",
                {"symbol": symbol, "market": "US", "days": int(days)},
            )
            if isinstance(d, dict) and d.get("success"):
                out: list[tuple[str, float]] = []
                for row in d.get("points") or []:
                    if not isinstance(row, dict):
                        continue
                    date = _to_iso_date(row.get("date"))
                    close = row.get("close")
                    if not date or close is None:
                        continue
                    try:
                        price = float(close)
                    except (TypeError, ValueError):
                        continue
                    if price <= 0:
                        continue
                    out.append((date, price))
                out.sort(key=lambda x: x[0])
                return out
            if attempt == 1:
                await asyncio.sleep(2.0)
        except Exception:
            if attempt == 1:
                await asyncio.sleep(2.0)
    return []


async def _fetch_tencent_price(symbol: str) -> dict[str, Any] | None:
    """腾讯现价兜底：usGDX / usGDXJ。返回 {price, change_pct, date} 或 None。"""
    try:
        d = await fetch_json("/api/v1/realtime/quotes", {"symbols": "us" + symbol})
    except Exception:
        return None
    items = (d or {}).get("items") or []
    it = None
    if isinstance(items, dict):
        it = items.get("us" + symbol)
    elif isinstance(items, list):
        it = items[0] if items else None
    if not it:
        return None
    try:
        return {
            "price": float(it.get("last") or it.get("price")),
            "change_pct": it.get("change_percent") or it.get("change_pct"),
            "date": it.get("time") or it.get("date") or "",
        }
    except (TypeError, ValueError):
        return None


async def _fetch_stock_close(ts_code: str, start: str, end: str) -> list[float]:
    """拉个股日线 close 序列。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/stock/quote/daily",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": 200},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    items.sort(key=lambda x: x.get("trade_date", ""))
    return [it["close"] for it in items if it.get("close")]


async def _fetch_xau_dated(start: str, end: str) -> list[tuple[str, float]]:
    """拉 XAUUSD 日线 (YYYY-MM-DD, bid_close)。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/fx/daily",
            {"ts_code": "XAUUSD.FXCM", "start_date": start, "end_date": end, "limit": 200},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    dated: list[tuple[str, float]] = []
    for it in items:
        if not isinstance(it, dict) or not it.get("bid_close"):
            continue
        date = _to_iso_date(it.get("trade_date"))
        if not date:
            continue
        try:
            dated.append((date, float(it["bid_close"])))
        except (TypeError, ValueError):
            continue
    dated.sort(key=lambda x: x[0])
    return dated


async def _fetch_xau_close(start: str, end: str) -> list[float]:
    """拉 XAUUSD 日线 bid_close。"""
    return [close for _, close in await _fetch_xau_dated(start, end)]


async def _fetch_fund_nav_pct(ts_code: str, start: str, end: str) -> list[float]:
    """拉基金净值日涨跌幅（对齐后）。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/fund/nav",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": 200},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    items.sort(key=lambda x: x.get("nav_date", ""))
    prices = [it["unit_nav"] for it in items if it.get("unit_nav")]
    return _pct_change_series(prices)


async def _fetch_xau_spot() -> float | None:
    """伦敦金实时现货价。"""
    try:
        d = await fetch_json("/api/v1/realtime/precious-metals", {"products": "hf_XAU"})
        for it in (d or {}).get("items") or []:
            if it.get("product_key") == "hf_XAU":
                p = it.get("current_price")
                return float(p) if p else None
    except Exception:
        pass
    return None


def _corr_flag(corr: float | None) -> str:
    if corr is None:
        return "UNAVAILABLE"
    if corr < CORR_DANGER:
        return "DANGER"
    if corr < CORR_WARN:
        return "WARN"
    return "OK"


# 端点缓存（成功 30min / 失败 5min）——yfinance 上游抖动频繁，页面轮询不应重复触发
_CACHE: dict[str, tuple[float, dict[str, Any], bool]] = {}


def _cached_spread(window: int) -> dict[str, Any] | None:
    hit = _CACHE.get(f"miner-{window}")
    if not hit:
        return None
    ts, data, ok = hit
    ttl = 1800 if ok else 300
    if time.time() - ts < ttl:
        return data
    return None


@router.get("/gold-miner-spread")
async def gold_miner_spread(
    window: int = Query(90, ge=30, le=365, description="历史窗口天数"),
):
    """金价 vs 金矿股背离监控：金矿指数 + 个股 + 基金跟踪 + 综合告警。"""
    cached = _cached_spread(window)
    if cached is not None:
        return cached
    end = _today_str()
    # 90 个美股交易日 ≈ 130 日历日；多留缓冲以便与 GDX 日期对齐
    start = _back_str(window + 80)

    # 并发拉金价/基金；指数走 /web/history，GDX 与 GDXJ 串行以免 yfinance 并发限流
    xau_spot, xau_dated, fund_nav_pct = await asyncio.gather(
        _fetch_xau_spot(),
        _fetch_xau_dated(start, end),
        _fetch_fund_nav_pct("001302.OF", start, end),
    )
    xau_close = [close for _, close in xau_dated]
    gdx_pts = await _fetch_web_history_points("GDX", window)
    gdxj_pts: list[tuple[str, float]] = []
    if len(gdx_pts) < 5:
        gdxj_pts = await _fetch_web_history_points("GDXJ", window)

    # 个股 close
    stock_tasks = [_fetch_stock_close(s["code"], start, end) for s in MINER_STOCKS]
    stock_closes = await asyncio.gather(*stock_tasks)

    # ─── 1) 金矿指数背离 ─────────────────────────────────────────────
    xau_pct = _pct_change_series(xau_close)
    idx_meta = GOLD_MINER_ETFS[0]
    idx_pts = gdx_pts
    if len(gdx_pts) < 5 and gdxj_pts:
        idx_meta = GOLD_MINER_ETFS[1]
        idx_pts = gdxj_pts
    idx_xau_close, idx_close = _align_closes(xau_dated, idx_pts)
    idx_xau_pct = _pct_change_series(idx_xau_close)
    idx_pct = _pct_change_series(idx_close)

    idx_block: dict[str, Any] = {"available": False}
    if idx_xau_pct and idx_pct:
        c5 = _rolling_corr(idx_xau_pct, idx_pct, 5)
        c20 = _rolling_corr(idx_xau_pct, idx_pct, 20)
        c60 = _rolling_corr(idx_xau_pct, idx_pct, min(60, len(idx_xau_pct)))
        div = _cumulative_divergence(idx_xau_pct, idx_pct)
        idx_block = {
            "available": True,
            "index_code": idx_meta["code"],
            "index_name": idx_meta["name"],
            "corr_5d": c5,
            "corr_20d": c20,
            "corr_60d": c60,
            "corr_5d_flag": _corr_flag(c5),
            "cumulative_divergence_pct": div,
            "n_samples": len(idx_xau_pct),
            "note": _build_index_note(c5, div),
        }

    # ─── 2) 个股背离 ─────────────────────────────────────────────────
    stock_blocks: list[dict] = []
    for i, s in enumerate(MINER_STOCKS):
        sc_pct = _pct_change_series(stock_closes[i])
        if not xau_pct or not sc_pct:
            stock_blocks.append({
                "code": s["code"], "name": s["name"],
                "available": False, "note": "数据不足",
            })
            continue
        c5 = _rolling_corr(xau_pct, sc_pct, 5)
        c20 = _rolling_corr(xau_pct, sc_pct, 20)
        div = _cumulative_divergence(xau_pct, sc_pct)
        stock_blocks.append({
            "code": s["code"],
            "name": s["name"],
            "available": True,
            "corr_5d": c5,
            "corr_20d": c20,
            "corr_5d_flag": _corr_flag(c5),
            "cumulative_divergence_pct": div,
            "note": _build_stock_note(s["name"], c5, div),
        })

    # ─── 3) 基金跟踪 ─────────────────────────────────────────────────
    fund_block: dict[str, Any] = {"available": False}
    if xau_pct and fund_nav_pct:
        c5 = _rolling_corr(xau_pct, fund_nav_pct, 5)
        c20 = _rolling_corr(xau_pct, fund_nav_pct, 20)
        c60 = _rolling_corr(xau_pct, fund_nav_pct, min(60, len(xau_pct)))
        fund_block = {
            "available": True,
            "fund_code": "001302.OF",
            "fund_name": "前海开源金银珠宝混合C",
            "corr_5d": c5,
            "corr_20d": c20,
            "corr_60d": c60,
            "corr_5d_flag": _corr_flag(c5),
            "note": f"基金与金价 5/20/60 日相关: {c5}/{c20}/{c60} | "
                    f"{'⚠️ 跟踪偏弱' if (c5 or 0) < CORR_WARN else '✅ 跟踪正常'}",
        }

    # ─── 4) 综合告警 ─────────────────────────────────────────────────
    dangers = [sb for sb in stock_blocks if sb.get("corr_5d_flag") == "DANGER"]
    warns = [sb for sb in stock_blocks if sb.get("corr_5d_flag") == "WARN"]
    idx_danger = idx_block.get("corr_5d_flag") == "DANGER"

    alert_level = "OK"
    alert_messages: list[str] = []
    if idx_danger or len(dangers) >= 2:
        alert_level = "DANGER"
        alert_messages.append("🔴 金矿股与金价严重背离，减仓或暂停加仓金矿股")
    elif idx_block.get("corr_5d_flag") == "WARN" or warns:
        alert_level = "WARN"
        alert_messages.append("🟡 金矿股与金价弱背离，注意观察")
    else:
        alert_messages.append("✅ 金矿股与金价走势一致，无背离信号")

    if idx_block.get("cumulative_divergence_pct", 0) < -DIVERGENCE_PCT_WARN:
        alert_messages.append(
            f"⚠️ 金矿指数累积落后金价 {abs(idx_block['cumulative_divergence_pct']):.1f}%，"
            f"超过 {DIVERGENCE_PCT_WARN}% 阈值"
        )

    for sb in dangers:
        alert_messages.append(
            f"🔴 {sb['name']}({sb['code']}) 5日相关 {sb.get('corr_5d')} "
            f"（偏离 {sb.get('cumulative_divergence_pct')}%）"
        )

    # 历史末点仅在缓存为空时落库，避免冲掉已有实时涨跌幅
    if gdx_pts and not await read_quote_cache("GDX"):
        _last_d, last_px = gdx_pts[-1]
        await cache_quote("GDX", last_px, None, "yahoo")
    if gdxj_pts and not await read_quote_cache("GDXJ"):
        _last_d, last_px = gdxj_pts[-1]
        await cache_quote("GDXJ", last_px, None, "yahoo")

    # ─── GDX/GDXJ 历史全失败时：腾讯现价 → DB 缓存（相关性不可算，但页面有价可看）───
    if not idx_block.get("available"):
        q = await _fetch_tencent_price("GDX")
        if q and q.get("price"):
            idx_block["available"] = False
            idx_block["index_code"] = "GDX"
            idx_block["last_price"] = q["price"]
            idx_block["last_change_pct"] = q["change_pct"]
            idx_block["source"] = "tencent"
            idx_block["note"] = (
                f"yfinance 历史拉取超时，展示腾讯现价 {q['price']}"
                f"（{q.get('change_pct', '')}%）"
            )
            await cache_quote("GDX", q["price"], q.get("change_pct"), "tencent")
        else:
            cached = await read_quote_cache("GDX")
            if cached and cached.get("price"):
                fetched = cached.get("fetched_at") or ""
                src = cached.get("source") or "unknown"
                idx_block["available"] = False
                idx_block["index_code"] = "GDX"
                idx_block["last_price"] = cached["price"]
                idx_block["last_change_pct"] = cached.get("change_pct")
                idx_block["source"] = f"db_cache:{src}"
                idx_block["note"] = f"DB缓存 {fetched}"

    resp = {
        "scope": "金价 vs 金矿股背离监控",
        "as_of": datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "xau_spot_usd_per_oz": xau_spot,
        "window_days": window,
        "n_xau_samples": len(xau_close),
        "index_divergence": idx_block,
        "stock_divergence": stock_blocks,
        "fund_tracking": fund_block,
        "alert": {
            "level": alert_level,
            "messages": alert_messages,
        },
        "thresholds": {
            "corr_danger": CORR_DANGER,
            "corr_warn": CORR_WARN,
            "divergence_pct_warn": DIVERGENCE_PCT_WARN,
        },
        "_hint": (
            "5 日相关 < 0.3 = 严重背离（金矿股反向或横盘，金价在涨/跌）；"
            "累积偏离 > 5% = 金矿股大幅落后金价。"
            "此时应考虑减仓金矿股、保留纯黄金敞口。"
        ),
    }
    _CACHE[f"miner-{window}"] = (time.time(), resp, True)
    return resp


def _build_index_note(c5: float | None, div: float) -> str:
    if c5 is None:
        return "数据不足"
    if c5 < CORR_DANGER:
        return f"🔴 金矿指数与金价严重背离（5日相关 {c5}），累积偏离 {div:+.1f}%"
    if c5 < CORR_WARN:
        return f"🟡 金矿指数与金价弱相关（5日相关 {c5}），累积偏离 {div:+.1f}%"
    return f"✅ 跟踪正常（5日相关 {c5}），累积偏离 {div:+.1f}%"


def _build_stock_note(name: str, c5: float | None, div: float) -> str:
    if c5 is None:
        return "数据不足"
    if c5 < CORR_DANGER:
        return f"🔴 {name} 与金价严重背离（{c5}）"
    if c5 < CORR_WARN:
        return f"🟡 {name} 与金价弱相关（{c5}）"
    return f"✅ 正常（{c5}）"
