"""/api/v1/composite/gold-context — 黄金中长期分析论据聚合。

设计目标：为价值投资视角的黄金跟踪提供 5 层论据，避开日内技术指标。

层 1：跨市场比价（金银比）
  - 金银比 < 50 = 牛市顶峰预警；> 80 = 衰退预期 / 工业需求疲软
层 2：金价历史分位（3 年滚动 percentile）
层 3：实际利率（美 10Y TIPS，与金价负相关 0.7+）
层 4：持仓基金跟踪质量（001302 NAV vs hf_XAU 相关性）
层 5：CFTC COT 周报（COMEX 黄金非商业净多 + 周度变化 + 历史分位）
  - 数据源：CFTC publicreporting Socrata API（公开免 key，每周五更新）
  - 信号：净多极高位 = 多头拥挤；极低位 = 资金回避，反向值博率

输入：?window_years=3（历史窗口年数，默认 3）
输出：含 5 层论据 + 中文解读
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Query

from ._fetchers import fetch_json

log = logging.getLogger("fin-data.gold-context")

router = APIRouter()

CFTC_API = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"

BJ_TZ = timezone(timedelta(hours=8))

# 解读阈值
GS_RATIO_LOW = 50       # 金银比 < 50 = 牛市顶
GS_RATIO_HIGH = 80      # 金银比 > 80 = 工业需求弱 / 衰退预期
PCT_HIGH = 80           # 分位 > 80 = 高位
PCT_LOW = 20            # 分位 < 20 = 低位


def _today_yyyymmdd() -> str:
    return datetime.now(BJ_TZ).strftime("%Y%m%d")


def _back_yyyymmdd(years: int = 3) -> str:
    return (datetime.now(BJ_TZ) - timedelta(days=365 * years)).strftime("%Y%m%d")


def _percentile_of(value: float, series: list[float]) -> float | None:
    """value 在 series 中的百分位（0-100，越大越靠上）。"""
    if not series or value is None:
        return None
    below = sum(1 for x in series if x <= value)
    return round(below / len(series) * 100, 1)


_DB_MIN_SAMPLES = 500
_DB_BUNDLE_TTL = 60
_db_bundle_cache: dict[str, Any] = {"ts": 0.0, "key": "", "data": None}


def _parse_snapshot_rows(rows) -> dict[str, list]:
    from core.gold_pm_db import to_iso_date

    gsr: list[float] = []
    xau: list[float] = []
    xau_pairs: list[tuple[str, float]] = []
    tips: list[tuple[str, float]] = []
    dxy: list[tuple[str, float]] = []
    for row in rows or []:
        item = dict(row) if not isinstance(row, dict) else row
        iso = to_iso_date(item.get("trade_date"))
        if not iso:
            continue
        ymd = iso.replace("-", "")
        g = item.get("gsr")
        if g is not None:
            try:
                gsr.append(float(g))
            except (TypeError, ValueError):
                pass
        x = item.get("xau_usd")
        if x is not None:
            try:
                xv = float(x)
                xau.append(xv)
                xau_pairs.append((ymd, xv))
            except (TypeError, ValueError):
                pass
        t = item.get("tips_10y")
        if t is not None:
            try:
                tips.append((iso, float(t)))
            except (TypeError, ValueError):
                pass
        d = item.get("dxy")
        if d is not None:
            try:
                dxy.append((iso, float(d)))
            except (TypeError, ValueError):
                pass
    return {
        "gsr": gsr,
        "xau": xau,
        "xau_pairs": xau_pairs,
        "tips": tips,
        "dxy": dxy,
    }


def _parse_fund_nav_rows(rows) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    for row in rows or []:
        item = dict(row) if not isinstance(row, dict) else row
        nav_date = str(item.get("nav_date") or "").replace("-", "")
        try:
            nav = float(item.get("unit_nav"))
        except (TypeError, ValueError):
            continue
        if len(nav_date) >= 8:
            out.append((nav_date[:8], nav))
    return out


def _parse_cot_rows(rows) -> list[dict[str, Any]]:
    from core.gold_pm_db import to_iso_date

    out: list[dict[str, Any]] = []
    for row in rows or []:
        item = dict(row) if not isinstance(row, dict) else row
        rd = to_iso_date(item.get("report_date"))
        if not rd:
            continue
        net = item.get("noncomm_net")
        try:
            net_v = float(net) if net is not None else None
        except (TypeError, ValueError):
            net_v = None
        out.append({
            "report_date": rd,
            "noncomm_long": item.get("noncomm_long") or 0,
            "noncomm_short": item.get("noncomm_short") or 0,
            "noncomm_net": net_v,
            "open_interest": item.get("open_interest") or 0,
            "source": item.get("source") or "db:gold_cot_weekly",
        })
    return out


def _load_gold_context_db(years: int, fund_code: str) -> dict[str, Any]:
    """一次连接读快照指标 + 基金净值 + COT，避免多次打 RDS。"""
    key = f"{int(years)}:{fund_code}"
    now = time.time()
    cached = _db_bundle_cache.get("data")
    if (
        cached
        and _db_bundle_cache.get("key") == key
        and now - float(_db_bundle_cache.get("ts") or 0) < _DB_BUNDLE_TTL
    ):
        return cached
    empty = {
        "metrics": {"gsr": [], "xau": [], "xau_pairs": [], "tips": [], "dxy": []},
        "fund": [],
        "cot": [],
    }
    today = datetime.now(BJ_TZ).date()
    start = today - timedelta(days=365 * max(int(years), 1))
    cot_cut = today - timedelta(days=max(365 * max(int(years), 1) + 30, 1100))
    try:
        import pymysql
        import pymysql.cursors
        from core.db_config import (
            DB_CHARSET,
            DB_HOST,
            DB_NAME,
            DB_PASSWORD,
            DB_PORT,
            DB_USER,
        )

        conn = pymysql.connect(
            host=DB_HOST,
            port=DB_PORT,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
            charset=DB_CHARSET,
            cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=5,
            read_timeout=8,
            write_timeout=8,
        )
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT trade_date, gsr, xau_usd, dxy, tips_10y "
                "FROM gold_pm_daily_snapshot "
                "WHERE trade_date >= %s AND trade_date <= %s "
                "ORDER BY trade_date ASC",
                (start.isoformat(), today.isoformat()),
            )
            snap_rows = cur.fetchall()
            cur.execute(
                "SELECT report_date, noncomm_long, noncomm_short, noncomm_net, "
                "open_interest, source "
                "FROM gold_cot_weekly WHERE report_date >= %s "
                "ORDER BY report_date ASC",
                (cot_cut.isoformat(),),
            )
            cot_rows = cur.fetchall()
        finally:
            conn.close()
        from data_mirror import read_local_rows

        fund_rows = [
            row for row in read_local_rows(
                "fund_nav",
                path="composite.gold_context.bundle_fund_nav",
                ts_code=fund_code,
                start_date=start.strftime("%Y%m%d"),
                end_date=today.strftime("%Y%m%d"),
                limit=250,
                descending=True,
            )
            if row.get("unit_nav") is not None
        ]
        from core.gold_reference_data import read_reference_series

        tips_reference = read_reference_series("tips_10y", limit=4000)
        dxy_reference = read_reference_series("dxy", limit=4000)
    except Exception:
        # 读库失败：优先返回过期缓存（stale ≤ 30min），避免回退外部慢路径（Socrata 20s+）
        stale = _db_bundle_cache.get("data") if _db_bundle_cache else None
        if stale is not None and (time.time() - _db_bundle_cache.get("ts", 0)) <= 1800:
            log.warning(
                "gold_context read_db failed, serving stale cache "
                "(age=%.0fs)",
                time.time() - _db_bundle_cache.get("ts", 0),
            )
            return stale
        return empty
    metrics = _parse_snapshot_rows(snap_rows)
    if tips_reference:
        metrics["tips"] = [
            (str(point["date"]), float(point["value"]))
            for point in tips_reference
            if str(point.get("date") or "") >= start.isoformat()
        ]
    if dxy_reference:
        metrics["dxy"] = [
            (str(point["date"]), float(point["value"]))
            for point in dxy_reference
            if str(point.get("date") or "") >= start.isoformat()
        ]
    data = {
        "metrics": metrics,
        "fund": _parse_fund_nav_rows(fund_rows),
        "cot": _parse_cot_rows(cot_rows),
    }
    if data["metrics"]["gsr"] or data["cot"]:
        _db_bundle_cache["ts"] = time.time()
        _db_bundle_cache["key"] = key
        _db_bundle_cache["data"] = data
    return data


def _load_snapshot_metrics(years: int) -> dict[str, list]:
    """读快照近 N 年 gsr / xau_usd / tips_10y（trade_date ≤ 今天）。"""
    return _load_gold_context_db(years, "001302.OF")["metrics"]


async def _empty_list() -> list:
    return []


async def _fetch_spot_pair() -> tuple[float | None, float | None]:
    """取当前 hf_XAU 和 hf_XAG。"""
    try:
        d = await fetch_json(
            "/api/v1/realtime/precious-metals",
            {"products": "hf_XAU,hf_XAG"},
        )
    except Exception:
        return None, None
    xau = xag = None
    for it in (d or {}).get("items") or []:
        k = it.get("product_key")
        p = it.get("current_price")
        if not isinstance(p, (int, float)) or p <= 0:
            continue
        if k == "hf_XAU":
            xau = float(p)
        elif k == "hf_XAG":
            xag = float(p)
    return xau, xag


async def _fetch_fx_closes(ts_code: str, start: str, end: str, limit: int = 1000) -> list[float]:
    """拉 fx/daily bid_close 序列。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/fx/daily",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": limit},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    return [it["bid_close"] for it in items if it.get("bid_close")]


