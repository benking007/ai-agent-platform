"""/api/v1/composite/bond-* — 债券看板 MVP 聚合。

日频端点库优先：库新鲜（<3 自然日）直接用库，实时源仅补缺/更新。
bond-overview：cn 走曲线表/官网（保持）；funding 读库（保持）；期货/Shibor/美债仍实时。
bond-curve cn：bond_curve_daily 到期口径（source 含中债官网）新鲜则用库，否则官网+落库。
bond-curve us：us_* 新鲜则用库，否则 tushare us-tycr 现查+落库。
bond-credit-curve：bond_curve_credit 新鲜则用库+同日国债，否则官网+落库。
bond-spreads：中债/中美利差读 bond_curve_daily 现算，美债区间仍现查。
bond-macro-ext：bond_macro_daily 各 indicator 最新值优先；缺项才问财并落库。
历史：bond-credit-spread-history / bond-macro-history / bond-etf-history 纯库查询。
模块级缓存：成功 30min / 失败 5min。问财并发 ≤4；单项失败置空，整体仍 200。

数据源：
  中债到期（主源）：中债官网 ycDetail / downBzqxDetail
  中债即期（备用）：POST /api/v1/macro/query（问财）
  美债：/tushare/rate/us-tycr + us-trycr（Treasury T+1）
  资金：/tushare/rate/shibor + /lpr
  期货：/tushare/fut/mapping + /fut/daily（T/TF/TS）
  ETF / 汇率：腾讯 realtime/quotes（TLT=usTLT、USDCNY=whUSDCNY）→ yahoo → realtime_quote_cache
  DXY：yahoo → gold-market-extra → DB
  盘中 overlay（60s）：A 股债券 ETF / 交易所回购 / TLT / USDCNY；失败 null+note，不伪造
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import httpx
from fastapi import APIRouter, Query

from ._fetchers import fetch_json, get_client
from core.quote_cache import cache_quote, read_quote_cache

log = logging.getLogger("fin-data.bond-market")

router = APIRouter()

BJ_TZ = timezone(timedelta(hours=8))
TTL_OK = 30 * 60
TTL_FAIL = 5 * 60
TTL_INTRADAY = 60
IWENCAI_CONCURRENCY = 4

SRC_CN = "问财/中债估值-即期"
SRC_CN_CB = "中债官网-到期"
SRC_US = "Treasury T+1"
SRC_US_TIPS = "Treasury T+1 TIPS"
SRC_SHIBOR = "Tushare Shibor"
SRC_LPR = "Tushare LPR"
SRC_FUT = "Tushare 国债期货"
SRC_ETF = "web/quote"
SRC_FX = "web/quote"

# 问财指标（macro_id 仅作校验/标注；查询走指标名，端点不支持按 id 过滤）
CN_TERMS: list[tuple[str, str, str]] = [
    ("1Y", "国债收益率:1年", "M005959894"),
    ("2Y", "国债收益率:2年", "L001618718"),
    ("5Y", "国债收益率:5年", "L001618546"),
    ("10Y", "国债收益率:10年", "M005959895"),
    ("30Y", "国债收益率:30年", "L001620157"),
]
US_CURVE_FIELDS = (
    "m1", "m2", "m3", "m6", "y1", "y2", "y3", "y5", "y7", "y10", "y20", "y30",
)
US_CURVE_11 = (
    ("1M", "m1"),
    ("3M", "m3"),
    ("6M", "m6"),
    ("1Y", "y1"),
    ("2Y", "y2"),
    ("3Y", "y3"),
    ("5Y", "y5"),
    ("7Y", "y7"),
    ("10Y", "y10"),
    ("20Y", "y20"),
    ("30Y", "y30"),
)
FUT_MAP = (("T", "T.CFX"), ("TF", "TF.CFX"), ("TS", "TS.CFX"))
ETF_SYMBOLS = ("TLT", "IEF", "SHY", "HYG", "LQD")
ETF_QUOTE_RETRY = frozenset({"HYG", "LQD"})
# 已验证腾讯盘中源（qt.gtimg.cn 200）；字段 TTL 走 overlay 60s
BOND_CN_ETF = (
    ("sh511010", "国债ETF"),
    ("sh511260", "十年国债ETF"),
    ("sh511090", "30年国债ETF"),
    ("sh511220", "城投债ETF"),
)
REPO_INTRADAY = (
    ("sh204001", "GC001"),
    ("sh204007", "GC007"),
    ("sz131810", "R-001"),
    ("sz131800", "R-007"),
)
INTRADAY_TC_SYMBOLS = (
    tuple(code for code, _ in BOND_CN_ETF)
    + tuple(code for code, _ in REPO_INTRADAY)
    + ("usTLT", "whUSDCNY")
)
# yfinance 并发易被限流（LQD 实测超时）；并行度 2，失败走腾讯/DB
_YF_BOND_SEM = asyncio.Semaphore(2)
YF_ITEM_TIMEOUT = 8.0
TC_ITEM_TIMEOUT = 3.0
GOLD_EXTRA_TIMEOUT = 8.0
SRC_FUNDING_IWC = "问财源"
Q_DR007_LATEST = "DR007 银行间质押式回购 7天 最新"
Q_DR007_HIST = "银行间质押式回购加权利率 DR007 历史 30天"
Q_POLICY_7D = "7天逆回购利率 最新"
DR007_MACRO_ID = "L001619493"

# 中债官网曲线（无 cookie / 无登录；ycDetail=最新 HTML，downBzqxDetail=历史 xlsx）
CHINABOND_HOST = "https://yield.chinabond.com.cn"
CHINABOND_CURVES: dict[str, str] = {
    "gov": "2c9081e50a2f9606010a3068cae70001",
    "cdb": "8a8b2ca037a7ca910137bfaa94fa5057",
    "mtn_aaa": "2c9081880fa9d507010fb8505b393fe7",
    "mtn_aaplus": "2c90818811d3f4ae0111e8b341f560e0",
    "mtn_aa": "2c9081e50a2f9606010a30acdae40176",
    "chengtou_aaa": "2c9081e91b55cc84011be3c53b710598",
}
CREDIT_CURVE_KEYS = ("mtn_aaa", "mtn_aaplus", "mtn_aa", "chengtou_aaa")
CREDIT_HISTORY_CURVES = ("mtn_aaa", "mtn_aaplus", "mtn_aa", "chengtou_aaa", "cdb")
CREDIT_HISTORY_TERMS = (1, 2, 5, 10, 30)
CREDIT_SHORT_ONLY = frozenset({"mtn_aaplus", "mtn_aa", "chengtou_aaa"})
CN_OVERVIEW_TERMS = (1.0, 2.0, 5.0, 10.0, 30.0)
CN_TERM_COL = {1: "cn_1y", 2: "cn_2y", 5: "cn_5y", 10: "cn_10y", 30: "cn_30y"}
DB_FRESH_DAYS = 3
MACRO_HISTORY_KEYS = ("cpi", "ppi", "iavg", "retail", "fai", "m1", "loan")
_CB_TD_RE = re.compile(r"<td>([0-9.]+)y</td>\s*<td>([0-9.]+)</td>", re.I)
_CB_DATE_RE = re.compile(r"workTime=(\d{4}-\d{2}-\d{2})")
_CB_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://yield.chinabond.com.cn/",
}

# 宏观扩展（问财 5 指标；额度受限返回 None → 如实 null，不 stale 回填）
MACRO_EXT_SPECS: list[tuple[str, str, str, str]] = [
    ("cpi", "CPI", "CPI同比 最新", "%"),
    ("ppi", "PPI", "PPI同比 最新", "%"),
    ("iavg", "工业增加值", "规模以上工业增加值同比 最新", "%"),
    ("retail", "社零", "社会消费品零售总额同比 最新", "%"),
    ("fai", "固投", "固定资产投资完成额 累计同比 最新", "%"),
    ("m1", "M1", "M1同比 最新", "%"),
    ("loan", "新增贷款", "新增人民币贷款 最新", "亿"),
]

_cache: dict[str, dict[str, Any]] = {}
# 成功数据额外保留 24h（内存 + 文件持久化），供问财额度受限/上游失败时 stale 回退（看板不空白）
_last_ok: dict[str, dict[str, Any]] = {}
_BOND_STALE_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "bond_stale_cache.json"
)
_iwencai_sem = asyncio.Semaphore(IWENCAI_CONCURRENCY)


def _load_stale_file() -> None:
    """启动时加载文件 stale（问财每日限额：重启后仍可回退昨日成功数据）。"""
    global _last_ok
    try:
        if os.path.exists(_BOND_STALE_FILE):
            with open(_BOND_STALE_FILE, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            now = time.time()
            loaded: dict[str, dict[str, Any]] = {}
            for k, v in (raw or {}).items():
                if isinstance(v, dict) and now - float(v.get("ts") or 0) <= 86400.0:
                    loaded[k] = v
            if loaded:
                _last_ok = loaded
    except Exception:  # noqa: BLE001
        pass


_load_stale_file()


def _today() -> str:
    return datetime.now(BJ_TZ).strftime("%Y%m%d")


def _back(days: int, base: str | None = None) -> str:
    if base and len(base) == 8 and base.isdigit():
        d = datetime.strptime(base, "%Y%m%d")
    else:
        d = datetime.now(BJ_TZ)
    return (d - timedelta(days=days)).strftime("%Y%m%d")


def _fmt_date_label(yyyymmdd: str | None) -> str:
    s = str(yyyymmdd or _today())
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _norm_date(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip().replace("-", "").replace("/", "")[:8]
    return s if len(s) == 8 and s.isdigit() else None


def _term_label(term: float) -> str:
    if abs(term - round(term)) < 1e-9:
        return f"{int(round(term))}Y"
    s = f"{term:.4f}".rstrip("0").rstrip(".")
    return f"{s}Y"


def _chinabond_url(path: str, yc_def_id: str, work_time: str | None) -> str:
    wt = work_time or datetime.now(BJ_TZ).strftime("%Y-%m-%d")
    return (
        f"{CHINABOND_HOST}/cbweb-mn/yc/{path}"
        f"?ycDefIds={yc_def_id}&zblx=txy&workTime={wt}"
        f"&dxbj=&qxlx=&yqqxN=&yqqxK=&wrjxCBFlag=0&locale=zh_CN"
    )


def _parse_chinabond_html(text: str) -> tuple[dict[float, float], str | None]:
    out: dict[float, float] = {}
    for match in _CB_TD_RE.finditer(text or ""):
        term = _as_float(match.group(1))
        val = _as_float(match.group(2))
        if term is None or val is None:
            continue
        out[float(term)] = float(val)
    if not out:
        raise RuntimeError("chinabond html 无有效期限")
    dm = _CB_DATE_RE.search(text or "")
    return out, (dm.group(1) if dm else None)


def _parse_chinabond_xlsx(content: bytes) -> dict[float, float]:
    import openpyxl

    # read_only 流式只读会丢掉表头后两列（首行只看到「曲线名称」），必须全量加载
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    try:
        ws = wb.active
        if ws is None:
            raise RuntimeError("chinabond xlsx 无工作表")
        out: dict[float, float] = {}
        for row in ws.iter_rows(values_only=True):
            if not row or len(row) < 3:
                continue
            term = _as_float(row[1])
            val = _as_float(row[2])
            if term is None or val is None:
                continue
            out[float(term)] = float(val)
        if not out:
            raise RuntimeError("chinabond xlsx 无有效期限")
        return out
    finally:
        wb.close()


def _prev_weekday(d: date | None = None) -> date:
    cur = d or datetime.now(BJ_TZ).date()
    if d is None and cur.weekday() >= 5:
        cur = cur - timedelta(days=1)
    else:
        cur = cur - timedelta(days=1)
    while cur.weekday() >= 5:
        cur -= timedelta(days=1)
    return cur


def _chinabond_xlsx(yc_def_id: str, work_time: str) -> dict[float, float]:
    url = _chinabond_url("downBzqxDetail", yc_def_id, work_time)
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        resp = client.post(url, headers=_CB_HEADERS)
        resp.raise_for_status()
        content = resp.content
    if not content:
        raise RuntimeError("chinabond xlsx 空响应")
    return _parse_chinabond_xlsx(content)


def _chinabond_yc_with_meta(
    yc_def_id: str, work_time: str | None = None
) -> tuple[dict[float, float], str | None]:
    """同步拉中债官网。work_time=None → ycDetail HTML，失败回退最近交易日 xlsx。"""
    if not yc_def_id:
        raise RuntimeError("chinabond ycDefId 为空")
    if work_time:
        return _chinabond_xlsx(yc_def_id, work_time), work_time
    html_err = ""
    try:
        url = _chinabond_url("ycDetail", yc_def_id, None)
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            resp = client.post(url, headers=_CB_HEADERS)
            resp.raise_for_status()
            text = resp.text
        return _parse_chinabond_html(text)
    except Exception as exc:  # noqa: BLE001
        html_err = str(exc)[:160]
        log.warning("chinabond html fail, try last weekday xlsx err=%s", exc)
    today = datetime.now(BJ_TZ).date()
    candidates = []
    if today.weekday() < 5:
        candidates.append(today)
    candidates.append(_prev_weekday(today))
    last_err = html_err or "html 无数据"
    for d in candidates:
        iso = d.isoformat()
        try:
            pts = _chinabond_xlsx(yc_def_id, iso)
            if pts:
                return pts, iso
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)[:160]
            continue
    raise RuntimeError(f"chinabond 无数据: {last_err}")


def _chinabond_yc(yc_def_id: str, work_time: str | None = None) -> dict[float, float]:
    """中债官网曲线 → {term_years: yield_pct}。失败抛错，由 _cached_endpoint 兜底。"""
    points, _asof = _chinabond_yc_with_meta(yc_def_id, work_time)
    return points


def _points_from_cb_map(
    points: dict[float, float], asof: str | None, terms: tuple[float, ...] | None = None
) -> list[dict[str, Any]]:
    ymd = _norm_date(asof) or _today()
    keys = terms if terms is not None else tuple(sorted(points.keys()))
    out: list[dict[str, Any]] = []
    for term in keys:
        val = points.get(term)
        if val is None:
            continue
        out.append(
            {
                "term": _term_label(term),
                "value": float(val),
                "date": ymd,
                "source": SRC_CN_CB,
            }
        )
    return out


def _cn_points_from_chinabond() -> list[dict[str, Any]]:
    points, asof = _chinabond_yc_with_meta(CHINABOND_CURVES["gov"], None)
    out = _points_from_cb_map(points, asof, CN_OVERVIEW_TERMS)
    if not out:
        raise RuntimeError("chinabond gov 缺 1/2/5/10/30Y")
    return out


def _cache_get(key: str) -> Any | None:
    ent = _cache.get(key)
    if not ent:
        return None
    if time.time() - float(ent["ts"]) > float(ent["ttl"]):
        return None
    return ent.get("data")


def _cache_put(key: str, data: Any, ttl: float) -> None:
    _cache[key] = {"ts": time.time(), "ttl": ttl, "data": data}
    # 记录最近一次成功结果（不限 ttl，供 stale 回退，24h 内有效）
    if isinstance(data, dict) and data.get("success", True) is not False:
        _last_ok[key] = {"ts": time.time(), "data": data}
        try:
            with open(_BOND_STALE_FILE, "w", encoding="utf-8") as fh:
                json.dump(_last_ok, fh, ensure_ascii=False)
        except Exception:  # noqa: BLE001
            pass


def _cache_stale(key: str, max_age: float = 86400.0) -> Any | None:
    """返回 24h 内最近一次成功数据；无则 None。"""
    ent = _last_ok.get(key)
    if not ent:
        return None
    if time.time() - float(ent["ts"]) > max_age:
        return None
    return ent.get("data")


def _with_cached_flag(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    out["_cached"] = True
    return out


async def _safe_get(path: str, params: dict[str, Any] | None = None) -> Any:
    try:
        return await fetch_json(path, params)
    except Exception as exc:  # noqa: BLE001
        log.warning("bond GET fail path=%s err=%s", path, exc)
        return None


async def _iwencai(query: str, page: int = 1, limit: int = 10) -> dict[str, Any] | None:
    """内部 POST /api/v1/macro/query。失败返回 None，不抛。"""
    async with _iwencai_sem:
        try:
            client = await get_client()
            resp = await client.post(
                "/api/v1/macro/query",
                json={"query": query, "page": page, "limit": limit},
                timeout=30.0,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("bond iwencai fail q=%s err=%s", query[:80], exc)
            return None
    if not isinstance(data, dict):
        return None
    if data.get("success") is False:
        return None
    return data


def _iwencai_rows(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    datas = payload.get("datas")
    return [row for row in datas if isinstance(row, dict)] if isinstance(datas, list) else []


def _row_point(row: dict[str, Any]) -> dict[str, Any] | None:
    value = _as_float(row.get("指标值"))
    date = _norm_date(row.get("时间"))
    if value is None or not date:
        return None
    return {
        "date": date,
        "value": value,
        "macro_id": row.get("macro_id"),
        "name": row.get("macro_name") or row.get("指标"),
        "unit": row.get("单位") or "%",
    }


async def _cn_latest(term: str, query: str, macro_id: str) -> dict[str, Any] | None:
    payload = await _iwencai(query, page=1, limit=5)
    for row in _iwencai_rows(payload):
        point = _row_point(row)
        if not point:
            continue
        got_id = str(point.get("macro_id") or "")
        if got_id and got_id != macro_id:
            log.info("bond cn id mismatch term=%s expect=%s got=%s", term, macro_id, got_id)
        return {
            "term": term,
            "value": point["value"],
            "date": point["date"],
            "macro_id": got_id or macro_id,
            "source": SRC_CN,
        }
    return None


async def _cn_hist(query_name: str, n_days: int, max_pages: int = 8) -> list[dict[str, Any]]:
    """问财「近N个交易日 每天」。limit 上限 50，必要时翻页。"""
    q = f"{query_name} 近{int(n_days)}个交易日 每天"
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    page = 1
    while page <= max_pages:
        payload = await _iwencai(q, page=page, limit=50)
        rows = _iwencai_rows(payload)
        if not rows:
            break
        for row in rows:
            point = _row_point(row)
            if not point or point["date"] in seen:
                continue
            seen.add(point["date"])
            out.append({"date": point["date"], "value": point["value"]})
        if not payload.get("has_more"):
            break
        page += 1
    out.sort(key=lambda x: x["date"])
    return out


def _pick_latest_items(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    return [it for it in items if isinstance(it, dict)]


def _newest_row(rows: list[dict[str, Any]], date_key: str = "date") -> dict[str, Any] | None:
    if not rows:
        return None
    dated = [( _norm_date(r.get(date_key)) or "", r) for r in rows]
    dated.sort(key=lambda x: x[0], reverse=True)
    return dated[0][1] if dated[0][0] else rows[0]


async def _us_tycr_range(start: str, end: str, limit: int = 400) -> list[dict[str, Any]]:
    payload = await _safe_get(
        "/api/v1/tushare/rate/us-tycr",
        {"start_date": start, "end_date": end, "limit": limit},
    )
    return _pick_latest_items(payload)


async def _us_trycr_latest() -> dict[str, Any] | None:
    payload = await _safe_get(
        "/api/v1/tushare/rate/us-trycr",
        {"start_date": _back(21), "end_date": _today(), "limit": 10},
    )
    return _newest_row(_pick_latest_items(payload))


async def _shibor_latest() -> dict[str, Any] | None:
    payload = await _safe_get(
        "/api/v1/tushare/rate/shibor",
        {"start_date": _back(14), "end_date": _today(), "limit": 10},
    )
    return _newest_row(_pick_latest_items(payload))


async def _lpr_latest() -> dict[str, Any] | None:
    payload = await _safe_get(
        "/api/v1/tushare/rate/lpr",
        {"start_date": _back(120), "end_date": _today(), "limit": 10},
    )
    return _newest_row(_pick_latest_items(payload))


async def _fut_one(label: str, ts_code: str) -> dict[str, Any] | None:
    mapping = await _safe_get(
        "/api/v1/tushare/fut/mapping",
        {"ts_code": ts_code, "limit": 8},
    )
    rows = _pick_latest_items(mapping)
    today = _today()
    chosen = None
    for row in rows:
        td = _norm_date(row.get("trade_date"))
        code = row.get("mapping_ts_code")
        if not code:
            continue
        if td and td <= today:
            chosen = row
            break
    if chosen is None:
        chosen = rows[0] if rows else None
    main_code = (chosen or {}).get("mapping_ts_code")
    if not main_code:
        return None
    daily = await _safe_get(
        "/api/v1/tushare/fut/daily",
        {
            "ts_code": main_code,
            "start_date": _back(14),
            "end_date": today,
            "limit": 5,
        },
    )
    bar = _newest_row(_pick_latest_items(daily), date_key="trade_date")
    if not bar:
        return {
            "code": label,
            "ts_code": main_code,
            "close": None,
            "change": None,
            "pct": None,
            "trade_date": _norm_date((chosen or {}).get("trade_date")),
            "source": SRC_FUT,
        }
    close = _as_float(bar.get("close"))
    pre = _as_float(bar.get("pre_close"))
    chg = _as_float(bar.get("change1"))
    if chg is None and close is not None and pre is not None:
        chg = close - pre
    pct = None
    if chg is not None and pre:
        pct = round(chg / pre * 100.0, 4)
    return {
        "code": label,
        "ts_code": main_code,
        "close": close,
        "change": chg,
        "pct": pct,
        "trade_date": _norm_date(bar.get("trade_date")),
        "source": SRC_FUT,
    }


def _quote_ok(
    symbol: str,
    price: Any,
    change_pct: Any,
    source: str,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "price": price,
        "change_pct": _as_float(change_pct),
        "source": source,
        "available": True,
        **extra,
    }


def _quote_miss(symbol: str) -> dict[str, Any]:
    return {"symbol": symbol, "available": False}


def _quote_from_cache_row(symbol: str, row: dict[str, Any]) -> dict[str, Any]:
    """DB 兜底：source 标 db_cache:原source，note 带 fetched_at，不伪装新鲜。"""
    src = str(row.get("source") or "unknown")
    fetched = str(row.get("fetched_at") or "")
    return {
        "symbol": symbol,
        "price": row.get("price"),
        "change_pct": row.get("change_pct"),
        "source": f"db_cache:{src}",
        "available": True,
        "note": f"DB缓存 {fetched}".strip(),
    }


def _tencent_item(raw: Any, tencent_sym: str) -> dict[str, Any] | None:
    items = (raw or {}).get("items") or []
    it = None
    if isinstance(items, dict):
        it = items.get(tencent_sym)
    elif isinstance(items, list):
        for cand in items:
            if isinstance(cand, dict) and str(cand.get("symbol") or "") == tencent_sym:
                it = cand
                break
        if it is None and items and isinstance(items[0], dict):
            it = items[0]
    if not isinstance(it, dict):
        return None
    price = _as_float(it.get("last") or it.get("price"))
    if price is None or price <= 0:
        return None
    return {
        "price": price,
        "change_pct": _as_float(it.get("change_percent") or it.get("change_pct")),
    }


async def _yf_quote_once(symbol: str, market: str = "US") -> dict[str, Any] | None:
    """单次 web/quote。超时/失败返回 None，不做 HYG/LQD 重试（后面有腾讯/DB）。"""
    try:
        payload = await asyncio.wait_for(
            fetch_json("/api/v1/web/quote", {"symbol": symbol, "market": market}),
            timeout=YF_ITEM_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("bond yf quote fail %s: %s", symbol, exc)
        return None
    if not isinstance(payload, dict) or payload.get("success") is False:
        return None
    price = _as_float(payload.get("price"))
    if price is None or price <= 0:
        return None
    return {
        "symbol": symbol,
        "price": price,
        "change_abs": _as_float(payload.get("change_abs")),
        "change_pct": _as_float(payload.get("change_pct")),
        "source": payload.get("source") or "yahoo",
        "stale": bool(payload.get("_stale")),
        "available": True,
    }


async def _web_quote(symbol: str, market: str = "US") -> dict[str, Any] | None:
    """兼容旧调用：单次 yahoo；HYG/LQD 失败再延迟 2s 重试一次。"""
    out = await _yf_quote_once(symbol, market)
    if out is None and symbol in ETF_QUOTE_RETRY:
        await asyncio.sleep(2.0)
        out = await _yf_quote_once(symbol, market)
    return out


async def _fetch_tencent_us(symbol: str) -> dict[str, Any] | None:
    tencent_sym = "us" + symbol
    try:
        raw = await asyncio.wait_for(
            fetch_json("/api/v1/realtime/quotes", {"symbols": tencent_sym}),
            timeout=TC_ITEM_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("bond tencent etf fail %s: %s", symbol, exc)
        return None
    got = _tencent_item(raw, tencent_sym)
    if not got:
        return None
    return _quote_ok(symbol, got["price"], got["change_pct"], "tencent")


async def _fetch_tencent_usdcny() -> dict[str, Any] | None:
    try:
        raw = await asyncio.wait_for(
            fetch_json("/api/v1/realtime/quotes", {"symbols": "whUSDCNY"}),
            timeout=TC_ITEM_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("bond tencent usdcny fail: %s", exc)
        return None
    got = _tencent_item(raw, "whUSDCNY")
    if not got:
        return None
    return _quote_ok("USDCNY", got["price"], got["change_pct"], "tencent")


def _tencent_items_by_symbol(raw: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    items = (raw or {}).get("items") or []
    if isinstance(items, dict):
        seq = items.values()
    elif isinstance(items, list):
        seq = items
    else:
        return out
    for cand in seq:
        if not isinstance(cand, dict):
            continue
        sym = str(cand.get("symbol") or "")
        if not sym:
            continue
        last = _as_float(cand.get("last") or cand.get("price"))
        if last is None or last <= 0:
            continue
        out[sym] = {
            "code": sym,
            "name": str(cand.get("name") or ""),
            "last": last,
            "change_pct": _as_float(cand.get("change_percent") or cand.get("change_pct")),
            "source": "tencent",
        }
    return out


async def _fetch_tencent_batch(symbols: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    try:
        raw = await asyncio.wait_for(
            fetch_json("/api/v1/realtime/quotes", {"symbols": ",".join(symbols)}),
            timeout=TC_ITEM_TIMEOUT + 2.0,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("bond tencent batch fail: %s", exc)
        return {}
    return _tencent_items_by_symbol(raw)


def _bond_etf_row(code: str, fallback_name: str, got: dict[str, Any] | None) -> dict[str, Any]:
    if got and got.get("last") is not None:
        return {
            "code": code,
            "name": got.get("name") or fallback_name,
            "last": got["last"],
            "change_pct": got.get("change_pct"),
            "source": "tencent",
            "available": True,
        }
    return {
        "code": code,
        "name": fallback_name,
        "last": None,
        "change_pct": None,
        "available": False,
        "note": "腾讯未返回，不伪造",
    }


def _repo_row(code: str, fallback_name: str, got: dict[str, Any] | None) -> dict[str, Any]:
    if got and got.get("last") is not None:
        return {
            "code": code,
            "name": got.get("name") or fallback_name,
            "last": got["last"],
            "source": "tencent",
            "available": True,
        }
    return {
        "code": code,
        "name": fallback_name,
        "last": None,
        "available": False,
        "note": "腾讯未返回，不伪造",
    }


def _merge_intraday_fields(data: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """把 60s 盘中字段写进 overview（不改日频曲线/TIPS/LPR）。"""
    out = dict(data)
    items = dict(out.get("items") or {})
    items["bond_etf"] = list(overlay.get("bond_etf") or [])
    items["repo_interday"] = list(overlay.get("repo_interday") or [])
    tlt = overlay.get("tlt")
    if isinstance(tlt, dict) and tlt.get("price") is not None:
        etfs = []
        replaced = False
        for row in items.get("etf") or []:
            if isinstance(row, dict) and str(row.get("symbol") or "").startswith("TLT"):
                etfs.append(tlt)
                replaced = True
            else:
                etfs.append(row)
        if not replaced:
            etfs.insert(0, tlt)
        items["etf"] = etfs
    usdcny = overlay.get("usdcny")
    if isinstance(usdcny, dict) and usdcny.get("price") is not None:
        fx = dict(items.get("fx") or {})
        fx["usdcny"] = usdcny
        items["fx"] = fx
    out["items"] = items
    notes = list(out.get("notes") or [])
    for note in overlay.get("notes") or []:
        if note and note not in notes:
            notes.append(note)
    out["notes"] = notes
    sources = dict(out.get("sources") or {})
    sources["intraday"] = "tencent 60s overlay"
    out["sources"] = sources
    return out


async def _build_intraday_overlay() -> dict[str, Any]:
    hit = _cache_get("overview:intraday")
    if isinstance(hit, dict):
        return hit
    quotes = await _fetch_tencent_batch(INTRADAY_TC_SYMBOLS)
    notes: list[str] = []
    bond_etf = [_bond_etf_row(code, name, quotes.get(code)) for code, name in BOND_CN_ETF]
    repo = [_repo_row(code, name, quotes.get(code)) for code, name in REPO_INTRADAY]
    if not any(row.get("available") for row in bond_etf):
        notes.append("A股债券 ETF 腾讯未返回")
    if not any(row.get("available") for row in repo):
        notes.append("交易所回购腾讯未返回")

    tlt: dict[str, Any] | None = None
    us_tlt = quotes.get("usTLT")
    if us_tlt and us_tlt.get("last") is not None:
        tlt = _quote_ok("TLT", us_tlt["last"], us_tlt.get("change_pct"), "tencent")
        await cache_quote("TLT", tlt["price"], tlt.get("change_pct"), "tencent")
    else:
        yf = await _yf_quote_once("TLT")
        if yf and yf.get("price") is not None:
            src = str(yf.get("source") or "yahoo")
            await cache_quote("TLT", yf["price"], yf.get("change_pct"), src)
            tlt = yf
        else:
            cached = await read_quote_cache("TLT")
            if cached and cached.get("price"):
                tlt = _quote_from_cache_row("TLT", cached)
            else:
                notes.append("TLT 腾讯/yahoo/DB 均未拿到")

    usdcny: dict[str, Any] | None = None
    wh = quotes.get("whUSDCNY")
    if wh and wh.get("last") is not None:
        usdcny = _quote_ok("USDCNY", wh["last"], wh.get("change_pct"), "tencent")
        await cache_quote("USDCNY", usdcny["price"], usdcny.get("change_pct"), "tencent", currency="CNY")
    else:
        yf = await _yf_quote_once("USDCNY=X", "US")
        if yf and yf.get("price") is not None:
            src = str(yf.get("source") or "yahoo")
            await cache_quote("USDCNY", yf["price"], yf.get("change_pct"), src, currency="CNY")
            usdcny = _quote_ok("USDCNY", yf["price"], yf.get("change_pct"), src)
        else:
            cached = await read_quote_cache("USDCNY")
            if cached and cached.get("price"):
                usdcny = _quote_from_cache_row("USDCNY", cached)
            else:
                notes.append("USDCNY 腾讯/yahoo/DB 均未拿到")

    overlay = {
        "bond_etf": bond_etf,
        "repo_interday": repo,
        "tlt": tlt,
        "usdcny": usdcny,
        "notes": notes,
    }
    _cache_put("overview:intraday", overlay, TTL_INTRADAY)
    return overlay


async def _overlay_intraday(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return data
    try:
        overlay = await _build_intraday_overlay()
        return _merge_intraday_fields(data, overlay)
    except Exception as exc:  # noqa: BLE001
        log.warning("bond overview intraday overlay fail: %s", exc)
        return data


async def _fetch_gold_extra() -> Any:
    try:
        return await asyncio.wait_for(
            fetch_json("/api/v1/composite/gold-market-extra"),
            timeout=GOLD_EXTRA_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("bond gold-extra fail: %s", exc)
        return None


async def _etf_quote(symbol: str) -> dict[str, Any]:
    """ETF 降级：TLT 腾讯 usTLT → yahoo → DB；其余 yahoo → 腾讯 → DB。"""
    try:
        if symbol == "TLT":
            tc = await _fetch_tencent_us(symbol)
            if tc:
                await cache_quote(symbol, tc["price"], tc.get("change_pct"), "tencent")
                return tc
        async with _YF_BOND_SEM:
            yf = await _yf_quote_once(symbol)
        if yf and yf.get("price") is not None:
            src = str(yf.get("source") or "yahoo")
            await cache_quote(symbol, yf["price"], yf.get("change_pct"), src)
            return yf
        if symbol != "TLT":
            tc = await _fetch_tencent_us(symbol)
            if tc:
                await cache_quote(symbol, tc["price"], tc.get("change_pct"), "tencent")
                return tc
        cached = await read_quote_cache(symbol)
        if cached and cached.get("price"):
            return _quote_from_cache_row(symbol, cached)
    except Exception as exc:  # noqa: BLE001
        log.warning("bond etf quote fail %s: %s", symbol, exc)
        try:
            cached = await read_quote_cache(symbol)
            if cached and cached.get("price"):
                return _quote_from_cache_row(symbol, cached)
        except Exception:  # noqa: BLE001
            pass
    return _quote_miss(symbol)


def _dxy_from_gold_extra(extra: Any) -> dict[str, Any] | None:
    if not isinstance(extra, dict):
        return None
    raw = extra.get("dxy")
    if not isinstance(raw, dict) or not raw.get("available"):
        return None
    price = _as_float(raw.get("value") if raw.get("value") is not None else raw.get("price"))
    if price is None or price <= 0:
        return None
    return _quote_ok(
        "DXY",
        price,
        raw.get("change_pct"),
        "gold-extra",
        date=_norm_date(raw.get("trade_date")),
    )


async def _fx_block() -> dict[str, Any]:
    """DXY: yahoo → gold-extra → DB；USDCNY: 腾讯 whUSDCNY → yahoo → DB。不互相阻塞。"""
    dxy_web, usdcny_tc, extra = await asyncio.gather(
        _yf_quote_once("DX-Y.NYB", "US"),
        _fetch_tencent_usdcny(),
        _fetch_gold_extra(),
    )

    dxy: dict[str, Any]
    if dxy_web and dxy_web.get("price") is not None:
        src = str(dxy_web.get("source") or "yahoo")
        await cache_quote("DXY", dxy_web["price"], dxy_web.get("change_pct"), src)
        dxy = _quote_ok(
            "DXY",
            dxy_web["price"],
            dxy_web.get("change_pct"),
            src,
            stale=dxy_web.get("stale"),
        )
    else:
        extra_dxy = _dxy_from_gold_extra(extra)
        if extra_dxy:
            await cache_quote("DXY", extra_dxy["price"], extra_dxy.get("change_pct"), "gold-extra")
            dxy = extra_dxy
        else:
            cached = await read_quote_cache("DXY")
            if cached and cached.get("price"):
                dxy = _quote_from_cache_row("DXY", cached)
            else:
                dxy = _quote_miss("DXY")

    fx_usdcny: dict[str, Any]
    if usdcny_tc and usdcny_tc.get("price") is not None:
        await cache_quote(
            "USDCNY", usdcny_tc["price"], usdcny_tc.get("change_pct"), "tencent", currency="CNY"
        )
        fx_usdcny = usdcny_tc
    else:
        usdcny_web = await _yf_quote_once("USDCNY=X", "US")
        if usdcny_web and usdcny_web.get("price") is not None:
            src = str(usdcny_web.get("source") or "yahoo")
            await cache_quote(
                "USDCNY", usdcny_web["price"], usdcny_web.get("change_pct"), src, currency="CNY"
            )
            fx_usdcny = _quote_ok("USDCNY", usdcny_web["price"], usdcny_web.get("change_pct"), src)
        else:
            cached = await read_quote_cache("USDCNY")
            if cached and cached.get("price"):
                fx_usdcny = _quote_from_cache_row("USDCNY", cached)
            else:
                fx_usdcny = _quote_miss("USDCNY")

    return {
        "dxy": dxy,
        "usdcny": fx_usdcny,
        "source": SRC_FX,
        "note": "DXY: yahoo→gold-extra→DB；USDCNY: 腾讯 whUSDCNY→yahoo→DB",
    }


def _funding_point(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    for row in _iwencai_rows(payload):
        point = _row_point(row)
        if point:
            return point
    return None


_SNAP_CN_COLS = (
    ("1Y", "cn_1y", "M005959894"),
    ("2Y", "cn_2y", "L001618718"),
    ("5Y", "cn_5y", "L001618546"),
    ("10Y", "cn_10y", "M005959895"),
    ("30Y", "cn_30y", "L001620157"),
)


def _snap_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        value = float(value)
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n:
        return None
    return n


def _snap_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    s = str(value).strip()
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def _snapshot_db_latest() -> dict[str, Any] | None:
    """读 bond_daily_snapshot 最新一行的 funding（dr007/政策）。不再读 cn_*。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT trade_date, dr007, policy_rate, drift_bp, collected_at, `source` "
                "FROM bond_daily_snapshot ORDER BY trade_date DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond snapshot db read fail err=%s", exc)
        return None
    if not row:
        return None
    data = dict(row) if not isinstance(row, dict) else row
    trade_iso = _snap_iso(data.get("trade_date"))
    if not trade_iso:
        return None
    trade_ymd = trade_iso.replace("-", "")
    note = f"库，{trade_iso}"
    dr007_v = _snap_float(data.get("dr007"))
    policy_v = _snap_float(data.get("policy_rate"))
    funding = {
        "dr007_latest": {"date": trade_ymd, "value": dr007_v} if dr007_v is not None else None,
        "dr007_hist": None,
        "policy_rate": (
            {"date": trade_ymd, "value": policy_v, "name": "七日逆回购利率"}
            if policy_v is not None
            else None
        ),
        "drift_bp": _snap_float(data.get("drift_bp")),
        "note": note,
    }
    has_funding = bool(funding["dr007_latest"] or funding["policy_rate"])
    if not has_funding:
        return None
    return {
        "trade_date": trade_iso,
        "funding": funding,
        "note": note,
    }


