"""/api/v1/composite/gold-market-extra — 贵金属看板二期增强聚合。

一期 dashboard（page_precious.js）接入后，一次请求补齐三类缺口数据：

1. ETF 持仓（GLD / SLV 吨数 + 日变化）
   - GLD：SPDR 官方 API api.spdrgoldshares.com historical-archive xlsx（含 5k+ 日历史）
   - SLV：iShares 产品页 SSR JSON 提取 Tonnes in Trust（页面无历史，日变化走本地历史文件）
2. 美元指数 DXY：FXCM 六币种按官方权重计算（免 yfinance 限频）
   DXY = 50.14348112 × EURUSD^-0.576 × USDJPY^0.136 × GBPUSD^-0.119 × USDCAD^0.091 × USDSEK^0.042 × USDCHF^0.036
3. 上期所金银仓单：fut/wsr（AU 单仓汇总 / AG 多仓库合计）

缓存策略（模块级 dict + TTL）：
- GLD / SLV / 仓单：6 小时（官网日更，足够）
- DXY：30 分钟
任一字段失败独立降级为 {available: false, error}，不阻塞整体。

输入：?trade_date=YYYYMMDD（可选，仓单日期；默认取沪金主力最新交易日）
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Query

from ._fetchers import fetch_json

log = logging.getLogger("fin-data.gold-market-extra")

router = APIRouter()

SPDR_XLSX_URL = (
    "https://api.spdrgoldshares.com/api/v1/historical-archive"
    "?product=gld&exchange=NYSE&lang=en"
)
IShares_SLV_PAGE = "https://www.ishares.com/us/products/239855/ishares-silver-trust"
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# DXY 官方权重公式的 6 个 FXCM 货币对
DXY_PAIRS = [
    ("EURUSD.FXCM", -0.576),
    ("USDJPY.FXCM", 0.136),
    ("GBPUSD.FXCM", -0.119),
    ("USDCAD.FXCM", 0.091),
    ("USDSEK.FXCM", 0.042),
    ("USDCHF.FXCM", 0.036),
]

# SLV 历史记录文件（日变化 = 本次 - 上次抓取），放 fin-data data 目录
SLV_HIST_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "etf_slv_history.json",
)

_TTL_ETF = 6 * 3600
_TTL_DXY = 30 * 60
_cache: dict[str, dict[str, Any]] = {}
_gld_xlsx_lock = asyncio.Lock()


def _cached_or(key: str, ttl: int) -> dict | None:
    ent = _cache.get(key)
    if not ent:
        return None
    if time.time() - ent["ts"] > ttl:
        return None
    return ent["data"]


def _store(key: str, data: dict) -> None:
    _cache[key] = {"ts": time.time(), "data": data}


# ---------- GLD：SPDR 官方 xlsx ----------

def _gld_cell_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if hasattr(value, "strftime"):
        try:
            return value.strftime("%Y-%m-%d")
        except Exception:
            pass
    s = str(value).strip()
    if not s or s == "Date":
        return None
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    if len(s) >= 10 and s[4:5] == "-":
        return s[:10]
    return None


def _gld_cell_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_gld_xlsx_history(content: bytes) -> list[dict[str, Any]]:
    """解析 historical-archive 全量行：date / tons / change_tons / ounces / nav_usd。"""
    import io

    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        ws = wb["US GLD Historical Archive"]
        raw_rows: list[list[Any]] = []
        for row in ws.iter_rows(values_only=True):
            if row and row[0] is not None and row[0] != "Date":
                raw_rows.append(list(row))
    finally:
        wb.close()
    out: list[dict[str, Any]] = []
    prev_tons: float | None = None
    for raw in raw_rows:
        date_iso = _gld_cell_date(raw[0])
        if not date_iso:
            continue
        # 列：Date, Closing Price, Ounces/Share, NAV..., Total Ounces, Tonnes, Total NAV
        tons = _gld_cell_float(raw[9]) if len(raw) > 9 else None
        ounces = _gld_cell_float(raw[8]) if len(raw) > 8 else None
        nav_usd = _gld_cell_float(raw[10]) if len(raw) > 10 else None
        change = (
            round(tons - prev_tons, 2)
            if (tons is not None and prev_tons is not None)
            else None
        )
        if tons is not None:
            prev_tons = tons
        out.append(
            {
                "date": date_iso,
                "tons": tons,
                "change_tons": change,
                "ounces": ounces,
                "nav_usd": nav_usd,
            }
        )
    return out


def fetch_gld_full_history_from_bytes(content: bytes) -> list[tuple]:
    """返回全部 (date, tons, change_tons, ounces, nav_usd)。"""
    return [
        (r["date"], r["tons"], r["change_tons"], r["ounces"], r["nav_usd"])
        for r in parse_gld_xlsx_history(content)
        if r.get("date") and r.get("tons") is not None
    ]


def _parse_gld_xlsx(content: bytes) -> dict:
    """解析 historical-archive xlsx，返回最新两日 Tonnes / Ounces / NAV。"""
    hist = parse_gld_xlsx_history(content)
    if len(hist) < 2:
        raise ValueError("GLD archive rows < 2")
    cur = hist[-1]
    return {
        "available": cur.get("tons") is not None,
        "tons": cur.get("tons"),
        "change_tons": cur.get("change_tons"),
        "ounces": cur.get("ounces"),
        "nav_usd": cur.get("nav_usd"),
        "date": cur.get("date"),
        "source": "SPDR api.spdrgoldshares.com historical-archive",
    }


async def _download_gld_xlsx() -> bytes:
    """下载 SPDR xlsx，模块级缓存，供当日快照与全量回填共用。"""
    async with _gld_xlsx_lock:
        cached = _cached_or("gld_xlsx", _TTL_ETF)
        if cached and cached.get("bytes"):
            return cached["bytes"]
        async with httpx.AsyncClient(timeout=45, headers={"User-Agent": UA}) as client:
            r = await client.get(SPDR_XLSX_URL)
            r.raise_for_status()
        _store("gld_xlsx", {"bytes": r.content})
        return r.content


async def fetch_gld_full_history() -> list[tuple]:
    """一次下载，返回 SPDR 全量历史元组列表。"""
    content = await _download_gld_xlsx()
    return await asyncio.to_thread(fetch_gld_full_history_from_bytes, content)


async def _fetch_gld() -> dict:
    cached = _cached_or("gld", _TTL_ETF)
    if cached:
        return cached
    content = await _download_gld_xlsx()
    data = await asyncio.to_thread(_parse_gld_xlsx, content)
    _store("gld", data)
    return data


# ---------- SLV：iShares 产品页 SSR ----------

_SLV_TONNES_RE = re.compile(r'"label":"Tonnes in Trust".*?"formattedValue":"([\d,\.]+)"', re.S)
_SLV_DATE_RE = re.compile(r'"formattedAsOfDate":"([A-Za-z]{3} \d{1,2}, \d{4})"')


def _parse_slv_page(html: str) -> tuple[float | None, str | None]:
    m = _SLV_TONNES_RE.search(html)
    tons = float(m.group(1).replace(",", "")) if m else None
    as_of = None
    md = _SLV_DATE_RE.search(html)
    if md:
        try:
            as_of = datetime.strptime(md.group(1), "%b %d, %Y").strftime("%Y-%m-%d")
        except ValueError:
            as_of = md.group(1)
    return tons, as_of


def _sub_days(date_yyyymmdd: str | None, days: int) -> str | None:
    """YYYYMMDD 减 N 天；None 输入返回 None。"""
    if not date_yyyymmdd:
        return None
    try:
        dt = datetime.strptime(date_yyyymmdd, "%Y%m%d")
        return (dt - timedelta(days=days)).strftime("%Y%m%d")
    except ValueError:
        return date_yyyymmdd


def _load_slv_history() -> list[dict]:
    try:
        with open(SLV_HIST_FILE, "r", encoding="utf-8") as f:
            import json

            return json.load(f)
    except Exception:
        return []


def _save_slv_history(hist: list[dict]) -> None:
    try:
        import json

        os.makedirs(os.path.dirname(SLV_HIST_FILE), exist_ok=True)
        with open(SLV_HIST_FILE, "w", encoding="utf-8") as f:
            json.dump(hist[-10:], f, ensure_ascii=False)
    except Exception as exc:  # 历史文件写失败不致命
        log.warning("slv history write failed: %s", exc)


async def _fetch_slv() -> dict:
    cached = _cached_or("slv", _TTL_ETF)
    if cached:
        return cached
    # iShares 反爬：需先访问产品页拿 cookie，再从 ajax 端点取 SSR HTML
    ajax_url = IShares_SLV_PAGE + "/1467271812596.ajax?fileType=csv&fileName=SLV_holdings"
    async with httpx.AsyncClient(timeout=25, headers={"User-Agent": UA}) as client:
        await client.get(IShares_SLV_PAGE)
        r = await client.get(ajax_url)
        r.raise_for_status()
    tons, as_of = await asyncio.to_thread(_parse_slv_page, r.text)
    if tons is None:
        data = {"available": False, "error": "SLV tonnes not found in page", "source": ajax_url}
        _store("slv", data)
        return data
    change = None
    wrote_db = False
    try:
        from core.gold_pm_db import get_etf_holding, get_prev_etf_tons, upsert_etf_holdings

        db_prev = get_prev_etf_tons("SLV", as_of)
        if db_prev is not None:
            change = round(tons - db_prev, 2)
        else:
            same = get_etf_holding("SLV", as_of)
            if same and same.get("change_tons") is not None:
                change = float(same["change_tons"])
        upsert_etf_holdings(
            [
                {
                    "trade_date": as_of,
                    "product": "SLV",
                    "tons": tons,
                    "change_tons": change,
                    "source": "iShares product page SSR (Tonnes in Trust)",
                }
            ]
        )
        wrote_db = True
    except Exception as exc:
        log.warning("slv db path failed, fallback json: %s", exc)
    if not wrote_db:
        hist = _load_slv_history()
        for ent in reversed(hist):
            if ent.get("as_of") == as_of and ent.get("tons") is not None:
                change = round(tons - float(ent["tons"]), 2)
                break
        hist.append({"as_of": as_of, "tons": tons, "ts": datetime.now(timezone.utc).isoformat()})
        _save_slv_history(hist)
    data = {
        "available": True,
        "tons": tons,
        "change_tons": change,
        "as_of": as_of,
        "net_assets_usd": None,
        "source": "iShares product page SSR (Tonnes in Trust)",
    }
    _store("slv", data)
    return data


# ---------- DXY：FXCM 六币种官方权重 ----------

async def _fetch_dxy() -> dict:
    cached = _cached_or("dxy", _TTL_DXY)
    if cached:
        return cached
    closes: dict[str, list[float]] = {}
    for code, _w in DXY_PAIRS:
        try:
            d = await fetch_json("/api/v1/tushare/fx/daily", {"ts_code": code, "limit": 2})
            items = (d or {}).get("items") or []
            closes[code] = [float(it["bid_close"]) for it in items if it.get("bid_close")]
        except Exception as exc:
            log.warning("dxy pair %s failed: %s", code, exc)
    if len(closes) < 6:
        data = {"available": False, "error": "FXCM pairs incomplete", "source": "FXCM"}
        _store("dxy", data)
        return data

    def calc(day_idx: int) -> float | None:
        try:
            v = 50.14348112
            for code, w in DXY_PAIRS:
                v *= closes[code][day_idx] ** w
            return v
        except Exception:
            return None

    cur = calc(0)
    prev = calc(1) if all(len(closes[c]) >= 2 for c, _ in DXY_PAIRS) else None
    trade_date = None
    try:
        d0 = await fetch_json("/api/v1/tushare/fx/daily", {"ts_code": "EURUSD.FXCM", "limit": 1})
        items = (d0 or {}).get("items") or []
        trade_date = items[0].get("trade_date") if items else None
    except Exception:
        pass
    data = {
        "available": cur is not None,
        "value": round(cur, 2) if cur is not None else None,
        "change_pct": round((cur / prev - 1) * 100, 2) if (cur and prev) else None,
        "trade_date": trade_date,
        "source": "FXCM 6-pair official weights",
    }
    _store("dxy", data)
    return data


# ---------- 上期所仓单（fut/wsr） ----------

async def _fetch_warehouse(trade_date: str | None) -> dict:
    cached = _cached_or("warehouse", _TTL_ETF)
    if cached:
        return cached
    out: dict[str, Any] = {}
    # 未指定日期时取沪金主力最新交易日
    if not trade_date:
        try:
            d = await fetch_json(
                "/api/v1/tushare/fut/daily", {"ts_code": "AU2610.SHF", "limit": 1}
            )
            items = (d or {}).get("items") or []
            if items:
                trade_date = items[0].get("trade_date")
        except Exception as exc:
            log.warning("warehouse au main date failed: %s", exc)

    def _agg(items: list[dict]) -> dict:
        vol = sum(float(i.get("vol") or 0) for i in items)
        chg = sum(float(i.get("vol_chg") or 0) for i in items)
        return {"vol_kg": vol, "vol_chg_kg": chg, "n_warehouses": len(items)}

    for sym, key in (("AU", "au"), ("AG", "ag")):
        try:
            # 仓单每日盘后更新：最新交易日可能为空，依次回退最多 4 个交易日
            items: list[dict] = []
            used_date = None
            for back in range(0, 5):
                d = await fetch_json(
                    "/api/v1/tushare/fut/wsr",
                    {"symbol": sym, "trade_date": _sub_days(trade_date, back)}
                    if trade_date else {"symbol": sym},
                )
                got = (d or {}).get("items") or []
                if got:
                    items = got
                    used_date = got[0].get("trade_date")
                    break
            if items:
                agg = _agg(items)
                out[key] = {
                    "available": True,
                    "vol_kg": agg["vol_kg"],
                    "vol_chg_kg": agg["vol_chg_kg"],
                    "trade_date": used_date,
                    "unit": "千克",
                    "source": "SHFE fut/wsr",
                }
            else:
                out[key] = {"available": False, "error": "empty", "source": "SHFE fut/wsr"}
        except Exception as exc:
            out[key] = {"available": False, "error": str(exc), "source": "SHFE fut/wsr"}
    out["trade_date"] = trade_date
    _store("warehouse", out)
    return out


# ---------- 主端点 ----------

def _build_interpretation(gld: dict, slv: dict, dxy: dict, wh: dict) -> list[str]:
    interpretation: list[str] = []
    g = gld.get("tons")
    if g is not None:
        interpretation.append(
            f"GLD 持仓 {g:.2f} 吨（{gld.get('date', '')}）" +
            (f"，较上日 {gld['change_tons']:+.2f} 吨" if gld.get("change_tons") is not None else "，日变化待更新")
        )
    s = slv.get("tons")
    if s is not None:
        interpretation.append(
            f"SLV 持仓 {s:.2f} 吨（{slv.get('as_of', '')}）" +
            (f"，较上日 {slv['change_tons']:+.2f} 吨" if slv.get("change_tons") is not None else "，日变化待更新")
        )
    dv = dxy.get("value")
    if dv is not None:
        interpretation.append(
            f"美元指数 {dv:.2f}" +
            (f"（{dxy['change_pct']:+.2f}%）" if dxy.get("change_pct") is not None else "") +
            " — FXCM 六币种按官方权重计算"
        )
    for key, label in (("au", "沪金仓单"), ("ag", "沪银仓单")):
        w = wh.get(key) or {}
        if w.get("available"):
            interpretation.append(
                f"{label} {w.get('vol_kg', 0):,.0f} 千克"
                + (f"（{w.get('vol_chg_kg', 0):+,.0f}）" if w.get("vol_chg_kg") else "")
                + f" · {w.get('trade_date', '')}"
            )
    return interpretation


def _payload(gld: dict, slv: dict, dxy: dict, wh: dict, *, db_hit: bool = False) -> dict:
    out = {
        "success": True,
        "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "etf": {"gld": gld, "slv": slv},
        "dxy": dxy,
        "warehouse": wh,
        "interpretation": _build_interpretation(gld, slv, dxy, wh),
        "_hint": "ETF 持仓/仓单日更；DXY 30 分钟缓存；SLV 日变化首日无基准显示待更新",
        "db_hit": db_hit,
    }
    if db_hit:
        out["source"] = "db:gold_pm_daily_snapshot"
    return out


def _response_from_snapshot(snap: dict) -> dict | None:
    """用快照 + ETF 历史拼回前端兼容结构。"""
    from core.gold_pm_db import get_etf_holding, to_yyyymmdd

    trade_date = snap.get("trade_date")
    ymd = to_yyyymmdd(trade_date) or ""
    gld_h = get_etf_holding("GLD", trade_date) or get_etf_holding("GLD") or {}
    slv_h = get_etf_holding("SLV", trade_date) or get_etf_holding("SLV") or {}
    src = "db:gold_pm_daily_snapshot"
    gld = {
        "available": snap.get("gld_tons") is not None,
        "tons": snap.get("gld_tons"),
        "change_tons": snap.get("gld_tons_chg"),
        "ounces": gld_h.get("ounces"),
        "nav_usd": gld_h.get("nav_usd"),
        "date": gld_h.get("trade_date") or trade_date,
        "source": src,
    }
    slv = {
        "available": snap.get("slv_tons") is not None,
        "tons": snap.get("slv_tons"),
        "change_tons": snap.get("slv_tons_chg"),
        "as_of": slv_h.get("trade_date") or trade_date,
        "net_assets_usd": None,
        "source": src,
    }
    dxy = {
        "available": snap.get("dxy") is not None,
        "value": snap.get("dxy"),
        "change_pct": snap.get("dxy_pct_chg"),
        "trade_date": ymd,
        "source": src,
    }

    def _wh(vol_key: str, chg_key: str) -> dict:
        vol = snap.get(vol_key)
        return {
            "available": vol is not None,
            "vol_kg": vol,
            "vol_chg_kg": snap.get(chg_key),
            "trade_date": ymd,
            "unit": "千克",
            "source": src,
        } if vol is not None else {"available": False, "error": "empty", "source": src}

    wh = {
        "au": _wh("au_wh_kg", "au_wh_chg_kg"),
        "ag": _wh("ag_wh_kg", "ag_wh_chg_kg"),
        "trade_date": ymd,
    }
    return _payload(gld, slv, dxy, wh, db_hit=True)


@router.get("/gold-etf-history")
async def gold_etf_history(
    product: str = Query("GLD", description="GLD / SLV"),
    days: int = Query(90, ge=1, le=500),
) -> dict:
    """GLD/SLV 持仓历史曲线（读 gold_etf_holdings_history）。"""
    product = (product or "GLD").strip().upper()
    if product not in {"GLD", "SLV"}:
        return {
            "success": False,
            "product": product,
            "points": [],
            "source": "db:gold_etf_holdings_history",
            "error": "product must be GLD or SLV",
        }
    try:
        from core.gold_pm_db import get_etf_history

        rows = get_etf_history(product, days=days)
    except Exception as exc:
        log.warning("gold-etf-history failed product=%s days=%s err=%s", product, days, exc)
        rows = []
    points = []
    for row in rows:
        points.append({
            "trade_date": row.get("trade_date"),
            "tons": row.get("tons"),
            "change_tons": row.get("change_tons"),
        })
    return {
        "success": True,
        "product": product,
        "points": points,
        "source": "db:gold_etf_holdings_history",
    }


@router.get("/gold-market-extra")
async def gold_market_extra(trade_date: str | None = Query(default=None)) -> dict:
    """贵金属看板二期增强：ETF 持仓 + DXY + 上期所仓单（逐字段降级）。"""
    try:
        from core.gold_pm_db import (
            get_latest_snapshot,
            persist_live_bundle,
            snapshot_daily_complete,
            snapshot_is_fresh,
        )

        snap = get_latest_snapshot()
        if snap and snapshot_is_fresh(snap.get("trade_date")) and snapshot_daily_complete(snap):
            built = _response_from_snapshot(snap)
            if built:
                return built
    except Exception as exc:
        log.warning("gold-market-extra db path failed, fallback live: %s", exc)

    gld_fut = asyncio.create_task(_fetch_gld())
    slv_fut = asyncio.create_task(_fetch_slv())
    dxy_fut = asyncio.create_task(_fetch_dxy())
    wh_fut = asyncio.create_task(_fetch_warehouse(trade_date))

    gld, slv, dxy, wh = await asyncio.gather(
        gld_fut, slv_fut, dxy_fut, wh_fut, return_exceptions=True
    )
    gld = gld if isinstance(gld, dict) else {"available": False, "error": str(gld) if gld else "err"}
    slv = slv if isinstance(slv, dict) else {"available": False, "error": str(slv) if slv else "err"}
    dxy = dxy if isinstance(dxy, dict) else {"available": False, "error": str(dxy) if dxy else "err"}
    wh = wh if isinstance(wh, dict) else {"available": False, "error": str(wh) if wh else "err"}

    try:
        persist_live_bundle(
            gld=gld, slv=slv, dxy=dxy, warehouse=wh, source="gold-market-extra"
        )
    except Exception as exc:
        log.warning("gold-market-extra persist failed: %s", exc)

    return _payload(gld, slv, dxy, wh, db_hit=False)
