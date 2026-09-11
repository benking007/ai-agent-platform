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
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Query

from core._timeutil import BJ_TZ
from core.gold_reference_data import (
    DXY_SOURCE,
    TIPS_SOURCE,
    latest_reference,
    read_reference_series,
)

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
DXY_BASE = 50.14348112
DXY_PAIRS = [
    ("EURUSD.FXCM", -0.576),
    ("USDJPY.FXCM", 0.136),
    ("GBPUSD.FXCM", -0.119),
    ("USDCAD.FXCM", 0.091),
    ("USDSEK.FXCM", 0.042),
    ("USDCHF.FXCM", 0.036),
]
_HISTORY_METRICS = {
    "gld",
    "slv",
    "dxy",
    "au_wh",
    "ag_wh",
    "gsr",
    "xau_usd",
    "xag_usd",
    "tips_10y",
    "cftc_gold_net",
}
_SNAPSHOT_COL_NDIGITS = {
    "dxy": 2,
    "gsr": 2,
    "xau_usd": 2,
    "xag_usd": 3,
    "tips_10y": 3,
    "cftc_gold_net": 0,
}
_HISTORY_NOTE = "历史数据积累中"
_TTL_HISTORY = 30 * 60
_SNAPSHOT_ITEM_FIELDS = (
    "trade_date",
    "gld_tons",
    "gld_tons_chg",
    "slv_tons",
    "slv_tons_chg",
    "dxy",
    "dxy_pct_chg",
    "au_wh_kg",
    "au_wh_chg_kg",
    "ag_wh_kg",
    "ag_wh_chg_kg",
    "cftc_gold_net",
    "cftc_as_of",
    "gsr",
    "xau_usd",
    "xag_usd",
    "tips_10y",
    "source",
    "collected_at",
)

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

def _parse_slv_page(html: str) -> tuple[float | None, str | None]:
    from services.ishares_metals import parse_tonnes

    return parse_tonnes(html)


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
    ajax_url = (
        IShares_SLV_PAGE + "/1467271812596.ajax?fileType=csv&fileName=SLV_holdings"
    )
    async with httpx.AsyncClient(
        timeout=25, follow_redirects=True, headers={"User-Agent": UA}
    ) as client:
        page = await client.get(IShares_SLV_PAGE)
        tons, as_of = (
            await asyncio.to_thread(_parse_slv_page, page.text)
            if page.is_success
            else (None, None)
        )
        if tons is None or as_of is None:
            r = await client.get(ajax_url)
            r.raise_for_status()
            tons, as_of = await asyncio.to_thread(_parse_slv_page, r.text)
    if tons is None or as_of is None:
        data = {
            "available": False,
            "error": "SLV tonnes not found in page",
            "source": ajax_url,
        }
        _store("slv", data)
        return data
    change = None
    wrote_db = False
    try:
        from core.gold_pm_db import (
            get_etf_holding,
            get_prev_etf_tons,
            upsert_etf_holdings,
        )

        same = get_etf_holding("SLV", as_of)
        if (
            same
            and same.get("tons") is not None
            and abs(float(same["tons"]) - tons) > 0.005
        ):
            log.warning(
                "SLV issuer/history mismatch date=%s stored=%s issuer=%s; old row retained",
                as_of,
                same["tons"],
                tons,
            )
        db_prev = get_prev_etf_tons("SLV", as_of)
        if db_prev is not None:
            change = round(tons - db_prev, 2)
        else:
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
            if (
                ent.get("as_of")
                and ent["as_of"] < as_of
                and ent.get("tons") is not None
            ):
                change = round(tons - float(ent["tons"]), 2)
                break
        hist.append(
            {
                "as_of": as_of,
                "tons": tons,
                "ts": datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
            }
        )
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

def _dxy_from_closes(closes: dict[str, float]) -> float:
    """DXY = 50.14348112 × 六币种官方权重幂积。缺任一币种会抛 KeyError。"""
    v = DXY_BASE
    for code, w in DXY_PAIRS:
        v *= closes[code] ** w
    return v


def _to_iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    s = str(value).strip()
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        return s[:10]
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def _points_from_pairs(pairs: list[tuple[str, float]], *, ndigits: int = 2) -> list[dict[str, Any]]:
    """pairs 已按日期升序；(date, value) → {date, value, change=当日-前日}。"""
    out: list[dict[str, Any]] = []
    prev: float | None = None
    for date, value in pairs:
        change = round(value - prev, ndigits) if prev is not None else None
        out.append({"date": date, "value": value, "change": change})
        prev = value
    return out


