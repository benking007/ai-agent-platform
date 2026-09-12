"""/api/v1/composite/industry-valuation — 申万行业成分股估值快照。

与 industry-dossier 的指数级 PE/PB 不同，本模块按申万行业成分股逐只
取 daily_basic，聚合成行业内 PE_TTM/PB 分布，并提供个股行业分位。
"""

from __future__ import annotations

import asyncio
import math
import time
from datetime import datetime, timedelta
from typing import Any

import httpx
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.error_contract import value_error_body

from ._fetchers import fetch_json

router = APIRouter()

VALID_LEVELS = {"L1", "L2", "L3"}
DAILY_BASIC_TTL_S = 60
MEMBER_TTL_S = 5 * 60
CLASSIFY_TTL_S = 5 * 60

_daily_basic_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_member_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
_member_by_stock_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_classify_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

_daily_basic_lock = asyncio.Lock()
_member_lock = asyncio.Lock()
_classify_lock = asyncio.Lock()


class InputError(ValueError):
    def __init__(
        self,
        code: str,
        detail: str,
        *,
        status_code: int = 400,
        extras: dict[str, Any] | None = None,
    ):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status_code = status_code
        self.extras = dict(extras or {})


class UpstreamError(RuntimeError):
    def __init__(self, code: str, detail: str, *, status_code: int = 503):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status_code = status_code


def _normalize_level(raw: str | None) -> str:
    level = (raw or "L1").strip().upper()
    if level not in VALID_LEVELS:
        raise InputError(
            "bad_level",
            f"level 必须是 {'/'.join(sorted(VALID_LEVELS))}",
        )
    return level


def _normalize_ind(raw: str | None) -> str:
    code = (raw or "").strip().upper()
    if not code:
        return ""
    if "." in code:
        return code
    return f"{code}.SI"


def _normalize_date(raw: str | None) -> str:
    date = (raw or "").strip().replace("-", "")
    if not date:
        return ""
    if len(date) != 8 or not date.isdigit():
        raise InputError("bad_date", "date 必须是 YYYYMMDD 或 YYYY-MM-DD")
    return date


def _normalize_ts_code(raw: str) -> str:
    code = (raw or "").strip().upper()
    if not code:
        raise InputError("missing_ts_code", "ts_code 必填")
    if "." in code:
        return code
    if code.startswith("6"):
        return f"{code}.SH"
    if code.startswith(("0", "3")):
        return f"{code}.SZ"
    if code.startswith(("4", "8", "9")):
        return f"{code}.BJ"
    raise InputError("bad_ts_code", "无法判断交易所，请传完整代码如 000426.SZ")


def _level_code_field(level: str) -> str:
    return {"L1": "l1_code", "L2": "l2_code", "L3": "l3_code"}[level]


def _level_name_field(level: str) -> str:
    return {"L1": "l1_name", "L2": "l2_name", "L3": "l3_name"}[level]


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None:
        return None
    return round(value, digits)


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return xs[lo]
    return xs[lo] * (hi - pos) + xs[hi] * (pos - lo)


def _field_stats(rows: list[dict[str, Any]], field: str) -> dict[str, Any]:
    values = [
        v for v in (_as_float(row.get(field)) for row in rows)
        if v is not None and v > 0
    ]
    if not values:
        return {
            "median": None,
            "mean": None,
            "p25": None,
            "p75": None,
            "min": None,
            "max": None,
            "count": 0,
        }
    return {
        "median": _round(_quantile(values, 0.50)),
        "mean": _round(sum(values) / len(values)),
        "p25": _round(_quantile(values, 0.25)),
        "p75": _round(_quantile(values, 0.75)),
        "min": _round(min(values)),
        "max": _round(max(values)),
        "count": len(values),
    }


def _total_mv_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    values = [
        v for v in (_as_float(row.get("total_mv")) for row in rows)
        if v is not None and v > 0
    ]
    if not values:
        return {"sum": None, "median": None}
    return {
        "sum": _round(sum(values), 2),
        "median": _round(_quantile(values, 0.50), 2),
    }