_CURVE_US_DB = (
    ("m1", "us_m1"),
    ("m3", "us_m3"),
    ("m6", "us_m6"),
    ("y1", "us_y1"),
    ("y2", "us_y2"),
    ("y3", "us_y3"),
    ("y5", "us_y5"),
    ("y7", "us_y7"),
    ("y10", "us_y10"),
    ("y20", "us_y20"),
    ("y30", "us_y30"),
)


def _curve_row_as_cn(data: dict[str, Any], trade_ymd: str, note: str) -> list[dict[str, Any]]:
    cn_curve: list[dict[str, Any]] = []
    src = str(data.get("source") or "").strip() or SRC_CN
    for term, col, mid in _SNAP_CN_COLS:
        val = _snap_float(data.get(col))
        if val is None:
            continue
        cn_curve.append(
            {
                "term": term,
                "value": val,
                "date": trade_ymd,
                "macro_id": mid,
                "source": src,
                "note": note,
            }
        )
    return cn_curve


def _curve_row_as_us(data: dict[str, Any], trade_ymd: str, note: str) -> dict[str, Any] | None:
    us_tycr: dict[str, Any] = {
        "date": trade_ymd,
        "source": SRC_US,
        "note": note,
    }
    filled = 0
    for api, col in _CURVE_US_DB:
        val = _snap_float(data.get(col))
        us_tycr[api] = val
        if val is not None:
            filled += 1
    if filled == 0:
        return None
    return us_tycr


