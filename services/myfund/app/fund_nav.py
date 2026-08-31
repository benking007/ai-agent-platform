# -*- coding: utf-8 -*-
"""自选基金列表 + 单只估算 / 区间收益率 API。"""
from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from .auth import get_current_user
from .db import get_conn
from .fund_estimate import (
    DISCLAIMER,
    NAV_STALE_SECONDS,
    bare_code,
    empty_estimate,
    estimate,
    is_est_stale,
    load_nav_history,
    read_estimate_cache,
    read_estimate_cache_many,
    read_nav_cache,
    read_nav_cache_many,
    refresh_fund_row,
)
from .returns import interval_return, parse_nav_date, period_returns, to_nav_points
from .watchlist import _get_owned_group, ensure_default_group

logger = logging.getLogger(__name__)

router = APIRouter(tags=["watchlist-funds"])

_REFRESH_RUNNING = False  # 3s 轮询下只允许一个基金刷新任务在进程内运行

_ALLOWED_PERIODS = frozenset({"3m", "6m", "12m", "1y", "ytd"})
_DEFAULT_PERIODS = ("3m", "6m", "12m")

# 场内 ETF 以 type='fund' + exchange=SH/SZ 等入库，只属于自选股 tab。
# exchange 空 / OF / 其他视为场外基金，保留在自选基金列表与净值刷新路径。
OTC_FUND_EXCHANGE_SQL = (
    "AND COALESCE(exchange, '') NOT IN ('SH', 'SZ', 'XSHG', 'XSHE', 'SSE', 'SZSE')"
)


def _est_payload(est: dict | None, *, compact: bool = True) -> dict | None:
    if not est:
        return None
    if est.get("est_change_pct") is None and est.get("est_nav") is None:
        return {
            "est_change_pct": None,
            "est_nav": None,
            "est_time": est.get("est_time"),
            "strategy": est.get("strategy"),
            "disclaimer": est.get("disclaimer") or DISCLAIMER,
            "error": est.get("error"),
        }
    out = {
        "est_change_pct": est.get("est_change_pct"),
        "est_nav": est.get("est_nav"),
        "est_time": est.get("est_time"),
        "strategy": est.get("strategy"),
        "disclaimer": est.get("disclaimer") or DISCLAIMER,
        "confidence": est.get("confidence"),
        "alpha": est.get("alpha"),
        "bias": est.get("bias"),
        "bias_n": est.get("bias_n"),
    }
    if not compact:
        out["breakdown"] = est.get("breakdown")
        out["nav_prev"] = est.get("nav_prev")
        out["nav_date"] = est.get("nav_date")
        out["source"] = est.get("source")
        out["error"] = est.get("error")
    return out


def _cache_to_estimate(row: dict) -> dict:
    return {
        "code": row.get("code"),
        "name": "",
        "nav_prev": row.get("nav_prev"),
        "nav_date": None,
        "est_nav": row.get("est_nav"),
        "est_change_pct": row.get("est_change_pct"),
        "est_time": row.get("est_time"),
        "strategy": row.get("strategy"),
        "breakdown": row.get("breakdown") or {},
        "alpha": row.get("alpha"),
        "confidence": row.get("confidence"),
        "bias": row.get("bias"),
        "bias_n": row.get("bias_n"),
        "disclaimer": DISCLAIMER,
        "source": None,
        "asof": row.get("updated_at"),
        "error": None,
    }