def _compact_stock(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "ts_code": row.get("ts_code"),
        "name": row.get("name"),
        "pe_ttm": _round(_as_float(row.get("pe_ttm"))),
        "pb": _round(_as_float(row.get("pb"))),
    }


def _percentile(value: float | None, values: list[float]) -> float | None:
    if value is None or value <= 0 or not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return 0.0
    less = sum(1 for v in xs if v < value)
    pct = less / (len(xs) - 1) * 100
    return round(max(0.0, min(100.0, pct)), 1)


def _valuation_label(percentile: float | None) -> str:
    if percentile is None:
        return "数据不足"
    if percentile < 20:
        return "偏低"
    if percentile < 40:
        return "中等偏低"
    if percentile < 60:
        return "中位附近"
    if percentile < 80:
        return "中等偏高"
    return "偏贵"


def _format_fetch_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            body = exc.response.json()
            if isinstance(body, dict) and body.get("error"):
                return str(body["error"])
        except Exception:
            pass
        return f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"
    return str(exc)[:300]


def _candidate_weekdays(days: int = 10) -> list[str]:
    today = datetime.now()
    out: list[str] = []
    for back in range(days):
        d = today - timedelta(days=back)
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
    return out


async def _fetch_sw_classify(level: str) -> list[dict[str, Any]]:
    now = time.monotonic()
    async with _classify_lock:
        hit = _classify_cache.get(level)
        if hit and hit[0] > now:
            return hit[1]

    try:
        data = await fetch_json(
            "/api/v1/tushare/index/classify",
            {"level": level, "src": "SW2021", "limit": 5000},
        )
    except Exception as exc:  # noqa: BLE001
        raise UpstreamError(
            "classify_unavailable",
            _format_fetch_error(exc),
        ) from exc

    items = (data or {}).get("items") or []
    rows = [
        {
            "ts_code": it.get("index_code") or it.get("ts_code"),
            "name": it.get("industry_name") or it.get("name"),
            "level": it.get("level") or level,
        }
        for it in items
        if it.get("index_code") or it.get("ts_code")
    ]
    async with _classify_lock:
        _classify_cache[level] = (time.monotonic() + CLASSIFY_TTL_S, rows)
    return rows


async def _resolve_industry(
    *,
    ind: str,
    keyword: str,
    level: str,
) -> tuple[str, str | None]:
    code = _normalize_ind(ind)
    kw = (keyword or "").strip()
    if bool(code) == bool(kw):
        raise InputError(
            "bad_subject",
            "ind 和 keyword 必须二选一",
            extras={
                "hint": (
                    "ind 与 keyword 必须二选一；keyword 用更短词，"
                    "或改用 ?ind=<申万代码如 801080.SI>"
                ),
            },
        )
    if code:
        name = None
        try:
            for row in await _fetch_sw_classify(level):
                if row.get("ts_code") == code:
                    name = row.get("name")
                    break
        except UpstreamError:
            name = None
        return code, name

    rows = await _fetch_sw_classify(level)
    hits = [row for row in rows if kw in (row.get("name") or "")]
    if not hits:
        raise InputError(
            "keyword_no_match",
            "未在申万行业分类中匹配到 keyword，尝试更短关键词或使用 ind",
            status_code=404,
            extras={
                "hint": "改用 ?ind=<申万代码> 或更短关键词；口径为申万行业分类",
            },
        )

    def _rank(row: dict[str, Any]) -> tuple[int, int]:
        name = row.get("name") or ""
        return (0 if name == kw else 1, len(name))

    hits.sort(key=_rank)
    return hits[0]["ts_code"], hits[0].get("name")