_CURVE_SELECT_SQL = (
    "SELECT trade_date, cn_1y, cn_2y, cn_5y, cn_10y, cn_30y, "
    "us_m1, us_m3, us_m6, us_y1, us_y2, us_y3, us_y5, us_y7, "
    "us_y10, us_y20, us_y30, us_tips_10y, collected_at, `source` "
    "FROM bond_curve_daily "
)


def _now_naive() -> datetime:
    return datetime.now(BJ_TZ).replace(tzinfo=None)


def _db_age_days(trade_iso: str | None) -> int | None:
    iso = _snap_iso(trade_iso)
    if not iso:
        return None
    try:
        d = datetime.strptime(iso, "%Y-%m-%d").date()
    except ValueError:
        return None
    return (datetime.now(BJ_TZ).date() - d).days


def _db_is_fresh(trade_iso: str | None, max_age: int = DB_FRESH_DAYS) -> bool:
    """库最新交易日距今 < max_age 个自然日则视为新鲜。"""
    age = _db_age_days(trade_iso)
    return age is not None and age < max_age


def _curve_row_pack(row: Any) -> dict[str, Any] | None:
    if not row:
        return None
    data = dict(row) if not isinstance(row, dict) else row
    trade_iso = _snap_iso(data.get("trade_date"))
    if not trade_iso:
        return None
    trade_ymd = trade_iso.replace("-", "")
    note = f"库，{trade_iso}"
    cn_curve = _curve_row_as_cn(data, trade_ymd, note)
    us_tycr = _curve_row_as_us(data, trade_ymd, note)
    if not cn_curve and us_tycr is None:
        return None
    return {
        "trade_date": trade_iso,
        "cn_curve": cn_curve,
        "us_tycr": us_tycr,
        "us_tips_10y": _snap_float(data.get("us_tips_10y")),
        "note": note,
    }