def _history_payload(
    metric: str,
    days: int,
    points: list[dict[str, Any]],
    source: str,
    note: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "success": True,
        "metric": metric,
        "days": days,
        "points": points,
        "source": source,
    }
    if note:
        out["note"] = note
    elif len(points) < 2:
        out["note"] = _HISTORY_NOTE
    return out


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
            return _dxy_from_closes({code: closes[code][day_idx] for code, _w in DXY_PAIRS})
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


def _spot_block(
    *,
    available: bool,
    price: float | None = None,
    change_pct: float | None = None,
    note: str = "",
) -> dict[str, Any]:
    return {
        "available": bool(available and price is not None and price > 0),
        "price": price if (price is not None and price > 0) else None,
        "change_pct": change_pct,
        "note": note,
    }


def _read_snapshot_xau_xag() -> dict[str, Any]:
    """最新一行含 xau_usd / xag_usd 的快照（失败返回空 dict）。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT xau_usd, xag_usd, trade_date FROM gold_pm_daily_snapshot "
                "WHERE xau_usd IS NOT NULL OR xag_usd IS NOT NULL "
                "ORDER BY trade_date DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("gold-market-extra snapshot xau/xag read failed: %s", exc)
        return {}
    if not row:
        return {}
    item = dict(row) if not isinstance(row, dict) else row
    out: dict[str, Any] = {}
    for key in ("xau_usd", "xag_usd"):
        val = _cell_num(item.get(key))
        if val is not None and val > 0:
            out[key] = val
    out["trade_date"] = _to_iso_date(item.get("trade_date"))
    return out


async def _fetch_xau_xag_spots() -> tuple[dict[str, Any], dict[str, Any]]:
    """伦敦金/银：realtime/precious-metals → gold_pm_daily_snapshot → 不可用。"""
    xau = _spot_block(available=False, note="precious-metals unavailable")
    xag = _spot_block(available=False, note="precious-metals unavailable")
    try:
        data = await asyncio.wait_for(
            fetch_json(
                "/api/v1/realtime/precious-metals",
                {"products": "hf_XAU,hf_XAG"},
            ),
            timeout=3.0,
        )
        for item in (data or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            key = str(item.get("product_key") or "")
            price = _cell_num(item.get("current_price"))
            chg = _cell_num(item.get("change_percent") or item.get("change_pct"))
            if key == "hf_XAU" and price is not None and price > 0:
                xau = _spot_block(
                    available=True,
                    price=price,
                    change_pct=chg,
                    note="realtime/precious-metals",
                )
            elif key == "hf_XAG" and price is not None and price > 0:
                xag = _spot_block(
                    available=True,
                    price=price,
                    change_pct=chg,
                    note="realtime/precious-metals",
                )
    except Exception as exc:  # noqa: BLE001
        log.warning("gold-market-extra precious-metals failed: %s", exc)

    if xau.get("available") and xag.get("available"):
        return xau, xag

    snap = await asyncio.to_thread(_read_snapshot_xau_xag)
    trade_date = snap.get("trade_date") or ""
    snap_note = f"DB快照 {trade_date} gold_pm_daily_snapshot".strip()
    if not xau.get("available") and snap.get("xau_usd"):
        xau = _spot_block(
            available=True,
            price=float(snap["xau_usd"]),
            change_pct=None,
            note=snap_note,
        )
    elif not xau.get("available"):
        xau = _spot_block(available=False, note="xau_usd unavailable")
    if not xag.get("available") and snap.get("xag_usd"):
        xag = _spot_block(
            available=True,
            price=float(snap["xag_usd"]),
            change_pct=None,
            note=snap_note,
        )
    elif not xag.get("available"):
        xag = _spot_block(available=False, note="xag_usd unavailable")
    return xau, xag


async def _attach_pm_spots(payload: dict[str, Any]) -> dict[str, Any]:
    xau, xag = await _fetch_xau_xag_spots()
    payload["xau_usd"] = xau
    payload["xag_usd"] = xag
    return payload


async def _attach_reference_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    """Force DXY/TIPS to the canonical local replicas used by other gold endpoints."""
    dxy, tips = await asyncio.gather(
        asyncio.to_thread(latest_reference, "dxy"),
        asyncio.to_thread(latest_reference, "tips_10y"),
    )
    if dxy.get("available"):
        payload["dxy"] = {
            "available": True,
            "value": dxy.get("value"),
            "change_pct": dxy.get("change"),
            "trade_date": str(dxy.get("as_of") or "").replace("-", ""),
            "as_of": dxy.get("as_of"),
            "source": DXY_SOURCE,
            "raw_source": dxy.get("raw_source"),
            "collected_at": dxy.get("collected_at"),
        }
    payload["tips_10y"] = {
        "available": bool(tips.get("available")),
        "value": tips.get("value"),
        "change": tips.get("change"),
        "as_of": tips.get("as_of"),
        "source": TIPS_SOURCE,
    }
    payload["reference_sources"] = {
        "dxy": DXY_SOURCE,
        "tips_10y": TIPS_SOURCE,
    }
    payload["interpretation"] = _build_interpretation(
        (payload.get("etf") or {}).get("gld") or {},
        (payload.get("etf") or {}).get("slv") or {},
        payload.get("dxy") or {},
        payload.get("warehouse") or {},
    )
    return payload


def _payload(gld: dict, slv: dict, dxy: dict, wh: dict, *, db_hit: bool = False) -> dict:
    out = {
        "success": True,
        "as_of": datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "etf": {"gld": gld, "slv": slv},
        "dxy": dxy,
        "warehouse": wh,
        "xau_usd": _spot_block(available=False, note="pending"),
        "xag_usd": _spot_block(available=False, note="pending"),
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


def _history_etf(product: str, days: int) -> dict[str, Any]:
    from core.gold_pm_db import get_etf_history

    metric = product.lower()
    try:
        rows = get_etf_history(product, days=days)
    except Exception as exc:
        log.warning("gold-extra-history etf failed product=%s days=%s err=%s", product, days, exc)
        rows = []
    points: list[dict[str, Any]] = []
    for row in rows or []:
        date = _to_iso_date(row.get("trade_date"))
        tons = row.get("tons")
        if not date or tons is None:
            continue
        chg = row.get("change_tons")
        points.append({
            "date": date,
            "value": float(tons),
            "change": None if chg is None else float(chg),
        })
    return _history_payload(metric, days, points, "db:gold_etf_holdings_history")


def _history_snapshot_col(days: int, col: str) -> list[tuple[str, float]]:
    """快照表某列升序，取最近 days 条（trade_date ≤ 今天、col IS NOT NULL）。"""
    if col not in _SNAPSHOT_COL_NDIGITS:
        return []
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                f"SELECT trade_date, `{col}` AS val FROM gold_pm_daily_snapshot "
                f"WHERE `{col}` IS NOT NULL AND trade_date <= %s "
                "ORDER BY trade_date DESC LIMIT %s",
                (today, max(int(days), 1)),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:
        log.warning("gold-extra-history snapshot col=%s db failed: %s", col, exc)
        return []
    pairs: list[tuple[str, float]] = []
    for row in reversed(list(rows or [])):
        item = dict(row) if not isinstance(row, dict) else row
        date = _to_iso_date(item.get("trade_date"))
        val = item.get("val")
        if not date or val is None:
            continue
        try:
            pairs.append((date, float(val)))
        except (TypeError, ValueError):
            continue
    return pairs


def _history_dxy_from_db(days: int) -> list[tuple[str, float]]:
    """快照表 dxy 升序，取最近 days 条（trade_date ≤ 今天）。"""
    return [
        (str(point["date"]), float(point["value"]))
        for point in read_reference_series("dxy", limit=days)
    ]


def _history_snapshot_metric(metric: str, days: int) -> dict[str, Any]:
    ndigits = _SNAPSHOT_COL_NDIGITS.get(metric, 2)
    if metric == "tips_10y":
        pairs = [
            (str(point["date"]), float(point["value"]))
            for point in read_reference_series("tips_10y", limit=days)
        ]
        source = TIPS_SOURCE
    else:
        pairs = _history_snapshot_col(days, metric)
        source = "db:gold_pm_daily_snapshot"
    if len(pairs) < 2:
        return _history_payload(metric, days, [], source)
    return _history_payload(
        metric,
        days,
        _points_from_pairs(pairs, ndigits=ndigits),
        source,
    )


async def _history_dxy(days: int) -> dict[str, Any]:
    try:
        pairs = await asyncio.to_thread(_history_dxy_from_db, days)
        if len(pairs) >= 2:
            return _history_payload(
                "dxy", days, _points_from_pairs(pairs, ndigits=2),
                DXY_SOURCE,
            )
    except Exception as exc:
        log.warning("gold-extra-history dxy db path failed: %s", exc)

    source = "FXCM 6-pair official weights"

    async def _one(code: str) -> tuple[str, dict[str, float]]:
        try:
            d = await fetch_json(
                "/api/v1/tushare/fx/daily",
                {"ts_code": code, "limit": min(days + 40, 365 + 40)},
            )
            items = (d or {}).get("items") or []
            out: dict[str, float] = {}
            for it in items:
                date = _to_iso_date(it.get("trade_date"))
                close = it.get("bid_close")
                if date and close is not None:
                    out[date] = float(close)
            return code, out
        except Exception as exc:
            log.warning("gold-extra-history dxy pair %s failed: %s", code, exc)
            return code, {}

    results = await asyncio.gather(*[_one(code) for code, _w in DXY_PAIRS])
    by_code = {code: mapping for code, mapping in results}
    if any(len(by_code.get(code) or {}) == 0 for code, _w in DXY_PAIRS):
        return _history_payload("dxy", days, [], source)
    common: set[str] | None = None
    for code, _w in DXY_PAIRS:
        keys = set(by_code[code].keys())
        common = keys if common is None else common & keys
    pairs: list[tuple[str, float]] = []
    for date in sorted(common or []):
        try:
            value = round(_dxy_from_closes({c: by_code[c][date] for c, _w in DXY_PAIRS}), 2)
            pairs.append((date, value))
        except Exception:
            continue
    if len(pairs) > days:
        pairs = pairs[-days:]
    return _history_payload("dxy", days, _points_from_pairs(pairs, ndigits=2), source)


async def _history_warehouse(symbol: str, metric: str, days: int) -> dict[str, Any]:
    source = "SHFE fut/wsr"
    today = datetime.now(timezone(timedelta(hours=8))).date()
    start = (today - timedelta(days=days)).strftime("%Y%m%d")
    end = today.strftime("%Y%m%d")
    try:
        d = await fetch_json(
            "/api/v1/tushare/fut/wsr",
            {
                "symbol": symbol,
                "start_date": start,
                "end_date": end,
                "limit": 6000,
            },
        )
        items = (d or {}).get("items") or []
    except Exception as exc:
        log.warning("gold-extra-history warehouse %s failed: %s", symbol, exc)
        return _history_payload(metric, days, [], source)
    by_date: dict[str, float] = {}
    for it in items:
        date = _to_iso_date(it.get("trade_date"))
        if not date:
            continue
        try:
            vol = float(it.get("vol") or 0)
        except (TypeError, ValueError):
            continue
        by_date[date] = by_date.get(date, 0.0) + vol
    pairs = [(date, round(by_date[date], 2)) for date in sorted(by_date)]
    return _history_payload(metric, days, _points_from_pairs(pairs, ndigits=2), source)


@router.get("/gold-extra-history")
async def gold_extra_history(
    metric: str = Query(
        "gld",
        description="gld|slv|dxy|au_wh|ag_wh|gsr|xau_usd|xag_usd|tips_10y|cftc_gold_net",
    ),
    days: int = Query(90, ge=1, le=365),
) -> dict:
    """资金持仓与库存历史曲线：GLD/SLV/DXY/仓单 + 金银比/伦敦金银/TIPS/CFTC。"""
    metric = (metric or "gld").strip().lower()
    if metric not in _HISTORY_METRICS:
        return {
            "success": False,
            "metric": metric,
            "days": days,
            "points": [],
            "source": "",
            "note": "metric must be gld|slv|dxy|au_wh|ag_wh|gsr|xau_usd|xag_usd|tips_10y|cftc_gold_net",
        }
    cache_key = f"extra_hist:{metric}:{days}"
    cached = _cached_or(cache_key, _TTL_HISTORY)
    if cached:
        return cached
    if metric in {"gld", "slv"}:
        data = await asyncio.to_thread(_history_etf, metric.upper(), days)
    elif metric == "dxy":
        data = await _history_dxy(days)
    elif metric == "au_wh":
        data = await _history_warehouse("AU", "au_wh", days)
    elif metric == "ag_wh":
        data = await _history_warehouse("AG", "ag_wh", days)
    else:
        data = await asyncio.to_thread(_history_snapshot_metric, metric, days)
    _store(cache_key, data)
    return data


def _cell_num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _cell_dt(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    s = str(value).strip()
    return s or None


def _cot_history_from_db(days: int) -> list[dict[str, Any]]:
    """gold_cot_weekly 升序，取最近 days 条。"""
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT report_date, noncomm_long, noncomm_short, noncomm_net, "
                "open_interest, net_pct_in_window, weekly_net_change "
                "FROM gold_cot_weekly WHERE report_date <= %s "
                "ORDER BY report_date DESC LIMIT %s",
                (today, max(int(days), 1)),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:
        log.warning("gold-cot-history db failed: %s", exc)
        return []
    points: list[dict[str, Any]] = []
    for row in reversed(list(rows or [])):
        item = dict(row) if not isinstance(row, dict) else row
        date = _to_iso_date(item.get("report_date"))
        if not date:
            continue
        points.append(
            {
                "date": date,
                "noncomm_long": _cell_num(item.get("noncomm_long")),
                "noncomm_short": _cell_num(item.get("noncomm_short")),
                "noncomm_net": _cell_num(item.get("noncomm_net")),
                "open_interest": _cell_num(item.get("open_interest")),
                "net_pct_in_window": _cell_num(item.get("net_pct_in_window")),
                "weekly_net_change": _cell_num(item.get("weekly_net_change")),
            }
        )
    return points


@router.get("/gold-cot-history")
async def gold_cot_history(
    days: int = Query(156, ge=1, le=500),
) -> dict:
    """CFTC COT 周持仓全历史（读 gold_cot_weekly）。"""
    cache_key = f"cot_hist:{days}"
    cached = _cached_or(cache_key, _TTL_HISTORY)
    if cached:
        return cached
    points = await asyncio.to_thread(_cot_history_from_db, days)
    data = {
        "success": True,
        "metric": "cot",
        "days": days,
        "points": points,
        "source": "db:gold_cot_weekly",
    }
    _store(cache_key, data)
    return data


def _parse_query_date(raw: str | None, default: str) -> str:
    iso = _to_iso_date(raw) if raw else None
    return iso or default


def _snapshot_items_from_db(start_date: str, end_date: str, limit: int) -> list[dict[str, Any]]:
    cols = ", ".join(
        f"`{name}`" if name == "source" else name for name in _SNAPSHOT_ITEM_FIELDS
    )
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                f"SELECT {cols} FROM gold_pm_daily_snapshot "
                "WHERE trade_date >= %s AND trade_date <= %s "
                "ORDER BY trade_date DESC LIMIT %s",
                (start_date, end_date, max(int(limit), 1)),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:
        log.warning("gold-snapshot db failed: %s", exc)
        return []
    items: list[dict[str, Any]] = []
    date_keys = {"trade_date", "cftc_as_of"}
    num_keys = {
        "gld_tons",
        "gld_tons_chg",
        "slv_tons",
        "slv_tons_chg",
        "dxy",
        "dxy_pct_chg",
        "au_wh_kg",
        "au_wh_chg_kg",
        "ag_wh_kg",
        "ag_wh_chg_kg",
        "cftc_gold_net",
        "gsr",
        "xau_usd",
        "xag_usd",
        "tips_10y",
    }
    for row in list(rows or []):
        item = dict(row) if not isinstance(row, dict) else row
        out: dict[str, Any] = {}
        for key in _SNAPSHOT_ITEM_FIELDS:
            val = item.get(key)
            if key in date_keys:
                out[key] = _to_iso_date(val)
            elif key == "collected_at":
                out[key] = _cell_dt(val)
            elif key in num_keys:
                out[key] = _cell_num(val)
            else:
                out[key] = None if val is None else str(val)
        items.append(out)
    return items


@router.get("/gold-snapshot")
async def gold_snapshot(
    start_date: str | None = Query(default=None, description="YYYY-MM-DD，默认 end-30 天"),
    end_date: str | None = Query(default=None, description="YYYY-MM-DD，默认今天"),
    limit: int = Query(100, ge=1, le=500),
) -> dict:
    """快照表原始行：按日期范围 / 条数查询（读 gold_pm_daily_snapshot）。"""
    today = datetime.now(timezone(timedelta(hours=8))).date()
    end_iso = _parse_query_date(end_date, today.isoformat())
    try:
        end_dt = datetime.strptime(end_iso, "%Y-%m-%d").date()
    except ValueError:
        end_dt = today
        end_iso = today.isoformat()
    start_default = (end_dt - timedelta(days=30)).isoformat()
    start_iso = _parse_query_date(start_date, start_default)
    if start_iso > end_iso:
        start_iso, end_iso = end_iso, start_iso
    items = await asyncio.to_thread(_snapshot_items_from_db, start_iso, end_iso, limit)
    return {
        "success": True,
        "count": len(items),
        "items": items,
        "source": "db:gold_pm_daily_snapshot",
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
                built = await _attach_reference_metrics(built)
                return await _attach_pm_spots(built)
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

    payload = _payload(gld, slv, dxy, wh, db_hit=False)
    payload = await _attach_reference_metrics(payload)
    return await _attach_pm_spots(payload)