async def _fetch_members(level: str, code: str) -> list[dict[str, Any]]:
    key = (level, code)
    now = time.monotonic()
    async with _member_lock:
        hit = _member_cache.get(key)
        if hit and hit[0] > now:
            return hit[1]

    params = {_level_code_field(level): code, "is_new": "Y", "limit": 10000}
    try:
        data = await fetch_json("/api/v1/tushare/index/member/sw", params)
    except Exception as exc:  # noqa: BLE001
        raise UpstreamError(
            "industry_members_unavailable",
            _format_fetch_error(exc),
        ) from exc

    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for row in (data or {}).get("items") or []:
        ts_code = row.get("ts_code")
        if not ts_code or ts_code in seen:
            continue
        seen.add(ts_code)
        rows.append(row)

    async with _member_lock:
        _member_cache[key] = (time.monotonic() + MEMBER_TTL_S, rows)
    return rows


async def _fetch_member_by_stock(ts_code: str) -> dict[str, Any]:
    now = time.monotonic()
    async with _member_lock:
        hit = _member_by_stock_cache.get(ts_code)
        if hit and hit[0] > now:
            return hit[1]

    try:
        data = await fetch_json(
            "/api/v1/tushare/index/member/sw",
            {"ts_code": ts_code, "is_new": "Y", "limit": 10},
        )
    except Exception as exc:  # noqa: BLE001
        raise UpstreamError(
            "stock_industry_unavailable",
            _format_fetch_error(exc),
        ) from exc

    items = (data or {}).get("items") or []
    if not items:
        raise InputError(
            "stock_industry_not_found",
            f"未找到 {ts_code} 的申万行业归属",
            status_code=404,
        )
    row = items[0]
    async with _member_lock:
        _member_by_stock_cache[ts_code] = (time.monotonic() + MEMBER_TTL_S, row)
    return row


async def _fetch_stock_basic(ts_code: str) -> dict[str, Any]:
    try:
        data = await fetch_json(
            "/api/v1/tushare/stock/basic",
            {"ts_code": ts_code, "limit": 1},
        )
    except Exception:
        return {}
    items = (data or {}).get("items") or []
    return items[0] if items else {}


async def _trade_date_candidates() -> list[str]:
    end = datetime.now()
    start = end - timedelta(days=14)
    try:
        data = await fetch_json(
            "/api/v1/tushare/stock/trade-cal",
            {
                "exchange": "SSE",
                "start_date": start.strftime("%Y%m%d"),
                "end_date": end.strftime("%Y%m%d"),
                "is_open": 1,
                "limit": 30,
            },
        )
        dates = [
            str(row.get("cal_date") or row.get("trade_date") or "")
            for row in (data or {}).get("items") or []
        ]
        dates = sorted({d for d in dates if len(d) == 8 and d.isdigit()}, reverse=True)
        if dates:
            return dates
    except Exception:
        pass
    return _candidate_weekdays()


async def _fetch_daily_basic_for_date(trade_date: str) -> list[dict[str, Any]]:
    now = time.monotonic()
    async with _daily_basic_lock:
        hit = _daily_basic_cache.get(trade_date)
        if hit and hit[0] > now:
            return hit[1]

    try:
        data = await fetch_json(
            "/api/v1/tushare/stock/daily-basic",
            {
                "trade_date": trade_date,
                "limit": 6000,
                "fields": "ts_code,trade_date,close,pe_ttm,pb,total_mv",
            },
        )
    except Exception as exc:  # noqa: BLE001
        raise UpstreamError(
            "daily_basic_unavailable",
            _format_fetch_error(exc),
        ) from exc

    rows = (data or {}).get("items") or []
    async with _daily_basic_lock:
        _daily_basic_cache[trade_date] = (time.monotonic() + DAILY_BASIC_TTL_S, rows)
    return rows