def _curve_db_fetchone(sql: str, args: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            row = conn.execute(sql, args).fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond curve db fetch fail err=%s", exc)
        return None
    return _curve_row_pack(row)


def _curve_db_latest() -> dict[str, Any] | None:
    """读 bond_curve_daily 最新行 → {cn_curve, us_tycr} 同构。"""
    return _curve_db_fetchone(_CURVE_SELECT_SQL + "ORDER BY trade_date DESC LIMIT 1")


def _curve_db_latest_cn_official() -> dict[str, Any] | None:
    """到期口径：source 含「中债官网」且 cn_* 有值的最新行。"""
    return _curve_db_fetchone(
        _CURVE_SELECT_SQL
        + "WHERE cn_10y IS NOT NULL AND `source` LIKE %s "
        + "ORDER BY trade_date DESC LIMIT 1",
        ("%中债官网%",),
    )


def _curve_db_latest_us() -> dict[str, Any] | None:
    """us_* 有值的最新行。"""
    return _curve_db_fetchone(
        _CURVE_SELECT_SQL + "WHERE us_y10 IS NOT NULL ORDER BY trade_date DESC LIMIT 1"
    )


def _curve_db_on_date(trade_iso: str | None) -> dict[str, Any] | None:
    iso = _snap_iso(trade_iso)
    if not iso:
        return None
    return _curve_db_fetchone(_CURVE_SELECT_SQL + "WHERE trade_date=%s LIMIT 1", (iso,))


def _gov_points_on_date(trade_iso: str | None) -> list[dict[str, Any]]:
    pack = _curve_db_on_date(trade_iso)
    if not pack:
        return []
    return [
        {"term": p["term"], "value": p["value"], "date": p.get("date")}
        for p in (pack.get("cn_curve") or [])
    ]


def _credit_db_pack(curve: str) -> dict[str, Any] | None:
    """bond_curve_credit 该品种最新交易日全期限 + 同日国债。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            head = conn.execute(
                "SELECT MAX(trade_date) AS trade_date FROM bond_curve_credit "
                "WHERE curve_type=%s",
                (curve,),
            ).fetchone()
            if not head:
                return None
            iso = _snap_iso((head if isinstance(head, dict) else dict(head)).get("trade_date"))
            if not iso:
                return None
            rows = conn.execute(
                "SELECT term, yield_val, `source` FROM bond_curve_credit "
                "WHERE curve_type=%s AND trade_date=%s ORDER BY term",
                (curve, iso),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond credit db latest fail curve=%s err=%s", curve, exc)
        return None
    credit_points: list[dict[str, Any]] = []
    ymd = iso.replace("-", "")
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        term = _snap_float(data.get("term"))
        val = _snap_float(data.get("yield_val"))
        if term is None or val is None:
            continue
        credit_points.append(
            {
                "term": _term_label(float(term)),
                "value": float(val),
                "date": ymd,
                "source": str(data.get("source") or SRC_CN_CB),
            }
        )
    if not credit_points:
        return None
    return {
        "trade_date": iso,
        "credit_points": credit_points,
        "gov_points": _gov_points_on_date(iso),
        "note": f"库，{iso}",
    }


def _db_write(sql: str, args: tuple[Any, ...]) -> bool:
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            conn.execute(sql, args)
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond db write fail err=%s", exc)
        return False


def _persist_cn_curve_points(points: list[dict[str, Any]]) -> None:
    """官网/现查中债点写入 bond_curve_daily（只补 cn_*，不覆盖 us_*）。"""
    col_map = {"1Y": "cn_1y", "2Y": "cn_2y", "5Y": "cn_5y", "10Y": "cn_10y", "30Y": "cn_30y"}
    vals: dict[str, float] = {}
    trade = None
    src = SRC_CN_CB
    for point in points or []:
        col = col_map.get(str(point.get("term") or ""))
        val = _as_float(point.get("value"))
        if not col or val is None:
            continue
        vals[col] = float(val)
        trade = trade or _snap_iso(point.get("date"))
        src = str(point.get("source") or src)[:64] or SRC_CN_CB
    if not vals or not trade:
        return
    cols = ["trade_date", *vals.keys(), "source", "collected_at"]
    placeholders = ", ".join(["%s"] * len(cols))
    col_sql = ", ".join(f"`{c}`" for c in cols)
    updates = [
        f"`{c}`=COALESCE(VALUES(`{c}`), `{c}`)"
        for c in vals
    ]
    updates.append("`source`=VALUES(`source`)")
    updates.append("`collected_at`=VALUES(`collected_at`)")
    args = (trade, *vals.values(), src, _now_naive())
    _db_write(
        f"INSERT INTO bond_curve_daily ({col_sql}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {', '.join(updates)}",
        args,
    )


def _persist_us_tycr_row(row: dict[str, Any] | None) -> None:
    if not row:
        return
    trade = _snap_iso(row.get("date"))
    if not trade:
        return
    vals: dict[str, float] = {}
    for api, col in _CURVE_US_DB:
        val = _as_float(row.get(api))
        if val is not None:
            vals[col] = float(val)
    if not vals:
        return
    cols = ["trade_date", *vals.keys(), "source", "collected_at"]
    placeholders = ", ".join(["%s"] * len(cols))
    col_sql = ", ".join(f"`{c}`" for c in cols)
    updates = [f"`{c}`=COALESCE(VALUES(`{c}`), `{c}`)" for c in vals]
    updates.append("`collected_at`=VALUES(`collected_at`)")
    args = (trade, *vals.values(), SRC_US, _now_naive())
    _db_write(
        f"INSERT INTO bond_curve_daily ({col_sql}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {', '.join(updates)}",
        args,
    )


def _persist_credit_points(curve: str, points: list[dict[str, Any]], asof: str | None) -> None:
    iso = _snap_iso(asof)
    if not iso:
        for point in points or []:
            iso = _snap_iso(point.get("date"))
            if iso:
                break
    if not iso or not points:
        return
    now = _now_naive()
    try:
        from core.db import get_connection

        conn = get_connection()
        n = 0
        try:
            for point in points:
                raw = point.get("term")
                if isinstance(raw, str):
                    term = _as_float(raw.replace("Y", "").replace("y", "").replace("年", ""))
                else:
                    term = _as_float(raw)
                val = _as_float(point.get("value"))
                if term is None or val is None:
                    continue
                conn.execute(
                    "INSERT INTO bond_curve_credit "
                    "(`trade_date`, `curve_type`, `term`, `yield_val`, `source`, `collected_at`) "
                    "VALUES (%s, %s, %s, %s, %s, %s) "
                    "ON DUPLICATE KEY UPDATE "
                    "`yield_val`=VALUES(`yield_val`), "
                    "`source`=VALUES(`source`), "
                    "`collected_at`=VALUES(`collected_at`)",
                    (iso, curve, float(term), float(val), SRC_CN_CB[:32], now),
                )
                n += 1
            if n:
                conn.commit()
            else:
                conn.rollback()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond credit persist fail curve=%s err=%s", curve, exc)


def _persist_macro_item(item: dict[str, Any]) -> None:
    key = str(item.get("key") or "").strip()
    val = _as_float(item.get("value"))
    iso = _snap_iso(item.get("date"))
    if not key or val is None or not iso:
        return
    unit = str(item.get("unit") or "")[:8]
    _db_write(
        "INSERT INTO bond_macro_daily "
        "(`trade_date`, `indicator`, `value`, `unit`, `source`, `collected_at`) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE "
        "`value`=COALESCE(VALUES(`value`), `value`), "
        "`unit`=VALUES(`unit`), "
        "`source`=VALUES(`source`), "
        "`collected_at`=VALUES(`collected_at`)",
        (iso, key[:32], float(val), unit, "问财", _now_naive()),
    )


def _curve_db_rows(start_ymd: str | None = None, limit: int = 1200) -> list[dict[str, Any]]:
    """读 bond_curve_daily 历史行；失败返回空，不抛。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            if start_ymd:
                iso = _snap_iso(start_ymd) or start_ymd
                rows = conn.execute(
                    "SELECT trade_date, cn_1y, cn_2y, cn_5y, cn_10y, cn_30y, "
                    "us_m1, us_m3, us_m6, us_y1, us_y2, us_y3, us_y5, us_y7, "
                    "us_y10, us_y20, us_y30, us_tips_10y "
                    "FROM bond_curve_daily WHERE trade_date >= %s "
                    "ORDER BY trade_date ASC LIMIT %s",
                    (iso, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT trade_date, cn_1y, cn_2y, cn_5y, cn_10y, cn_30y, "
                    "us_m1, us_m3, us_m6, us_y1, us_y2, us_y3, us_y5, us_y7, "
                    "us_y10, us_y20, us_y30, us_tips_10y "
                    "FROM bond_curve_daily ORDER BY trade_date ASC LIMIT %s",
                    (int(limit),),
                ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond curve db hist fail err=%s", exc)
        return []
    out: list[dict[str, Any]] = []
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        iso = _snap_iso(data.get("trade_date"))
        if not iso:
            continue
        item = dict(data)
        item["trade_date"] = iso
        item["date"] = iso.replace("-", "")
        out.append(item)
    return out


def _db_series(rows: list[dict[str, Any]], col: str) -> list[dict[str, Any]]:
    series: list[dict[str, Any]] = []
    for row in rows:
        d = _norm_date(row.get("date") or row.get("trade_date"))
        v = _snap_float(row.get(col))
        if d and v is not None:
            series.append({"date": d, "value": v})
    series.sort(key=lambda x: x["date"])
    return series


def _dr007_hist_from_snapshot(n: int = 30) -> list[dict[str, Any]] | None:
    """读 bond_daily_snapshot.dr007 最近 n 行，填资金面迷你图。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT trade_date, dr007 FROM bond_daily_snapshot "
                "WHERE dr007 IS NOT NULL ORDER BY trade_date DESC LIMIT %s",
                (int(n),),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond dr007 hist db fail err=%s", exc)
        return None
    hist: list[dict[str, Any]] = []
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        d = _norm_date(data.get("trade_date"))
        v = _snap_float(data.get("dr007"))
        if d and v is not None:
            hist.append({"date": d, "value": v})
    hist.sort(key=lambda x: x["date"], reverse=True)
    return hist or None


async def _funding_block() -> dict[str, Any]:
    """问财 DR007 + 7 天逆回购；单项失败置 null，不伪造；异常不拖垮 overview。"""
    empty = {
        "dr007_latest": None,
        "dr007_hist": None,
        "policy_rate": None,
        "drift_bp": None,
        "note": SRC_FUNDING_IWC,
    }
    try:
        latest_p, hist_p, policy_p = await asyncio.gather(
            _iwencai(Q_DR007_LATEST, page=1, limit=5),
            _iwencai(Q_DR007_HIST, page=1, limit=10),
            _iwencai(Q_POLICY_7D, page=1, limit=5),
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("bond funding gather fail err=%s", exc)
        return empty

    try:
        latest_pt = _funding_point(latest_p)
        dr007_latest = None
        if latest_pt:
            got_id = str(latest_pt.get("macro_id") or "")
            if got_id and got_id != DR007_MACRO_ID:
                log.info("bond dr007 id mismatch expect=%s got=%s", DR007_MACRO_ID, got_id)
            dr007_latest = {"date": latest_pt["date"], "value": latest_pt["value"]}

        hist: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in _iwencai_rows(hist_p):
            point = _row_point(row)
            if not point or point["date"] in seen:
                continue
            seen.add(point["date"])
            hist.append({"date": point["date"], "value": point["value"]})
        hist.sort(key=lambda x: x["date"], reverse=True)
        hist = hist[:10]
        dr007_hist = hist if hist else None

        policy_pt = _funding_point(policy_p)
        policy_rate = None
        if policy_pt:
            policy_rate = {
                "date": policy_pt["date"],
                "value": policy_pt["value"],
                "name": policy_pt.get("name") or "七日逆回购利率",
            }

        drift_bp = None
        if (
            dr007_latest
            and policy_rate
            and dr007_latest.get("value") is not None
            and policy_rate.get("value") is not None
        ):
            drift_bp = round((float(dr007_latest["value"]) - float(policy_rate["value"])) * 100.0, 1)

        return {
            "dr007_latest": dr007_latest,
            "dr007_hist": dr007_hist,
            "policy_rate": policy_rate,
            "drift_bp": drift_bp,
            "note": SRC_FUNDING_IWC,
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("bond funding parse fail err=%s", exc)
        return empty


async def _cn_curve_official() -> list[dict[str, Any]] | None:
    try:
        return await asyncio.to_thread(_cn_points_from_chinabond)
    except Exception as exc:  # noqa: BLE001
        log.warning("chinabond gov fail err=%s", exc)
        return None


async def _build_overview() -> dict[str, Any]:
    notes: list[str] = []
    data_degraded = False
    (
        cb_curve,
        cn_10y_hist,
        us_rows,
        us_tips,
        shibor,
        lpr,
        fut_items,
        etf_items,
        fx,
        funding,
    ) = await asyncio.gather(
        _cn_curve_official(),
        _cn_hist("国债收益率:10年", 30, max_pages=1),
        _us_tycr_range(_back(21), _today(), 15),
        _us_trycr_latest(),
        _shibor_latest(),
        _lpr_latest(),
        asyncio.gather(*[_fut_one(lbl, code) for lbl, code in FUT_MAP]),
        asyncio.gather(*[_etf_quote(sym) for sym in ETF_SYMBOLS]),
        _fx_block(),
        _funding_block(),
    )

    cn_from_cb = bool(cb_curve)
    cn_curve = list(cb_curve or [])
    if not cn_curve:
        notes.append("中债官网失败，回落问财")
        cn_points = await asyncio.gather(
            *[_cn_latest(term, q, mid) for term, q, mid in CN_TERMS]
        )
        cn_curve = [p for p in cn_points if p]
    funding_degraded = not (
        (isinstance(funding, dict) and (funding.get("dr007_latest") or funding.get("policy_rate")))
    )
    if len(cn_curve) == 0:
        db = _curve_db_latest()
        if db and db.get("cn_curve"):
            cn_curve = list(db["cn_curve"])
            notes.append(db.get("note") or f"库，{db.get('trade_date')}")
            src = str((db.get("cn_curve") or [{}])[0].get("source") or SRC_CN_CB)
            cn_from_cb = SRC_CN_CB in src
    if funding_degraded:
        snap = _snapshot_db_latest()
        if snap and isinstance(snap.get("funding"), dict):
            funding = snap["funding"]
            notes.append(snap.get("note") or f"库，{snap.get('trade_date')}")
            funding_degraded = not (
                funding.get("dr007_latest") or funding.get("policy_rate")
            )
    if len(cn_curve) < 5:
        notes.append(f"中债曲线仅拿到 {len(cn_curve)}/5 个期限")
        if len(cn_curve) == 0 and funding_degraded:
            data_degraded = True
    if len(cn_10y_hist) < 20:
        notes.append(f"中债10Y近30日序列仅 {len(cn_10y_hist)} 条（问财返回上限）")

    us_row = _newest_row(us_rows)
    us_tycr: dict[str, Any] | None = None
    if us_row:
        us_tycr = {
            "date": _norm_date(us_row.get("date")),
            "source": SRC_US,
            "note": "当日无数据属正常（T+1）",
        }
        for field in US_CURVE_FIELDS:
            us_tycr[field] = _as_float(us_row.get(field))

    us_trycr = None
    if us_tips:
        us_trycr = {
            "date": _norm_date(us_tips.get("date")),
            "y10": _as_float(us_tips.get("y10")),
            "y5": _as_float(us_tips.get("y5")),
            "y20": _as_float(us_tips.get("y20")),
            "y30": _as_float(us_tips.get("y30")),
            "source": SRC_US_TIPS,
        }

    shibor_out = None
    if shibor:
        shibor_out = {
            "date": _norm_date(shibor.get("date")),
            "on": _as_float(shibor.get("on")),
            "1w": _as_float(shibor.get("1w")),
            "1m": _as_float(shibor.get("1m")),
            "3m": _as_float(shibor.get("3m")),
            "source": SRC_SHIBOR,
        }

    lpr_out = None
    if lpr:
        lpr_out = {
            "date": _norm_date(lpr.get("date")),
            "1y": _as_float(lpr.get("1y")),
            "5y": _as_float(lpr.get("5y")),
            "source": SRC_LPR,
        }

    futures = [x for x in fut_items if x]
    etfs: list[dict[str, Any]] = []
    for sym, q in zip(ETF_SYMBOLS, etf_items):
        if isinstance(q, dict):
            etfs.append(q)
        else:
            etfs.append({"symbol": sym, "available": False})
    avail_etf = sum(1 for x in etfs if x.get("price") is not None)
    if avail_etf < len(ETF_SYMBOLS):
        notes.append(f"ETF 现价仅 {avail_etf}/{len(ETF_SYMBOLS)} 只（yahoo/腾讯/DB 均未取到）")
    if not isinstance(funding, dict):
        funding = {
            "dr007_latest": None,
            "dr007_hist": None,
            "policy_rate": None,
            "drift_bp": None,
            "note": SRC_FUNDING_IWC,
        }
    if not funding.get("dr007_hist"):
        snap_hist = _dr007_hist_from_snapshot(30)
        if snap_hist:
            funding["dr007_hist"] = snap_hist
            notes.append(f"dr007_hist 库 {len(snap_hist)} 点")
    # 问财空但库有 → 不算 degraded；库也空才降级回退 stale
    if len(cn_curve) == 0 and funding_degraded:
        data_degraded = True
    usdcny_blk = fx.get("usdcny") if isinstance(fx, dict) else None
    if not (isinstance(usdcny_blk, dict) and usdcny_blk.get("price") is not None):
        notes.append("USDCNY 腾讯/yahoo/DB 均未拿到")

    date_candidates = [p.get("date") for p in cn_curve if p.get("date")]
    if us_tycr and us_tycr.get("date"):
        date_candidates.append(us_tycr["date"])
    date_label = _fmt_date_label(max(date_candidates) if date_candidates else _today())

    return {
        "success": True,
        "as_of": datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "date_label": date_label,
        "items": {
            "cn_curve": cn_curve,
            "cn_10y_hist": cn_10y_hist,
            "us_tycr": us_tycr,
            "us_trycr": us_trycr,
            "shibor": shibor_out,
            "lpr": lpr_out,
            "futures": futures,
            "etf": etfs,
            "fx": fx,
            "funding": funding,
        },
        "sources": {
            "cn": SRC_CN_CB if cn_from_cb else SRC_CN,
            "us": SRC_US,
            "funding": f"{SRC_SHIBOR} / {SRC_LPR}",
            "futures": SRC_FUT,
            "etf": SRC_ETF,
            "fx": SRC_FX,
        },
        "notes": notes,
        "disclaimer": (
            "行情仅供参考。中债=中债官网到期收益率（失败回落问财即期，再读曲线表）；美债 Treasury T+1。"
        ),
        "_degraded": data_degraded,
    }


def _nearest_row(rows: list[dict[str, Any]], target: str, date_key: str = "date") -> dict[str, Any] | None:
    best = None
    best_abs = None
    tgt = datetime.strptime(target, "%Y%m%d")
    for row in rows:
        ds = _norm_date(row.get(date_key))
        if not ds:
            continue
        delta = abs((datetime.strptime(ds, "%Y%m%d") - tgt).days)
        if best_abs is None or delta < best_abs:
            best_abs = delta
            best = row
    if best is None or best_abs is None or best_abs > 10:
        return None
    return best


def _cn_compare_from_db(asof: str) -> tuple[list[dict[str, Any]], str | None]:
    """中债 1年/3年前对比：库内 cn_* 够长才算，不够如实标注（不假装回填）。"""
    rows = _curve_db_rows()
    cn_rows = [r for r in rows if _snap_float(r.get("cn_10y")) is not None]
    if len(cn_rows) < 250:
        return [], f"中债历史仅每日积累，库内 {len(cn_rows)} 行 < 250，1年/3年前对比置空"
    compare: list[dict[str, Any]] = []
    for label, back_td in (("1年前", 250), ("3年前", 750)):
        idx = -250 if back_td == 250 else -750
        if len(cn_rows) < abs(idx):
            continue
        row = cn_rows[idx]
        ymd = _norm_date(row.get("date") or row.get("trade_date"))
        note = f"库，{_snap_iso(row.get('trade_date')) or ymd}"
        pts = _curve_row_as_cn(row, ymd or asof, note)
        if pts:
            compare.append({
                "label": label,
                "points": [{"term": p["term"], "value": p["value"], "date": p.get("date")} for p in pts],
            })
    return compare, None


async def _build_curve_cn() -> dict[str, Any]:
    notes: list[str] = []
    src = SRC_CN_CB
    db = _curve_db_latest_cn_official()
    points: list[dict[str, Any]] = []
    if db and db.get("cn_curve") and _db_is_fresh(db.get("trade_date")):
        points = [
            {"term": p["term"], "value": p["value"], "date": p.get("date")}
            for p in db["cn_curve"]
        ]
        notes.append(db.get("note") or f"库，{db.get('trade_date')}")
        src = str((db.get("cn_curve") or [{}])[0].get("source") or SRC_CN_CB)
    else:
        if db and db.get("trade_date"):
            notes.append(f"库最新 {db.get('trade_date')} 超 {DB_FRESH_DAYS} 日，官网补缺")
        cb_points = await _cn_curve_official()
        points = [
            {"term": p["term"], "value": p["value"], "date": p.get("date")}
            for p in (cb_points or [])
        ]
        if points:
            notes.append(SRC_CN_CB)
            _persist_cn_curve_points(cb_points or [])
        if not points:
            notes.append("中债官网失败，回落问财")
            src = SRC_CN
            latest_list = await asyncio.gather(*[_cn_latest(t, q, mid) for t, q, mid in CN_TERMS])
            points = [
                {"term": p["term"], "value": p["value"], "date": p.get("date")}
                for p in latest_list if p
            ]
        if not points and db and db.get("cn_curve"):
            points = [
                {"term": p["term"], "value": p["value"], "date": p.get("date")}
                for p in db["cn_curve"]
            ]
            notes.append(db.get("note") or "库")
            src = str((db.get("cn_curve") or [{}])[0].get("source") or SRC_CN)
    hist_pack = await asyncio.gather(*[
        _cn_hist(q, 750, max_pages=6) for _t, q, _mid in CN_TERMS
    ])
    min_len = min((len(h) for h in hist_pack), default=0)
    compare: list[dict[str, Any]] = []
    asof = None
    for p in points:
        if p.get("date"):
            asof = p["date"]
            break
    asof = asof or _today()
    if min_len < 250:
        notes.append(
            f"问财历史条数不足（最少 {min_len} < 250），尝试读库对比"
        )
        db_compare, db_note = _cn_compare_from_db(asof)
        if db_compare:
            compare = db_compare
            notes.append("中债对比读库")
        elif db_note:
            notes.append(db_note)
    else:
        for label, back_td in (("1年前", 250), ("3年前", 750)):
            tgt = _back(int(back_td * 1.5), asof)  # calendar approx; refine per series
            # 用交易日近似：取各序列第 -250 / -750 根（若够长）
            idx = -250 if back_td == 250 else -750
            c_points = []
            for (term, _q, _mid), series in zip(CN_TERMS, hist_pack):
                if len(series) >= abs(idx):
                    row = series[idx]
                else:
                    row = _nearest_row(series, tgt)
                if row:
                    c_points.append({"term": term, "value": row["value"], "date": row["date"]})
            if c_points:
                compare.append({"label": label, "points": c_points})
        if not compare:
            notes.append("历史窗口足够但未能对齐对比点")

    return {
        "success": True,
        "curve": "cn",
        "points": points,
        "compare": compare,
        "source": src,
        "note": "；".join(notes) if notes else SRC_CN_CB,
    }


def _us_points(row: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not row:
        return []
    out = []
    for term, field in US_CURVE_11:
        val = _as_float(row.get(field))
        if val is None:
            continue
        out.append({
            "term": term,
            "value": val,
            "date": _norm_date(row.get("date")),
        })
    return out


async def _build_curve_us() -> dict[str, Any]:
    notes: list[str] = []
    live_rows: list[dict[str, Any]] = []
    db = _curve_db_latest_us()
    latest: dict[str, Any] | None = None
    if db and db.get("us_tycr") and _db_is_fresh(db.get("trade_date")):
        latest = db["us_tycr"]
        points = _us_points(latest)
        notes.append(db.get("note") or f"库，{db.get('trade_date')}")
    else:
        live_rows = await _us_tycr_range(_back(21), _today(), 15)
        latest = _newest_row(live_rows)
        points = _us_points(latest)
        if points:
            _persist_us_tycr_row(latest)
        if not points and db and db.get("us_tycr"):
            latest = db["us_tycr"]
            points = _us_points(latest)
            notes.append(db.get("note") or "库")
    compare: list[dict[str, Any]] = []
    asof = _norm_date((latest or {}).get("date")) or (
        points[0].get("date") if points else None
    ) or _today()
    db_rows = _curve_db_rows()
    db_us = []
    for row in db_rows:
        mapped = {"date": _norm_date(row.get("date") or row.get("trade_date"))}
        for api, col in _CURVE_US_DB:
            mapped[api] = _snap_float(row.get(col))
        if mapped["date"] and any(mapped.get(api) is not None for api, _col in _CURVE_US_DB):
            db_us.append(mapped)
    used_db_compare = False
    missing_labels: list[str] = []
    for label, td in (("1年前", 250), ("3年前", 750)):
        cal = 365 if td == 250 else 1095
        tgt = _back(cal, asof)
        row = _nearest_row(db_us, tgt) if db_us else None
        c_points = _us_points(row)
        if c_points:
            compare.append({"label": label, "points": c_points})
            used_db_compare = True
        else:
            missing_labels.append(label)
    # 库缺对比时才回退一次大区间现查（避免默认多次历史查询）
    if missing_labels:
        live_hist = await _us_tycr_range(_back(1200), _today(), 2000)
        for label, td in (("1年前", 250), ("3年前", 750)):
            if any(c.get("label") == label for c in compare):
                continue
            cal = 365 if td == 250 else 1095
            tgt = _back(cal, asof)
            row = _nearest_row(live_hist, tgt)
            c_points = _us_points(row)
            if c_points:
                compare.append({"label": label, "points": c_points})
            else:
                notes.append(f"{label}美债对比未对齐")
    if used_db_compare:
        notes.append("库对比 T-365/T-1095")
    if not live_rows and not points:
        notes.append("us-tycr 区间为空（T+1 当日无数据属正常）")
    note = "；".join(notes) if notes else "美债现查 + 对比读库（T-365/T-1095）"
    return {
        "success": True,
        "curve": "us",
        "points": points,
        "compare": compare,
        "source": SRC_US,
        "note": note,
    }


def _align_spread(
    left: list[dict[str, Any]],
    right: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rmap = {p["date"]: p["value"] for p in right if p.get("date") is not None and p.get("value") is not None}
    out = []
    for p in left:
        d = p.get("date")
        lv = p.get("value")
        rv = rmap.get(d)
        if d and lv is not None and rv is not None:
            out.append({"date": d, "value": round(float(lv) - float(rv), 4)})
    return out


async def _build_spreads(days: int) -> dict[str, Any]:
    notes: list[str] = []
    lookback = max(int(days), 30)
    start_ymd = _back(int(lookback * 2.2))
    db_rows = _curve_db_rows(start_ymd, limit=800)
    h1 = _db_series(db_rows, "cn_1y")
    h2 = _db_series(db_rows, "cn_2y")
    h10 = _db_series(db_rows, "cn_10y")
    h30 = _db_series(db_rows, "cn_30y")
    us_db = _db_series(db_rows, "us_y10")
    used_db_cn = min(len(h1), len(h2), len(h10), len(h30)) >= 60
    if not used_db_cn:
        # 中债历史不够（仅每日积累）→ 回落问财原逻辑
        h1_q, h2_q, h10_q, h30_q = await asyncio.gather(
            _cn_hist("国债收益率:1年", lookback, max_pages=2),
            _cn_hist("国债收益率:2年", lookback, max_pages=2),
            _cn_hist("国债收益率:10年", lookback, max_pages=2),
            _cn_hist("国债收益率:30年", lookback, max_pages=2),
        )
        if h1_q:
            h1 = h1_q
        if h2_q:
            h2 = h2_q
        if h10_q:
            h10 = h10_q
        if h30_q:
            h30 = h30_q
        notes.append(
            f"中债库内不足 60 点（1Y/2Y/10Y/30Y={len(_db_series(db_rows,'cn_1y'))}/"
            f"{len(_db_series(db_rows,'cn_2y'))}/{len(_db_series(db_rows,'cn_10y'))}/"
            f"{len(_db_series(db_rows,'cn_30y'))}），回落问财"
        )
    else:
        notes.append(f"中债利差库现算 {len(h10)} 点")

    # 美债区间仍现查（可靠）；中美利差优先用库内 us_y10 与中债对齐
    us_rows = await _us_tycr_range(_back(int(lookback * 2.2)), _today(), 400)
    us_10y: list[dict[str, Any]] = []
    for row in us_rows:
        d = _norm_date(row.get("date"))
        v = _as_float(row.get("y10"))
        if d and v is not None:
            us_10y.append({"date": d, "value": v})
    us_10y.sort(key=lambda x: x["date"])

    cn_10y_2y = _align_spread(h10, h2)
    cn_10y_1y = _align_spread(h10, h1)
    cn_30y_10y = _align_spread(h30, h10)
    cn_us_db = _align_spread(h10, us_db)
    cn_us_live = _align_spread(h10, us_10y)
    if len(cn_us_db) >= 60:
        cn_us_10y = cn_us_db
        notes.append(f"中美利差库现算 {len(cn_us_db)} 点")
    else:
        cn_us_10y = cn_us_live if len(cn_us_live) >= len(cn_us_db) else cn_us_db
        if cn_us_db:
            notes.append(f"中美利差库仅 {len(cn_us_db)} 点，对齐现查美债 {len(cn_us_10y)} 点")

    for name, series in (
        ("cn_10y_2y", cn_10y_2y),
        ("cn_10y_1y", cn_10y_1y),
        ("cn_30y_10y", cn_30y_10y),
        ("cn_us_10y", cn_us_10y),
    ):
        if len(series) < 60:
            notes.append(f"{name} 仅 {len(series)} 点（不足 60）")

    return {
        "success": True,
        "spreads": {
            "cn_10y_2y": cn_10y_2y,
            "cn_10y_1y": cn_10y_1y,
            "cn_30y_10y": cn_30y_10y,
            "cn_us_10y": cn_us_10y,
        },
        "source": f"{SRC_CN} + {SRC_US}",
        "note": "；".join(notes) if notes else "",
    }


async def _cached_endpoint(key: str, builder) -> dict[str, Any]:
    hit = _cache_get(key)
    if isinstance(hit, dict):
        return _with_cached_flag(hit)
    try:
        data = await builder()
        if not isinstance(data, dict):
            raise RuntimeError("empty builder result")
        ok = data.get("success", True) is not False
        # 核心块降级（问财额度受限等）：优先 stale 回退上次成功数据，看板不空白
        if data.get("_degraded") or (ok and data.get("_empty")):
            stale = _cache_stale(key)
            if stale is not None:
                out = dict(stale)
                notes = list(out.get("notes") or [])
                notes.append("问财上游额度受限/暂无数据，展示 24h 内缓存（stale）")
                out["notes"] = notes
                out["_stale"] = True
                _cache_put(key, out, TTL_FAIL)
                return out
        _cache_put(key, data, TTL_OK if ok else TTL_FAIL)
        return data
    except Exception as exc:  # noqa: BLE001
        log.exception("bond endpoint fail key=%s", key)
        stale = _cache_stale(key)
        if stale is not None:
            out = dict(stale)
            notes = list(out.get("notes") or [])
            notes.append("聚合失败，展示 24h 内缓存（stale）")
            out["notes"] = notes
            out["_stale"] = True
            _cache_put(key, out, TTL_FAIL)
            return out
        fail = {
            "success": False,
            "error": str(exc)[:300],
            "items": {},
            "points": [],
            "compare": [],
            "spreads": {},
            "note": "聚合失败，未伪造数据",
        }
        _cache_put(key, fail, TTL_FAIL)
        return fail


@router.get("/bond-overview")
async def bond_overview():
    """债券看板总览：中债/美债/资金/期货/ETF/汇率；盘中字段 60s overlay。"""
    data = await _cached_endpoint("overview", _build_overview)
    return await _overlay_intraday(data)


def _cn_term(cn_curve: Any, term: str) -> float | None:
    if not isinstance(cn_curve, list):
        return None
    for point in cn_curve:
        if isinstance(point, dict) and point.get("term") == term:
            return _as_float(point.get("value"))
    return None


def _fut_close(futures: Any, code: str) -> float | None:
    if not isinstance(futures, list):
        return None
    for row in futures:
        if isinstance(row, dict) and row.get("code") == code:
            return _as_float(row.get("close"))
    return None


def _fmt_signed_bp(bp: float, digits: int = 0) -> str:
    sign = "+" if bp > 0 else ""
    return f"{sign}{bp:.{digits}f}bp"


def _summary_block(card: str, label: str, text: str, tone: str) -> dict[str, Any]:
    return {"card": card, "label": label, "text": text, "tone": tone}


def _etf_move(etf_list: Any, symbol: str) -> float | None:
    """ETF 涨跌：优先 change_pct / pct，其次 change；无则跳过。"""
    if not isinstance(etf_list, list):
        return None
    for row in etf_list:
        if not isinstance(row, dict):
            continue
        if symbol not in str(row.get("symbol") or ""):
            continue
        for key in ("change_pct", "pct", "change"):
            val = _as_float(row.get(key))
            if val is not None:
                return val
        return None
    return None


def _dxy_value(fx: dict[str, Any]) -> float | None:
    raw = fx.get("dxy")
    if isinstance(raw, dict):
        return _as_float(raw.get("price") if raw.get("price") is not None else raw.get("value"))
    return _as_float(raw)


def _summary_blocks(items: dict[str, Any]) -> list[dict[str, Any]]:
    """规则解读：缺项跳过，数字全部来自 overview items，不编造。"""
    blocks: list[dict[str, Any]] = []
    cn = items.get("cn_curve")
    us = items.get("us_tycr") if isinstance(items.get("us_tycr"), dict) else {}
    tips = items.get("us_trycr") if isinstance(items.get("us_trycr"), dict) else {}
    funding = items.get("funding") if isinstance(items.get("funding"), dict) else {}
    futures = items.get("futures")
    shibor = items.get("shibor") if isinstance(items.get("shibor"), dict) else {}
    lpr = items.get("lpr") if isinstance(items.get("lpr"), dict) else {}
    fx = items.get("fx") if isinstance(items.get("fx"), dict) else {}
    etf_list = items.get("etf")

    cn10 = _cn_term(cn, "10Y")
    cn2 = _cn_term(cn, "2Y")
    cn30 = _cn_term(cn, "30Y")
    us10 = _as_float(us.get("y10"))
    us2 = _as_float(us.get("y2"))

    if cn10 is not None and cn10 <= 2.0:
        blocks.append(_summary_block(
            "overview",
            "利率水平",
            f"10Y 中债 {cn10:.4f}% 处绝对低位（<2%），宽松周期定价充分，债牛延续但赔率收窄",
            "neutral",
        ))
    if us10 is not None and us10 >= 4.5:
        blocks.append(_summary_block(
            "overview",
            "利率水平",
            f"美债 10Y {us10:.2f}% 高位，全球利率约束仍存",
            "bearish",
        ))
    if cn10 is not None and us10 is not None:
        spread = cn10 - us10
        if spread <= -2.5:
            blocks.append(_summary_block(
                "overview",
                "中美利差",
                f"中美利差 {spread:.2f}pct 深度倒挂，人民币资产外资配置承压",
                "bearish",
            ))

    if cn30 is not None and cn10 is not None and cn2 is not None:
        s_30_10 = (cn30 - cn10) * 100.0
        s_10_2 = (cn10 - cn2) * 100.0
        if s_30_10 > 40 and s_10_2 > 30:
            blocks.append(_summary_block(
                "curve",
                "曲线形态",
                (
                    f"国内曲线陡峭：长端定价弱增长+低通胀预期"
                    f"（30Y-10Y={_fmt_signed_bp(s_30_10)}，10Y-2Y={_fmt_signed_bp(s_10_2)}）"
                ),
                "bullish",
            ))
    if us10 is not None and us2 is not None:
        us_10_2 = (us10 - us2) * 100.0
        if us_10_2 > 0:
            blocks.append(_summary_block(
                "curve",
                "曲线形态",
                f"美债曲线正常化（10Y-2Y={_fmt_signed_bp(us_10_2)}），衰退倒挂解除",
                "neutral",
            ))

    drift = _as_float(funding.get("drift_bp"))
    if drift is not None:
        drift_txt = _fmt_signed_bp(drift, 1)
        if drift <= 10:
            blocks.append(_summary_block(
                "funding",
                "资金面",
                f"DR007 偏离政策利率 {drift_txt}（≤10），资金面中性偏松，杠杆环境友好",
                "bullish",
            ))
        elif drift <= 30:
            blocks.append(_summary_block(
                "funding",
                "资金面",
                f"DR007 偏离政策利率 {drift_txt}（10–30），资金面中性",
                "neutral",
            ))
        else:
            blocks.append(_summary_block(
                "funding",
                "资金面",
                f"资金面偏紧，杠杆成本上升（DR007 偏离政策利率 {drift_txt}）",
                "bearish",
            ))

    sh_on = _as_float(shibor.get("on"))
    sh_3m = _as_float(shibor.get("3m"))
    if sh_on is not None and sh_3m is not None:
        sh_gap_bp = abs(sh_on - sh_3m) * 100.0
        gap_txt = f"{sh_gap_bp:.1f}"
        if sh_gap_bp <= 12:
            blocks.append(_summary_block(
                "funding",
                "期限结构",
                f"资金期限结构平稳（隔夜 vs 3M 差 {gap_txt}bp），短端无收紧迹象",
                "neutral",
            ))
        else:
            blocks.append(_summary_block(
                "funding",
                "期限结构",
                f"期限利差走阔 {gap_txt}bp，资金面边际收紧预期",
                "bearish",
            ))

    lpr_1y = _as_float(lpr.get("1y"))
    lpr_5y = _as_float(lpr.get("5y"))
    if lpr_1y is not None and lpr_5y is not None:
        lpr_gap_bp = (lpr_5y - lpr_1y) * 100.0
        if lpr_gap_bp <= 35:
            blocks.append(_summary_block(
                "funding",
                "LPR",
                f"LPR 期限息差窄（{lpr_gap_bp:.1f}bp），政策取向平坦化",
                "neutral",
            ))

    tips10 = _as_float(tips.get("y10"))
    if tips10 is not None:
        if tips10 >= 2:
            blocks.append(_summary_block(
                "us",
                "实际利率",
                f"TIPS 实际利率 {tips10:.2f}% 中高位，美债实际回报厚，压制金价与成长资产估值",
                "bearish",
            ))
        elif tips10 < 1:
            blocks.append(_summary_block(
                "us",
                "实际利率",
                f"TIPS 实际利率 {tips10:.2f}% 低位，利好金价",
                "bullish",
            ))

    dxy = _dxy_value(fx)
    if dxy is not None:
        if dxy >= 100:
            blocks.append(_summary_block(
                "us",
                "美元",
                f"DXY {dxy:.2f} 高位，人民币资产承压，外资流出压力大",
                "bearish",
            ))
        elif dxy >= 98:
            blocks.append(_summary_block(
                "us",
                "美元",
                f"DXY {dxy:.2f} 偏强，关注外资行为",
                "neutral",
            ))
        else:
            blocks.append(_summary_block(
                "us",
                "美元",
                "美元走弱，人民币资产压力缓解",
                "bullish",
            ))

    tlt_pct = _etf_move(etf_list, "TLT")
    if tlt_pct is not None:
        pct_txt = f"{tlt_pct:+.2f}"
        if tlt_pct <= -1:
            blocks.append(_summary_block(
                "us",
                "TLT",
                f"TLT 近月 {pct_txt}%，美债长端走弱",
                "bearish",
            ))
        elif tlt_pct >= 1:
            blocks.append(_summary_block(
                "us",
                "TLT",
                f"TLT 近月 {pct_txt}%，美债长端走强",
                "bullish",
            ))
        else:
            blocks.append(_summary_block(
                "us",
                "TLT",
                f"TLT 近月 {pct_txt}%，美债长端中性",
                "neutral",
            ))

    t_close = _fut_close(futures, "T")
    if t_close is not None and t_close >= 105:
        blocks.append(_summary_block(
            "overview",
            "期货情绪",
            f"T 主力 {t_close:.3f} 高位，市场对宽松定价充分，警惕利好出尽",
            "neutral",
        ))
    return blocks


async def _build_summary() -> dict[str, Any]:
    """内部复用 /composite/bond-overview（及其 30min 缓存），不重复采集。"""
    ov = await bond_overview()
    if not isinstance(ov, dict) or ov.get("success") is False:
        err = ""
        if isinstance(ov, dict):
            err = str(ov.get("error") or ov.get("note") or "")
        return {
            "success": False,
            "date_label": ov.get("date_label") if isinstance(ov, dict) else None,
            "blocks": [],
            "note": err or "overview 失败，未生成解读",
        }
    items = ov.get("items") if isinstance(ov.get("items"), dict) else {}
    notes = [str(n) for n in (ov.get("notes") or []) if n]
    return {
        "success": True,
        "date_label": ov.get("date_label"),
        "blocks": _summary_blocks(items),
        "note": "；".join(notes) if notes else "",
    }


@router.get("/bond-summary")
async def bond_summary():
    """债券看板形势解读：规则生成，直接复用 overview 缓存，不单独采集。"""
    return await _build_summary()


def _as_float_loose(value: Any) -> float | None:
    if isinstance(value, str):
        value = value.replace(",", "").replace("%", "").strip()
    return _as_float(value)


def _norm_date_macro(value: Any) -> str | None:
    n = _norm_date(value)
    if n:
        return n
    s = str(value or "").strip().replace("-", "").replace("/", "")
    if len(s) == 6 and s.isdigit():
        return s + "01"
    return None


def _macro_ext_point(row: dict[str, Any], default_unit: str) -> dict[str, Any] | None:
    value = _as_float_loose(row.get("指标值") if row.get("指标值") is not None else row.get("value"))
    if value is None:
        return None
    raw_date = row.get("时间") if row.get("时间") is not None else row.get("date")
    return {
        "date": _norm_date_macro(raw_date),
        "value": value,
        "macro_id": row.get("macro_id"),
        "unit": row.get("单位") or default_unit,
    }


async def _macro_ext_one(
    key: str, label: str, query: str, default_unit: str
) -> tuple[dict[str, Any] | None, str | None]:
    """单项问财。payload is None（额度受限/上游失败）→ (None, 问财额度受限)，不伪造。"""
    payload = await _iwencai(query, page=1, limit=5)
    if payload is None:
        return None, "问财额度受限"
    for row in _iwencai_rows(payload):
        point = _macro_ext_point(row, default_unit)
        if not point:
            continue
        return {
            "key": key,
            "label": label,
            "date": point["date"],
            "value": point["value"],
            "unit": point["unit"],
            "macro_id": point.get("macro_id"),
        }, None
    return None, "问财未返回有效行"


def _macro_ext_null_item(key: str, label: str, unit: str, note: str) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "date": None,
        "value": None,
        "unit": unit,
        "macro_id": None,
        "note": note,
    }


def _macro_db_latest_map() -> dict[str, dict[str, Any]]:
    """bond_macro_daily 各 indicator 最新一行。失败返回空，不抛。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT t.indicator, t.trade_date, t.value, t.unit, t.source "
                "FROM bond_macro_daily t "
                "INNER JOIN ("
                "  SELECT indicator, MAX(trade_date) AS trade_date "
                "  FROM bond_macro_daily GROUP BY indicator"
                ") m ON t.indicator = m.indicator AND t.trade_date = m.trade_date"
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond macro db read fail err=%s", exc)
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        key = str(data.get("indicator") or "").strip()
        if key:
            out[key] = data
    return out


async def _build_macro_ext() -> dict[str, Any]:
    """库优先：bond_macro_daily 各 indicator 最新值；缺项才问财并落库。

    不设 _degraded/_empty，避免 _cached_endpoint 用 24h stale 回填。
    """
    db_map = _macro_db_latest_map()
    items: list[dict[str, Any]] = []
    notes: list[str] = []
    missing: list[tuple[str, str, str, str]] = []
    for key, label, query, unit in MACRO_EXT_SPECS:
        db = db_map.get(key)
        db_val = _snap_float((db or {}).get("value")) if db else None
        if db is not None and db_val is not None:
            iso = _snap_iso(db.get("trade_date")) or ""
            items.append(
                {
                    "key": key,
                    "label": label,
                    "date": _norm_date(iso) or _norm_date(db.get("trade_date")),
                    "value": db_val,
                    "unit": (db.get("unit") or unit) or unit,
                    "macro_id": None,
                    "note": f"库，{iso}" if iso else "库",
                }
            )
            notes.append(f"{label}：库，{iso}" if iso else f"{label}：库")
        else:
            missing.append((key, label, query, unit))
    if missing:
        if not db_map:
            notes.append("宏观库空，问财全量")
        pairs = await asyncio.gather(*[
            _macro_ext_one(key, label, query, unit)
            for key, label, query, unit in missing
        ])
        for spec, (item, err) in zip(missing, pairs):
            key, label, _query, unit = spec
            if item is None:
                reason = err or "问财额度受限"
                items.append(_macro_ext_null_item(key, label, unit, reason))
                if reason not in notes:
                    notes.append(reason)
                notes.append(f"{label}：{reason}")
            else:
                if "note" not in item:
                    item["note"] = "问财"
                items.append(item)
                _persist_macro_item(item)
    by_key = {it["key"]: it for it in items if isinstance(it, dict) and it.get("key")}
    ordered = [by_key[k] for k, _lab, _q, _u in MACRO_EXT_SPECS if k in by_key]
    any_ok = any(_as_float(it.get("value")) is not None for it in ordered)
    uniq: list[str] = []
    for n in notes:
        if n not in uniq:
            uniq.append(n)
    return {
        "success": any_ok,
        "date_label": _fmt_date_label(_today()),
        "items": ordered,
        "notes": uniq,
    }


@router.get("/bond-macro-ext")
async def bond_macro_ext():
    """宏观扩展：CPI/PPI/工业增加值/社零/固投/M1/新增贷款。库优先，缺项问财。"""
    return await _cached_endpoint("macro-ext", _build_macro_ext)


async def _build_credit_curve(curve: str) -> dict[str, Any]:
    """信用债曲线 + 国债并排。库新鲜直接用；否则官网实时并落库。"""
    yc_id = CHINABOND_CURVES.get(curve)
    if not yc_id:
        raise RuntimeError(f"未知信用曲线 {curve}")
    db = _credit_db_pack(curve)
    if db and db.get("credit_points") and _db_is_fresh(db.get("trade_date")):
        notes = [db.get("note") or f"库，{db.get('trade_date')}"]
        if curve in CREDIT_SHORT_ONLY:
            notes.append("官网仅发布短端")
        return {
            "success": True,
            "curve": curve,
            "points": db["credit_points"],
            "gov_points": db.get("gov_points") or [],
            "credit_points": db["credit_points"],
            "source": "库",
            "note": "；".join(notes),
        }
    gov_err = ""
    cr_err = ""
    gov_pack: tuple[dict[float, float], str | None] | None = None
    cr_pack: tuple[dict[float, float], str | None] | None = None
    try:
        gov_pack = await asyncio.to_thread(
            _chinabond_yc_with_meta, CHINABOND_CURVES["gov"], None
        )
    except Exception as exc:  # noqa: BLE001
        gov_err = str(exc)[:160]
        log.warning("chinabond gov for credit fail err=%s", exc)
    try:
        cr_pack = await asyncio.to_thread(_chinabond_yc_with_meta, yc_id, None)
    except Exception as exc:  # noqa: BLE001
        cr_err = str(exc)[:160]
        log.warning("chinabond credit fail curve=%s err=%s", curve, exc)
    if not cr_pack or not cr_pack[0]:
        if db and db.get("credit_points"):
            notes = [db.get("note") or "库", f"官网失败回落库：{cr_err or '无数据'}"]
            return {
                "success": True,
                "curve": curve,
                "points": db["credit_points"],
                "gov_points": db.get("gov_points") or [],
                "credit_points": db["credit_points"],
                "source": "库",
                "note": "；".join(notes),
            }
        raise RuntimeError(cr_err or f"chinabond {curve} 无数据")
    cr_pts, cr_asof = cr_pack
    gov_pts, gov_asof = gov_pack if gov_pack else ({}, None)
    credit_points = _points_from_cb_map(cr_pts, cr_asof)
    gov_points = _points_from_cb_map(gov_pts, gov_asof) if gov_pts else []
    asof_label = cr_asof or gov_asof or _fmt_date_label(_today())
    notes = [f"{asof_label} {SRC_CN_CB}".strip()]
    if db and db.get("trade_date"):
        notes.append(f"库最新 {db.get('trade_date')} 超 {DB_FRESH_DAYS} 日，官网补缺")
    if curve in CREDIT_SHORT_ONLY:
        notes.append("官网仅发布短端")
    if gov_err:
        notes.append(f"国债并排失败：{gov_err}")
    _persist_credit_points(curve, credit_points, cr_asof)
    return {
        "success": True,
        "curve": curve,
        "points": credit_points,
        "gov_points": gov_points,
        "credit_points": credit_points,
        "source": SRC_CN_CB,
        "note": "；".join(notes),
    }


@router.get("/bond-curve")
async def bond_curve(
    curve: str = Query("cn", description="cn | us"),
    days: int = Query(1, description="1 | 30 | 90（主曲线始终取最新；对比窗口固定）"),
):
    """收益率曲线 + 1年前/3年前对比。"""
    kind = (curve or "cn").strip().lower()
    if kind not in {"cn", "us"}:
        return {"success": False, "error": "curve 须为 cn 或 us", "points": [], "compare": []}
    _ = days  # 主曲线取最新；对比按 T-250/T-750 近似，days 仅作兼容入参
    key = f"curve:{kind}:{int(days)}"
    if kind == "us":
        return await _cached_endpoint(key, _build_curve_us)
    return await _cached_endpoint(key, _build_curve_cn)


@router.get("/bond-credit-curve")
async def bond_credit_curve(
    curve: str = Query("mtn_aaa", description="mtn_aaa | mtn_aaplus | mtn_aa | chengtou_aaa"),
    days: int = Query(1, description="兼容入参；主曲线取官网最新"),
):
    """信用债到期曲线 + 与国债同期限并排（供利差计算）。"""
    kind = (curve or "mtn_aaa").strip().lower()
    if kind not in CREDIT_CURVE_KEYS:
        return {
            "success": False,
            "error": "curve 须为 mtn_aaa|mtn_aaplus|mtn_aa|chengtou_aaa",
            "curve": kind,
            "points": [],
            "gov_points": [],
            "credit_points": [],
        }
    _ = days
    key = f"credit:{kind}:{int(days)}"
    return await _cached_endpoint(key, lambda: _build_credit_curve(kind))


@router.get("/bond-spreads")
async def bond_spreads(
    days: int = Query(90, ge=7, le=400, description="回溯日历窗口（问财按近N交易日）"),
):
    """期限利差 + 中美 10Y 利差逐日。"""
    key = f"spreads:{int(days)}"
    return await _cached_endpoint(key, lambda: _build_spreads(int(days)))


def _history_fail(error: str, **extra: Any) -> dict[str, Any]:
    out = {"success": False, "error": error, "note": error, "points": []}
    out.update(extra)
    return out


def _build_credit_spread_history(curve: str, term: int, days: int) -> dict[str, Any]:
    """纯库：信用 vs 国债利差序列。cdb 用宽表 cn_cdb_10y vs cn_10y。"""
    start_iso = _snap_iso(_back(max(int(days), 1)))
    points: list[dict[str, Any]] = []
    note = ""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            if curve == "cdb":
                if term != 10:
                    return {
                        "success": True,
                        "curve": curve,
                        "term": term,
                        "points": [],
                        "note": "cdb 仅支持 term=10（cn_cdb_10y vs cn_10y）",
                    }
                rows = conn.execute(
                    "SELECT trade_date, cn_cdb_10y AS credit, cn_10y AS gov "
                    "FROM bond_curve_daily "
                    "WHERE cn_cdb_10y IS NOT NULL AND cn_10y IS NOT NULL "
                    "AND trade_date >= %s ORDER BY trade_date ASC",
                    (start_iso,),
                ).fetchall()
            else:
                gov_col = CN_TERM_COL.get(int(term))
                if not gov_col:
                    return _history_fail("term 须为 1|2|5|10|30", curve=curve, term=term)
                rows = conn.execute(
                    f"SELECT c.trade_date, c.yield_val AS credit, d.`{gov_col}` AS gov "
                    "FROM bond_curve_credit c "
                    "JOIN bond_curve_daily d ON c.trade_date=d.trade_date "
                    "WHERE c.curve_type=%s AND ABS(c.term-%s)<0.01 "
                    f"AND d.`{gov_col}` IS NOT NULL AND c.trade_date>=%s "
                    "ORDER BY c.trade_date ASC",
                    (curve, float(term), start_iso),
                ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond credit spread hist fail curve=%s err=%s", curve, exc)
        return {
            "success": True,
            "curve": curve,
            "term": term,
            "points": [],
            "note": f"库查询失败：{str(exc)[:160]}",
        }
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        d = _norm_date(data.get("trade_date"))
        credit = _snap_float(data.get("credit"))
        gov = _snap_float(data.get("gov"))
        if not d or credit is None or gov is None:
            continue
        points.append(
            {
                "date": d,
                "credit": float(credit),
                "gov": float(gov),
                "spread_bp": round((float(credit) - float(gov)) * 100.0, 4),
            }
        )
    if points:
        note = f"库，{len(points)} 点 {curve} {term}Y"
    else:
        note = f"库无 {curve} {term}Y 利差序列"
    return {
        "success": True,
        "curve": curve,
        "term": term,
        "points": points,
        "note": note,
    }


def _build_macro_history(indicator: str, limit: int) -> dict[str, Any]:
    points: list[dict[str, Any]] = []
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT trade_date, value, `source` FROM bond_macro_daily "
                "WHERE indicator=%s ORDER BY trade_date DESC LIMIT %s",
                (indicator, int(limit)),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond macro hist fail ind=%s err=%s", indicator, exc)
        return {
            "success": True,
            "indicator": indicator,
            "points": [],
            "note": f"库查询失败：{str(exc)[:160]}",
        }
    for row in rows or []:
        data = dict(row) if not isinstance(row, dict) else row
        d = _norm_date(data.get("trade_date"))
        val = _snap_float(data.get("value"))
        if not d or val is None:
            continue
        points.append(
            {
                "date": d,
                "value": float(val),
                "source": str(data.get("source") or ""),
            }
        )
    note = f"库，{len(points)} 行 {indicator}" if points else f"库无 {indicator} 历史"
    return {
        "success": True,
        "indicator": indicator,
        "points": points,
        "note": note,
    }


def _build_etf_history(symbol: str, days: int) -> dict[str, Any]:
    points: list[dict[str, Any]] = []
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT trade_date, close, change_pct FROM bond_etf_daily "
                "WHERE symbol=%s ORDER BY trade_date DESC LIMIT %s",
                (symbol, int(days)),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("bond etf hist fail symbol=%s err=%s", symbol, exc)
        return {
            "success": True,
            "symbol": symbol,
            "points": [],
            "note": f"库查询失败：{str(exc)[:160]}",
        }
    for row in reversed(list(rows or [])):
        data = dict(row) if not isinstance(row, dict) else row
        d = _norm_date(data.get("trade_date"))
        close = _snap_float(data.get("close"))
        if not d or close is None:
            continue
        points.append(
            {
                "date": d,
                "close": float(close),
                "change_pct": _snap_float(data.get("change_pct")),
            }
        )
    note = f"库，{len(points)} 行 {symbol}" if points else f"库无 {symbol} 历史"
    return {
        "success": True,
        "symbol": symbol,
        "points": points,
        "note": note,
    }


async def _as_async(data: dict[str, Any]) -> dict[str, Any]:
    return data


@router.get("/bond-credit-spread-history")
async def bond_credit_spread_history(
    curve: str = Query("mtn_aaa", description="mtn_aaa|mtn_aaplus|mtn_aa|chengtou_aaa|cdb"),
    term: int = Query(10, description="1|2|5|10|30"),
    days: int = Query(250, ge=1, le=2000, description="回溯日历天数"),
):
    """信用利差历史（库优先，纯库）。cdb 用 cn_cdb_10y vs cn_10y。"""
    kind = (curve or "mtn_aaa").strip().lower()
    if kind not in CREDIT_HISTORY_CURVES:
        return _history_fail(
            "curve 须为 mtn_aaa|mtn_aaplus|mtn_aa|chengtou_aaa|cdb",
            curve=kind,
            term=term,
        )
    if int(term) not in CREDIT_HISTORY_TERMS:
        return _history_fail("term 须为 1|2|5|10|30", curve=kind, term=term)
    key = f"credit-spread-hist:{kind}:{int(term)}:{int(days)}"
    return await _cached_endpoint(
        key, lambda: _as_async(_build_credit_spread_history(kind, int(term), int(days)))
    )


@router.get("/bond-macro-history")
async def bond_macro_history(
    indicator: str = Query("cpi", description="cpi|ppi|iavg|retail|fai|m1|loan"),
    limit: int = Query(24, ge=1, le=240, description="倒序行数"),
):
    """宏观指标历史（纯库）。"""
    key_ind = (indicator or "cpi").strip().lower()
    if key_ind not in MACRO_HISTORY_KEYS:
        return _history_fail(
            "indicator 须为 cpi|ppi|iavg|retail|fai|m1|loan",
            indicator=key_ind,
        )
    key = f"macro-hist:{key_ind}:{int(limit)}"
    return await _cached_endpoint(
        key, lambda: _as_async(_build_macro_history(key_ind, int(limit)))
    )


@router.get("/bond-etf-history")
async def bond_etf_history(
    symbol: str = Query("TLT", description="TLT|IEF|SHY|HYG|LQD"),
    days: int = Query(250, ge=1, le=2000, description="最近交易日条数"),
):
    """美债 ETF 历史（纯库）。"""
    sym = (symbol or "TLT").strip().upper()
    if sym not in ETF_SYMBOLS:
        return _history_fail("symbol 须为 TLT|IEF|SHY|HYG|LQD", symbol=sym)
    key = f"etf-hist:{sym}:{int(days)}"
    return await _cached_endpoint(
        key, lambda: _as_async(_build_etf_history(sym, int(days)))
    )