async def _fetch_tips_10y(start: str, end: str) -> list[tuple[str, float]]:
    """美 10Y TIPS 实际利率（含日期）。"""
    try:
        d = await fetch_json(
            "/api/v1/tushare/rate/us-trycr",
            {"start_date": start, "end_date": end, "limit": 1500},
        )
    except Exception:
        return []
    items = (d or {}).get("items") or []
    return [(it["date"], it["y10"]) for it in items if it.get("date") and it.get("y10") is not None]


def _parse_socrata_cot_rows(data: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in data or []:
        if not isinstance(it, dict):
            continue
        try:
            nl = int(it.get("noncomm_positions_long_all") or 0)
            ns = int(it.get("noncomm_positions_short_all") or 0)
            oi = int(it.get("open_interest_all") or 0)
            out.append({
                "report_date": str(it.get("report_date_as_yyyy_mm_dd") or "")[:10],
                "noncomm_long": nl,
                "noncomm_short": ns,
                "noncomm_net": nl - ns,
                "open_interest": oi,
                "source": "socrata",
            })
        except (TypeError, ValueError):
            continue
    return [r for r in out if r.get("report_date")]


async def fetch_socrata_cot_gold(*, days: int | None = None, years: int = 3) -> list[dict[str, Any]]:
    """从 CFTC Socrata 拉 COMEX GOLD（088691）周持仓，按 report_date 倒序。"""
    if days is not None:
        cutoff = (datetime.now(BJ_TZ) - timedelta(days=max(int(days), 1))).strftime("%Y-%m-%d")
        limit = 40
    else:
        cutoff = (datetime.now(BJ_TZ) - timedelta(days=365 * max(int(years), 1))).strftime("%Y-%m-%d")
        limit = 200
    params = {
        "$where": (
            f"cftc_contract_market_code='088691' "
            f"AND report_date_as_yyyy_mm_dd > '{cutoff}'"
        ),
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": limit,
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(CFTC_API, params=params)
            r.raise_for_status()
            data = r.json()
    except Exception:
        return []
    return _parse_socrata_cot_rows(data if isinstance(data, list) else [])


def _annotate_cot_derived(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 report_date 升序补 weekly_net_change / net_pct_in_window / window_samples。"""
    if not rows:
        return []
    ordered = sorted(rows, key=lambda x: x.get("report_date") or "")
    nets = [c.get("noncomm_net") for c in ordered if c.get("noncomm_net") is not None]
    n = len(nets)
    prev_net: float | None = None
    out: list[dict[str, Any]] = []
    for row in ordered:
        item = dict(row)
        net = item.get("noncomm_net")
        if net is not None and prev_net is not None:
            item["weekly_net_change"] = net - prev_net
        else:
            item.setdefault("weekly_net_change", None)
        item["net_pct_in_window"] = _percentile_of(net, nets) if net is not None else None
        item["window_samples"] = n
        if net is not None:
            prev_net = net
        out.append(item)
    return out


def _cot_rows_from_db(series: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """库序列（升序）→ gold-context 消费的倒序结构。"""
    annotated = _annotate_cot_derived(series)
    desc = list(reversed(annotated))
    out: list[dict[str, Any]] = []
    for row in desc:
        out.append({
            "report_date": row.get("report_date") or "",
            "noncomm_long": row.get("noncomm_long") or 0,
            "noncomm_short": row.get("noncomm_short") or 0,
            "noncomm_net": row.get("noncomm_net"),
            "open_interest": row.get("open_interest") or 0,
            "weekly_net_change": row.get("weekly_net_change"),
            "net_pct_in_window": row.get("net_pct_in_window"),
            "window_samples": row.get("window_samples"),
            "source": row.get("source") or "db:gold_cot_weekly",
        })
    return out


async def _persist_cot_rows(rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    annotated = _annotate_cot_derived(rows)
    # 分位依赖全窗口，写库时不覆盖；周变在批次内可算则写入
    for item in annotated:
        item["net_pct_in_window"] = None
        item["window_samples"] = None
    from core.gold_pm_db import upsert_cot_weekly

    return upsert_cot_weekly(annotated)


async def sync_cot_weekly(*, days: int = 60) -> dict[str, Any]:
    """增量拉 Socrata 最近 N 天并 upsert。供 crawl 在快照写入之后调用。"""
    from core.gold_pm_db import count_cot, init_cot_table

    init_cot_table()
    before = count_cot()
    fetched = await fetch_socrata_cot_gold(days=days)
    written = await _persist_cot_rows(fetched)
    after = count_cot()
    latest = fetched[0] if fetched else None
    if latest:
        try:
            from core.gold_pm_db import update_snapshot_cftc

            update_snapshot_cftc(latest.get("noncomm_net"), latest.get("report_date"))
        except Exception:
            pass
    return {
        "fetched": len(fetched),
        "upserted": written,
        "before": before,
        "after": after,
        "delta": after - before,
    }


async def _fetch_cftc_cot_gold(years: int = 3) -> list[dict[str, Any]]:
    """CFTC COMEX gold 周持仓，按 report_date 倒序。

    优先级：gold_cot_weekly ≥30 条 → 直接从库算分位/周变；
    不足则 Socrata 拉 3 年并 INSERT IGNORE 写回，再用库序列计算。
    """
    from core.gold_pm_db import get_cot_series, init_cot_table

    try:
        init_cot_table()
        series = get_cot_series(days=max(365 * years + 30, 1100))
    except Exception:
        series = []

    if len(series) >= 30:
        out = _cot_rows_from_db(series)
        if out and out[0].get("noncomm_net") is not None:
            try:
                from core.gold_pm_db import update_snapshot_cftc

                update_snapshot_cftc(out[0]["noncomm_net"], out[0]["report_date"])
            except Exception:
                pass
        return out

    pulled = await fetch_socrata_cot_gold(years=years)
    if pulled:
        try:
            await _persist_cot_rows(pulled)
        except Exception:
            pass
        try:
            series = get_cot_series(days=max(365 * years + 30, 1100))
        except Exception:
            series = []
        if series:
            out = _cot_rows_from_db(series)
        else:
            out = _cot_rows_from_db(pulled)
        if out and out[0].get("noncomm_net") is not None:
            try:
                from core.gold_pm_db import update_snapshot_cftc

                update_snapshot_cftc(out[0]["noncomm_net"], out[0]["report_date"])
            except Exception:
                pass
        return out

    return []


def _load_fund_nav_from_db(ts_code: str, limit: int = 250) -> list[tuple[str, float]]:
    """优先读 mirror_fund_nav，避免 gold-context 再打一遍 tushare HTTP。"""
    try:
        from data_mirror import read_local_rows

        rows = read_local_rows(
            "fund_nav",
            path="composite.gold_context.fund_nav",
            ts_code=ts_code,
            limit=max(int(limit), 1),
            descending=True,
        )
    except Exception:
        return []
    out: list[tuple[str, float]] = []
    for row in rows or []:
        item = dict(row) if not isinstance(row, dict) else row
        nav_date = str(item.get("nav_date") or "").replace("-", "")
        try:
            nav = float(item.get("unit_nav"))
        except (TypeError, ValueError):
            continue
        if len(nav_date) >= 8:
            out.append((nav_date[:8], nav))
    return out


async def _fetch_fund_nav(ts_code: str, limit: int = 250) -> list[tuple[str, float]]:
    """基金净值（含日期）。库优先，不足再回退 tushare HTTP。"""
    db_rows = _load_fund_nav_from_db(ts_code, limit=limit)
    if len(db_rows) >= 30:
        return db_rows
    try:
        d = await fetch_json(
            "/api/v1/tushare/fund/nav",
            {"ts_code": ts_code, "limit": limit},
        )
    except Exception:
        return db_rows
    items = (d or {}).get("items") or []
    http_rows = [
        (it["nav_date"], it["unit_nav"])
        for it in items
        if it.get("nav_date") and it.get("unit_nav") is not None
    ]
    return http_rows or db_rows


def _correlation(xs: list[float], ys: list[float]) -> float | None:
    """简单 Pearson 相关。要求等长且 >= 2."""
    if not xs or len(xs) != len(ys) or len(xs) < 2:
        return None
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs) ** 0.5
    dy = sum((y - my) ** 2 for y in ys) ** 0.5
    if dx == 0 or dy == 0:
        return None
    return round(num / (dx * dy), 4)


def _align_pct_changes(
    a: list[tuple[str, float]],
    b: list[tuple[str, float]],
    window: int = 90,
) -> tuple[list[float], list[float]]:
    """按日期对齐两序列、取最近 window 天的日涨跌幅。"""
    if not a or not b:
        return [], []
    a_dict = dict(a)
    b_dict = dict(b)
    common = sorted(set(a_dict) & set(b_dict), reverse=True)[:window + 1]
    if len(common) < 3:
        return [], []
    common.sort()  # 升序方便算 pct
    a_vals = [a_dict[d] for d in common]
    b_vals = [b_dict[d] for d in common]
    a_pct: list[float] = []
    b_pct: list[float] = []
    for i in range(1, len(a_vals)):
        if a_vals[i - 1] == 0 or b_vals[i - 1] == 0:
            continue
        a_pct.append((a_vals[i] - a_vals[i - 1]) / a_vals[i - 1])
        b_pct.append((b_vals[i] - b_vals[i - 1]) / b_vals[i - 1])
    return a_pct, b_pct


@router.get("/gold-context")
async def gold_context(
    window_years: int = Query(3, ge=1, le=10, description="历史窗口（年）"),
    fund_code: str = Query("001302.OF", description="对标基金 ts_code（默认前海开源金银珠宝）"),
):
    """黄金中长期分析论据聚合：金银比 + 金价分位 + 实际利率 + 基金跟踪。"""
    start = _back_yyyymmdd(window_years)
    end = _today_yyyymmdd()
    try:
        db_bundle, (xau_rt, xag_rt) = await asyncio.wait_for(
            asyncio.gather(
                asyncio.to_thread(_load_gold_context_db, window_years, fund_code),
                _fetch_spot_pair(),
            ),
            timeout=12,
        )
    except asyncio.TimeoutError:
        # 读库+实时源超时：回退 stale 缓存，避免 20s+ 外部慢路径
        stale = _db_bundle_cache.get("data") if _db_bundle_cache else None
        if stale is not None:
            log.warning("gold_context gather timeout, serving stale cache")
            return stale
        return {"success": False, "error": "gold_context timeout", "detail": "读库与实时源超时，请稍后重试"}
    dbm = db_bundle.get("metrics") or {
        "gsr": [],
        "xau": [],
        "xau_pairs": [],
        "tips": [],
        "dxy": [],
    }
    fund_nav = db_bundle.get("fund") or []
    cot_db = db_bundle.get("cot") or []
    use_db_gsr = len(dbm["gsr"]) >= _DB_MIN_SAMPLES
    use_db_xau = len(dbm["xau"]) >= _DB_MIN_SAMPLES
    use_db_tips = len(dbm["tips"]) >= _DB_MIN_SAMPLES

    need_xau = not use_db_xau
    need_xag = not use_db_gsr
    need_tips = not use_db_tips
    need_fund = len(fund_nav) < 30
    need_cot = len(cot_db) < 30
    xau_hist: list[float] = []
    xag_hist: list[float] = []
    tips: list[tuple[str, float]] = []
    cot: list[dict[str, Any]] = _cot_rows_from_db(cot_db) if not need_cot else []
    if need_xau or need_xag or need_tips or need_fund or need_cot:
        try:
            xau_hist, xag_hist, tips, fund_nav_http, cot_http = await asyncio.wait_for(
                asyncio.gather(
                    _fetch_fx_closes("XAUUSD.FXCM", start, end) if need_xau else _empty_list(),
                    _fetch_fx_closes("XAGUSD.FXCM", start, end) if need_xag else _empty_list(),
                    _fetch_tips_10y(start, end) if need_tips else _empty_list(),
                    _fetch_fund_nav(fund_code, limit=250) if need_fund else _empty_list(),
                    _fetch_cftc_cot_gold(years=window_years) if need_cot else _empty_list(),
                ),
                timeout=10,
            )
        except asyncio.TimeoutError:
            log.warning("gold_context external gather timeout, using db-only/empty")
            xau_hist, xag_hist, tips, fund_nav_http, cot_http = [], [], [], [], []
        if need_fund and fund_nav_http:
            fund_nav = fund_nav_http
        if need_cot and cot_http:
            cot = cot_http

    # 层 1：金银比
    gs_block: dict[str, Any] = {"available": False}
    if xau_rt and xag_rt:
        ratio = round(xau_rt / xag_rt, 2)
        ratio_hist = list(dbm["gsr"]) if use_db_gsr else []
        if not ratio_hist and xau_hist and xag_hist:
            n = min(len(xau_hist), len(xag_hist))
            ratio_hist = [
                xau_hist[i] / xag_hist[i]
                for i in range(n)
                if xag_hist[i] > 0
            ]
        flag = "NORMAL"
        note = "金银比在正常区间（50-80）"
        if ratio < GS_RATIO_LOW:
            flag, note = "BUBBLE_RISK", f"金银比 {ratio} < 50：白银相对超热，常见于牛市末段"
        elif ratio > GS_RATIO_HIGH:
            flag, note = "RECESSION_SIGNAL", f"金银比 {ratio} > 80：白银工业需求弱 / 经济衰退预期"
        if use_db_gsr:
            note = f"{note}（库，{len(ratio_hist)} 样本）"
        gs_block = {
            "available": True,
            "current_ratio": ratio,
            "xau_usd": xau_rt,
            "xag_usd": xag_rt,
            "pct_in_window": _percentile_of(ratio, ratio_hist) if ratio_hist else None,
            "window_samples": len(ratio_hist),
            "flag": flag,
            "note": note,
            "basis": "XAUUSD / XAGUSD",
            "current_source": "realtime/precious-metals",
            "history_source": "db:gold_pm_daily_snapshot.gsr",
        }

    # 层 2：金价历史分位
    price_block: dict[str, Any] = {"available": False}
    xau_series = list(dbm["xau"]) if use_db_xau else list(xau_hist or [])
    if xau_rt and xau_series:
        pct = _percentile_of(xau_rt, xau_series)
        price_flag = "MID"
        if pct is not None and pct >= PCT_HIGH:
            price_flag = "HIGH"
        elif pct is not None and pct <= PCT_LOW:
            price_flag = "LOW"
        price_note = (
            f"价格 ${xau_rt:.0f} 处于 {window_years} 年窗口 {pct}% 分位"
            if pct is not None else "分位计算失败"
        )
        if use_db_xau:
            price_note = f"{price_note}（库，{len(xau_series)} 样本）"
        price_block = {
            "available": True,
            "current_usd_per_oz": xau_rt,
            "window_years": window_years,
            "window_samples": len(xau_series),
            "min": round(min(xau_series), 2),
            "max": round(max(xau_series), 2),
            "pct_in_window": pct,
            "flag": price_flag,
            "note": price_note,
        }

    # 层 3：美 10Y TIPS 实际利率
    rate_block: dict[str, Any] = {"available": False}
    tips_pairs = list(dbm["tips"]) if use_db_tips else list(tips or [])
    if tips_pairs:
        # tips sorted desc by date
        sorted_tips = sorted(tips_pairs, key=lambda x: x[0], reverse=True)
        latest_date, latest_y10 = sorted_tips[0]
        series = [v for _, v in tips_pairs]
        pct = _percentile_of(latest_y10, series)
        # 实际利率与金价负相关 → 利率高分位 = 金价压力大
        rate_flag = "MID"
        note = f"实际利率 {latest_y10}% 处于 {window_years} 年窗口 {pct}% 分位"
        if pct is not None:
            if pct >= PCT_HIGH:
                rate_flag, note = "BEARISH_FOR_GOLD", f"实际利率 {latest_y10}% 处高位（{pct}%）→ 金价中长期承压"
            elif pct <= PCT_LOW:
                rate_flag, note = "BULLISH_FOR_GOLD", f"实际利率 {latest_y10}% 处低位（{pct}%）→ 金价中长期受益"
        if use_db_tips:
            note = f"{note}（库，{len(series)} 样本）"
        rate_block = {
            "available": True,
            "as_of": latest_date,
            "tips_10y_pct": latest_y10,
            "window_years": window_years,
            "window_samples": len(series),
            "pct_in_window": pct,
            "flag": rate_flag,
            "note": note,
            "source": (
                "db:bond_curve_daily.us_tips_10y"
                if use_db_tips
                else "tushare:us_trycr (existing fallback)"
            ),
        }

    # DXY 与 gold-market-extra / macro-external 共用唯一副本。
    dxy_block: dict[str, Any] = {"available": False}
    dxy_pairs = list(dbm.get("dxy") or [])
    if dxy_pairs:
        latest_dxy_date, latest_dxy = max(dxy_pairs, key=lambda x: x[0])
        dxy_block = {
            "available": True,
            "value": latest_dxy,
            "as_of": latest_dxy_date,
            "source": "db:gold_pm_daily_snapshot.dxy",
        }

    # 层 4：001302 跟踪质量（NAV vs XAUUSD）
    corr_block: dict[str, Any] = {"available": False}
    if fund_nav and (use_db_xau or xau_hist):
        # 把 XAUUSD 转成 (date, close) 序列，date 是 trade_date YYYYMMDD
        xau_pairs: list[tuple[str, float]] = list(dbm["xau_pairs"]) if use_db_xau else []
        if not xau_pairs:
            try:
                d = await fetch_json(
                    "/api/v1/tushare/fx/daily",
                    {"ts_code": "XAUUSD.FXCM", "start_date": start, "end_date": end, "limit": 1000},
                )
                xau_pairs = [
                    (it["trade_date"], it["bid_close"])
                    for it in (d or {}).get("items") or []
                    if it.get("trade_date") and it.get("bid_close")
                ]
            except Exception:
                xau_pairs = []

        if xau_pairs and fund_nav:
            a30, b30 = _align_pct_changes(fund_nav, xau_pairs, window=30)
            a90, b90 = _align_pct_changes(fund_nav, xau_pairs, window=90)
            c30 = _correlation(a30, b30)
            c90 = _correlation(a90, b90)
            note_lines = []
            if c90 is not None:
                if c90 >= 0.85:
                    track_flag = "TIGHT"
                    note_lines.append(f"90 日相关 {c90}：跟踪紧密，近似纯实物")
                elif c90 >= 0.6:
                    track_flag = "LOOSE"
                    note_lines.append(f"90 日相关 {c90}：跟踪较松，含黄金股暴露")
                else:
                    track_flag = "WEAK"
                    note_lines.append(f"90 日相关 {c90}：跟踪偏弱，主要由其他驱动")
            else:
                track_flag = "UNAVAILABLE"
                note_lines.append("相关计算失败")
            corr_block = {
                "available": True,
                "fund_code": fund_code,
                "corr_30d": c30,
                "corr_90d": c90,
                "n_30d": len(a30),
                "n_90d": len(a90),
                "flag": track_flag,
                "note": "；".join(note_lines),
            }

    # 层 5：CFTC COT COMEX 黄金非商业净多
    cot_block: dict[str, Any] = {"available": False}
    if cot and len(cot) >= 1:
        latest = cot[0]
        prev = cot[1] if len(cot) >= 2 else None
        net_series = [c["noncomm_net"] for c in cot if c.get("noncomm_net") is not None]
        net_pct = latest.get("net_pct_in_window")
        if net_pct is None and latest.get("noncomm_net") is not None:
            net_pct = _percentile_of(latest["noncomm_net"], net_series)
        net_chg = latest.get("weekly_net_change")
        if net_chg is None and prev and latest.get("noncomm_net") is not None and prev.get("noncomm_net") is not None:
            net_chg = latest["noncomm_net"] - prev["noncomm_net"]
        cot_flag = "MID"
        if net_pct is not None and net_pct >= PCT_HIGH:
            cot_flag = "CROWDED_LONG"
            cot_note = (
                f"COMEX 非商业净多 {latest['noncomm_net']:,} 张处高位（{net_pct}%）"
                f" → 多头拥挤，反向风险升"
            )
        elif net_pct is not None and net_pct <= PCT_LOW:
            cot_flag = "WASHED_OUT"
            cot_note = (
                f"COMEX 非商业净多 {latest['noncomm_net']:,} 张处低位（{net_pct}%）"
                f" → 资金回避，逆向值博"
            )
        elif net_chg is not None:
            cot_note = (
                f"COMEX 非商业净多 {latest['noncomm_net']:,} 张"
                f"（{net_pct}% 分位 / 周变 {net_chg:+,}）"
            )
        else:
            cot_note = f"COMEX 非商业净多 {latest['noncomm_net']:,} 张（快照）"
        cot_block = {
            "available": True,
            "as_of": latest["report_date"],
            "noncomm_long": latest["noncomm_long"],
            "noncomm_short": latest["noncomm_short"],
            "noncomm_net": latest["noncomm_net"],
            "open_interest": latest["open_interest"],
            "weekly_net_change": net_chg,
            "net_pct_in_window": net_pct,
            "window_samples": latest.get("window_samples") or len(net_series),
            "flag": cot_flag,
            "note": cot_note,
        }

    # 综合 narrative
    bull_count = sum(
        1 for b, key in [(gs_block, "flag"), (rate_block, "flag"), (cot_block, "flag")]
        if b.get("available") and b.get(key) in ("BULLISH_FOR_GOLD", "RECESSION_SIGNAL", "WASHED_OUT")
    )
    bear_count = sum(
        1 for b, key in [(gs_block, "flag"), (rate_block, "flag"), (price_block, "flag"), (cot_block, "flag")]
        if b.get("available") and b.get(key) in ("BEARISH_FOR_GOLD", "BUBBLE_RISK", "HIGH", "CROWDED_LONG")
    )
    if bull_count > bear_count:
        macro = "MACRO_BULLISH"
    elif bear_count > bull_count:
        macro = "MACRO_CAUTIOUS"
    else:
        macro = "MACRO_NEUTRAL"

    interpretation = []
    for blk in (gs_block, price_block, rate_block, cot_block, corr_block):
        if blk.get("available") and blk.get("note"):
            interpretation.append(blk["note"])

    return {
        "scope": "黄金中长期分析论据：金银比 + 金价分位 + 实际利率 + 基金跟踪",
        "window_years": window_years,
        "as_of": end,
        "as_of_time": datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "gold_silver_ratio": gs_block,
        "price_percentile": price_block,
        "real_rate_tips_10y": rate_block,
        "dxy": dxy_block,
        "cftc_cot_gold": cot_block,
        "fund_tracking": corr_block,
        "summary": {
            "macro_flag": macro,
            "bull_count": bull_count,
            "bear_count": bear_count,
        },
        "interpretation": interpretation,
        "_hint": (
            "中长期价值投资视角：金银比 50-80 正常 / 价格分位 > 80 高位需谨慎 / "
            "TIPS 10Y 越低越利多金价 / 基金 90d 相关 ≥ 0.85 = 跟踪紧密"
        ),
    }