async def _fetch_daily_basic(date: str) -> tuple[str, list[dict[str, Any]]]:
    requested = _normalize_date(date)
    if requested:
        rows = await _fetch_daily_basic_for_date(requested)
        return requested, rows

    last_empty: list[str] = []
    for trade_date in await _trade_date_candidates():
        rows = await _fetch_daily_basic_for_date(trade_date)
        if rows:
            return trade_date, rows
        last_empty.append(trade_date)

    raise UpstreamError(
        "daily_basic_empty",
        f"最近交易日无 daily_basic 数据，已尝试: {', '.join(last_empty[:5])}",
    )


def _merge_member_daily(
    members: list[dict[str, Any]],
    daily_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    member_by_code = {row.get("ts_code"): row for row in members if row.get("ts_code")}
    daily_by_code = {row.get("ts_code"): row for row in daily_rows if row.get("ts_code")}
    out: list[dict[str, Any]] = []
    for ts_code, member in member_by_code.items():
        daily = daily_by_code.get(ts_code)
        if not daily:
            continue
        merged = dict(daily)
        merged["name"] = member.get("name") or daily.get("name")
        out.append(merged)
    return out


def _industry_name_from_members(
    *,
    level: str,
    code: str,
    fallback_name: str | None,
    members: list[dict[str, Any]],
) -> str | None:
    if fallback_name:
        return fallback_name
    code_field = _level_code_field(level)
    name_field = _level_name_field(level)
    for row in members:
        if row.get(code_field) == code and row.get(name_field):
            return row.get(name_field)
    return None


def _aggregate_snapshot(
    *,
    code: str,
    name: str | None,
    level: str,
    members: list[dict[str, Any]],
    daily_rows: list[dict[str, Any]],
    trade_date: str,
) -> dict[str, Any]:
    valuation_rows = _merge_member_daily(members, daily_rows)
    pe_rows = [
        row for row in valuation_rows
        if (pe := _as_float(row.get("pe_ttm"))) is not None and pe > 0
    ]
    cheapest = sorted(pe_rows, key=lambda row: _as_float(row.get("pe_ttm")) or math.inf)[:5]
    dearest = sorted(pe_rows, key=lambda row: _as_float(row.get("pe_ttm")) or -math.inf, reverse=True)[:5]

    industry_name = _industry_name_from_members(
        level=level,
        code=code,
        fallback_name=name,
        members=members,
    )
    return {
        "industry": {
            "ts_code": code,
            "name": industry_name,
            "level": level,
            "stock_count": len(members),
        },
        "valuation": {
            "pe_ttm": _field_stats(valuation_rows, "pe_ttm"),
            "pb": _field_stats(valuation_rows, "pb"),
            "total_mv": _total_mv_stats(valuation_rows),
        },
        "top5_cheapest": [_compact_stock(row) for row in cheapest],
        "top5_dearest": [_compact_stock(row) for row in dearest],
        "date": trade_date,
    }


async def _build_industry_valuation(
    *,
    ind: str,
    keyword: str,
    date: str,
    level: str,
) -> dict[str, Any]:
    resolved_level = _normalize_level(level)
    code, name = await _resolve_industry(ind=ind, keyword=keyword, level=resolved_level)
    members_task = _fetch_members(resolved_level, code)
    daily_task = _fetch_daily_basic(date)
    members, (trade_date, daily_rows) = await asyncio.gather(members_task, daily_task)
    if not members:
        raise InputError(
            "industry_members_empty",
            f"申万行业 {code} 未返回当前成分股",
            status_code=404,
        )
    return _aggregate_snapshot(
        code=code,
        name=name,
        level=resolved_level,
        members=members,
        daily_rows=daily_rows,
        trade_date=trade_date,
    )


def _sector_from_member(member: dict[str, Any]) -> dict[str, Any]:
    def _one(level: str) -> dict[str, Any]:
        return {
            "ts_code": member.get(_level_code_field(level)),
            "name": member.get(_level_name_field(level)),
        }

    return {"L1": _one("L1"), "L2": _one("L2"), "L3": _one("L3")}


def _sector_summary(snapshot: dict[str, Any]) -> dict[str, Any]:
    industry = snapshot["industry"]
    valuation = snapshot["valuation"]
    cheapest = snapshot["top5_cheapest"][0] if snapshot["top5_cheapest"] else None
    dearest = snapshot["top5_dearest"][0] if snapshot["top5_dearest"] else None
    return {
        "ts_code": industry.get("ts_code"),
        "name": industry.get("name"),
        "stock_count": industry.get("stock_count"),
        "pe_median": valuation["pe_ttm"].get("median"),
        "pe_p25": valuation["pe_ttm"].get("p25"),
        "pe_p75": valuation["pe_ttm"].get("p75"),
        "pb_median": valuation["pb"].get("median"),
        "cheapest_stock": cheapest,
        "dearest_stock": dearest,
    }


def _interpretation(pe_pct: float | None, pb_pct: float | None) -> str:
    pe_text = (
        "PE 数据不足"
        if pe_pct is None
        else f"PE 处于行业前 {pe_pct:.0f}%（{_valuation_label(pe_pct)}）"
    )
    pb_text = (
        "PB 数据不足"
        if pb_pct is None
        else f"PB 处于行业前 {pb_pct:.0f}%（{_valuation_label(pb_pct)}）"
    )
    return f"{pe_text}，{pb_text}"


def _error_response(exc: Exception) -> JSONResponse:
    if isinstance(exc, (InputError, UpstreamError)):
        extras = getattr(exc, "extras", None) or {}
        if extras:
            body = value_error_body(
                exc.code,
                exc.detail,
                supported=extras.get("supported"),
                did_you_mean=extras.get("did_you_mean"),
                hint=extras.get("hint"),
                extra={"detail": exc.detail},
            )
        else:
            body = {"error": exc.code, "detail": exc.detail}
        return JSONResponse(
            status_code=exc.status_code,
            content=body,
        )
    return JSONResponse(
        status_code=500,
        content={"error": "industry_valuation_internal_error"},
    )


@router.get("/industry-valuation")
async def industry_valuation(
    ind: str = Query("", description="申万代码，如 801080.SI；与 keyword 二选一"),
    keyword: str = Query("", description="行业关键词，如 半导体；与 ind 二选一"),
    date: str = Query("", description="交易日 YYYYMMDD；默认最近有 daily_basic 的交易日"),
    level: str = Query("L1", description="申万层级：L1 / L2 / L3"),
):
    """单行业成分股估值聚合。"""
    try:
        return await _build_industry_valuation(
            ind=ind,
            keyword=keyword,
            date=date,
            level=level,
        )
    except Exception as exc:  # noqa: BLE001
        return _error_response(exc)


@router.get("/industry-valuation/rank")
async def industry_valuation_rank(
    ts_code: str = Query(..., description="A 股代码，如 000426.SZ 或 000426"),
    date: str = Query("", description="交易日 YYYYMMDD；默认最近有 daily_basic 的交易日"),
):
    """个股在申万 L1 行业内的 PE_TTM/PB 估值分位。"""
    try:
        stock_code = _normalize_ts_code(ts_code)
        member = await _fetch_member_by_stock(stock_code)
        stock_basic_task = _fetch_stock_basic(stock_code)
        members_task = _fetch_members("L1", member.get("l1_code") or "")
        daily_task = _fetch_daily_basic(date)
        stock_basic, members, (trade_date, daily_rows) = await asyncio.gather(
            stock_basic_task,
            members_task,
            daily_task,
        )
        if not members:
            raise InputError(
                "industry_members_empty",
                f"申万行业 {member.get('l1_code')} 未返回当前成分股",
                status_code=404,
            )

        snapshot = _aggregate_snapshot(
            code=member.get("l1_code"),
            name=member.get("l1_name"),
            level="L1",
            members=members,
            daily_rows=daily_rows,
            trade_date=trade_date,
        )
        daily_by_code = {row.get("ts_code"): row for row in daily_rows if row.get("ts_code")}
        stock_daily = daily_by_code.get(stock_code) or {}
        stock_pe = _as_float(stock_daily.get("pe_ttm"))
        stock_pb = _as_float(stock_daily.get("pb"))
        valuation_rows = _merge_member_daily(members, daily_rows)
        pe_values = [
            v for v in (_as_float(row.get("pe_ttm")) for row in valuation_rows)
            if v is not None and v > 0
        ]
        pb_values = [
            v for v in (_as_float(row.get("pb")) for row in valuation_rows)
            if v is not None and v > 0
        ]
        pe_pct = _percentile(stock_pe, pe_values)
        pb_pct = _percentile(stock_pb, pb_values)
        sector_stats = {
            "pe_median": snapshot["valuation"]["pe_ttm"].get("median"),
            "pb_median": snapshot["valuation"]["pb"].get("median"),
            "stock_count": snapshot["industry"].get("stock_count"),
        }
        stock_name = member.get("name") or stock_basic.get("name")
        return {
            "stock": {"ts_code": stock_code, "name": stock_name},
            "sector": _sector_from_member(member),
            "rank_level": "L1",
            "pe_ttm": _round(stock_pe),
            "pb": _round(stock_pb),
            "sector_stats": sector_stats,
            "pe_percentile": pe_pct,
            "pb_percentile": pb_pct,
            "interpretation": _interpretation(pe_pct, pb_pct),
            "date": trade_date,
        }
    except Exception as exc:  # noqa: BLE001
        return _error_response(exc)


@router.get("/industry-valuation/summary")
async def industry_valuation_summary(
    date: str = Query("", description="交易日 YYYYMMDD；默认最近有 daily_basic 的交易日"),
    level: str = Query("L1", description="申万层级：L1 / L2 / L3，默认 L1"),
):
    """全申万行业估值速览，按 PE_TTM 中位数从低到高排序。"""
    try:
        resolved_level = _normalize_level(level)
        sectors = await _fetch_sw_classify(resolved_level)
        if not sectors:
            raise UpstreamError(
                "classify_empty",
                f"申万 {resolved_level} 分类为空",
            )
        trade_date, daily_rows = await _fetch_daily_basic(date)
        sem = asyncio.Semaphore(8)

        async def _one(sector: dict[str, Any]) -> dict[str, Any]:
            async with sem:
                members = await _fetch_members(resolved_level, sector["ts_code"])
            snapshot = _aggregate_snapshot(
                code=sector["ts_code"],
                name=sector.get("name"),
                level=resolved_level,
                members=members,
                daily_rows=daily_rows,
                trade_date=trade_date,
            )
            return _sector_summary(snapshot)

        results = await asyncio.gather(*(_one(sector) for sector in sectors), return_exceptions=True)
        sector_rows: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for sector, result in zip(sectors, results):
            if isinstance(result, Exception):
                errors.append({
                    "ts_code": sector.get("ts_code"),
                    "name": sector.get("name"),
                    "error": _format_fetch_error(result),
                })
            else:
                sector_rows.append(result)

        if not sector_rows:
            raise UpstreamError(
                "summary_unavailable",
                "所有行业估值聚合均失败",
            )
        sector_rows.sort(key=lambda row: (row.get("pe_median") is None, row.get("pe_median") or 0))
        pe_values = [
            row["pe_median"] for row in sector_rows
            if row.get("pe_median") is not None
        ]
        out: dict[str, Any] = {
            "date": trade_date,
            "level": resolved_level,
            "sectors": sector_rows,
            "pe_range": {
                "min": min(pe_values) if pe_values else None,
                "max": max(pe_values) if pe_values else None,
            },
            "sorted_by": "pe_median_asc",
        }
        if errors:
            out["_errors"] = errors[:10]
        return out
    except Exception as exc:  # noqa: BLE001
        return _error_response(exc)