async def refresh_fund_rows(items: list[dict]) -> dict:
    """刷新自选基金行；并发触发时直接跳过，等待下一轮轮询。"""
    global _REFRESH_RUNNING
    if not items:
        return {"refreshed": 0, "failed": 0}
    if _REFRESH_RUNNING:
        return {"refreshed": 0, "failed": 0, "skipped": True}
    _REFRESH_RUNNING = True
    stats = {"refreshed": 0, "failed": 0}
    try:
        for it in items:
            try:
                result = await refresh_fund_row(it["symbol"], name=it.get("name") or "")
                nav = result.get("nav") if isinstance(result, dict) else None
                est = result.get("est") if isinstance(result, dict) else None
                name = (est or {}).get("name") or (nav or {}).get("name") or ""
                if name and it.get("id") is not None:
                    with get_conn() as conn:
                        conn.execute(
                            "UPDATE watchlist_item SET name = ? "
                            "WHERE id = ? AND type = 'fund'",
                            (name, it["id"]),
                        )
                stats["refreshed"] += 1
            except Exception as exc:  # noqa: BLE001
                stats["failed"] += 1
                logger.warning("refresh fund %s failed: %s", it.get("symbol"), exc)
        return stats
    finally:
        _REFRESH_RUNNING = False


@router.get("/watchlist/funds")
async def list_watchlist_funds(
    group_id: Optional[int] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    with get_conn() as conn:
        if group_id is None:
            group = ensure_default_group(conn, user["id"])
            group_id = group["id"]
        else:
            _get_owned_group(conn, user["id"], group_id)
        items = conn.execute(
            f"""
            SELECT id, symbol, name, type, market, exchange, group_id
            FROM watchlist_item
            WHERE user_id = ? AND group_id = ? AND type = 'fund'
            {OTC_FUND_EXCHANGE_SQL}
            ORDER BY id
            """,
            (user["id"], group_id),
        ).fetchall()
        rows = [dict(r) for r in items]

    payload = []
    need_refresh = False
    latest = None
    refresh_src = []
    codes = [bare_code(r["symbol"]) for r in rows]
    nav_map = read_nav_cache_many(codes)
    est_map = read_estimate_cache_many(codes)
    for r in rows:
        code = bare_code(r["symbol"])
        nav = nav_map.get(code)
        est = est_map.get(code)
        nav_stale = is_est_stale((nav or {}).get("updated_at"), NAV_STALE_SECONDS)
        est_stale = is_est_stale((est or {}).get("updated_at"))
        if nav is None or est is None or nav_stale or est_stale:
            need_refresh = True
            refresh_src.append(r)
        updated = None
        if nav and nav.get("updated_at"):
            updated = nav["updated_at"]
        if est and est.get("updated_at") and (updated is None or est["updated_at"] > updated):
            updated = est["updated_at"]
        if updated and (latest is None or updated > latest):
            latest = updated
        payload.append(
            {
                "id": r["id"],
                "symbol": r["symbol"],
                "code": code,
                "name": (nav or {}).get("name") or r.get("name") or "",
                "type": "fund",
                "group_id": r["group_id"],
                "nav": (nav or {}).get("nav"),
                "nav_date": (nav or {}).get("nav_date"),
                "change": (nav or {}).get("change"),
                "change_pct": (nav or {}).get("change_pct"),
                "ret_3m": (nav or {}).get("ret_3m"),
                "ret_6m": (nav or {}).get("ret_6m"),
                "ret_12m": (nav or {}).get("ret_12m"),
                "est": _est_payload(_cache_to_estimate(est) if est else None),
                "updated_at": updated,
            }
        )

    stale = bool(rows) and need_refresh
    if stale:
        asyncio.create_task(refresh_fund_rows(refresh_src))
    return {"updated_at": latest, "stale": stale, "items": payload}


@router.get("/watchlist/funds/{code}/estimate")
async def get_fund_estimate(code: str, user: dict = Depends(get_current_user)):
    raw = bare_code(code)
    if not raw:
        raise HTTPException(status_code=400, detail="code 不能为空")
    cached = read_estimate_cache(raw)
    if cached and not is_est_stale(cached.get("updated_at")):
        est = _cache_to_estimate(cached)
        nav = read_nav_cache(raw)
        if nav:
            est["nav_prev"] = nav.get("unit_nav") or nav.get("nav") or est.get("nav_prev")
            est["nav_date"] = nav.get("nav_date")
            est["name"] = nav.get("name") or est.get("name")
        return est
    if cached and is_est_stale(cached.get("updated_at")):
        asyncio.create_task(refresh_fund_row(raw, name=(cached.get("name") or "")))
        return _cache_to_estimate(cached)
    try:
        est = await estimate(raw, write_cache=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("estimate endpoint %s: %s", raw, exc)
        est = empty_estimate(raw, error=str(exc)[:200])
    return est


def parse_return_periods(raw: str | None) -> list[str]:
    text = (raw or "").strip()
    if not text:
        return list(_DEFAULT_PERIODS)
    tokens = [t.strip().lower() for t in text.split(",") if t.strip()]
    if not tokens:
        return list(_DEFAULT_PERIODS)
    bad = [t for t in tokens if t not in _ALLOWED_PERIODS]
    if bad:
        raise HTTPException(
            status_code=400,
            detail=f"period 仅支持 {','.join(sorted(_ALLOWED_PERIODS))}，收到 {bad}",
        )
    return tokens


def build_returns_payload(
    hist: dict,
    *,
    periods: list[str],
    nav_type: str,
    as_of: date | None,
    name: str = "",
) -> dict:
    if nav_type == "fq":
        # 前复权口径直接使用 iFund 复权净值（adj_nav）；缺失时回落累计/单位净值
        field, fallback = "adj_nav", ("accum_nav", "nav", "unit_nav")
    elif nav_type == "accum":
        field, fallback = "accum_nav", ("nav", "unit_nav")
    else:
        # unit 严格只认 unit_nav（iFund 无 unit_nav 时返回 None，不回落 accum 以免误导）
        field, fallback = "unit_nav", ()
    points = to_nav_points(hist.get("rows") or [], nav_field=field, fallback=fallback)
    as_of_d = as_of or (points[-1][0] if points else None)
    rets: dict[str, float | None] = {}
    month_windows = []
    extra: list[str] = []
    for token in periods:
        if token == "ytd":
            extra.append(token)
        elif token == "1y":
            extra.append(token)
        else:
            month_windows.append(int(token[:-1]))
    if month_windows:
        batch = period_returns(points, as_of=as_of_d, months=month_windows)
        for m in month_windows:
            rets[f"{m}m"] = batch.get(f"ret_{m}m")
    for token in extra:
        if token == "1y":
            rets["1y"] = interval_return(points, as_of=as_of_d, months=12)
        elif token == "ytd" and as_of_d is not None:
            rets["ytd"] = interval_return(
                points, as_of=as_of_d, start=date(as_of_d.year, 1, 1), end=as_of_d
            )
        else:
            rets[token] = None
    return {
        "code": hist.get("code"),
        "name": name,
        "source": hist.get("source"),
        "as_of": as_of_d.isoformat() if as_of_d else None,
        "returns": rets,
    }


@router.get("/fund/{code}/returns")
async def get_fund_returns(
    code: str,
    period: str = Query(default="3m,6m,12m"),
    nav_type: str = Query(default="fq"),
    as_of: Optional[str] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    raw = bare_code(code)
    if not raw:
        raise HTTPException(status_code=400, detail="code 不能为空")
    nav_type = (nav_type or "fq").strip().lower()
    if nav_type not in {"accum", "unit", "fq"}:
        raise HTTPException(status_code=400, detail="nav_type 仅支持 fq / accum / unit")
    as_of_d = parse_nav_date(as_of) if as_of else None
    if as_of and as_of_d is None:
        raise HTTPException(status_code=400, detail="as_of 须为 YYYY-MM-DD")
    periods = parse_return_periods(period)
    hist = await load_nav_history(raw)
    cached = read_nav_cache(raw)
    name = (cached or {}).get("name") or ""
    return build_returns_payload(
        hist, periods=periods, nav_type=nav_type, as_of=as_of_d, name=name
    )
