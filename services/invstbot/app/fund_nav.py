# -*- coding: utf-8 -*-
"""自选基金列表 + 单只估算 / 区间收益率 API。"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from .asset_identity import get_asset_identity_resolver, resolve_asset_identity
from .auth import get_current_user
from .background_tasks import BackgroundTaskRejected, spawn_background_task
from .db import get_conn
from .fund_estimate import (
    DISCLAIMER,
    FundDataClient,
    _num,
    compute_nav_change,
    empty_estimate,
    estimate,
    is_est_stale,
    load_nav_history,
    read_estimate_cache,
    read_estimate_cache_many,
    read_nav_cache,
    read_nav_cache_many,
    refresh_fund_row,
    restore_estimate_policy_metadata,
)
from .fund_strategy_policy import get_fund_strategy_policy
from .market_time import BEIJING_TZ, normalize_quote_as_of, parse_market_ts
from .returns import interval_return, parse_nav_date, period_returns, to_nav_points
from .watchlist import _get_owned_group, ensure_default_group

logger = logging.getLogger(__name__)

router = APIRouter(tags=["watchlist-funds"])

_REFRESH_RUNNING = False  # 3s 轮询下只允许一个基金刷新任务在进程内运行

_ALLOWED_PERIODS = frozenset({"3m", "6m", "12m", "1y", "ytd"})
_DEFAULT_PERIODS = ("3m", "6m", "12m")

# 当日净值快照：请求时穿透 iFund，进程内短缓存避免轮询打爆上游。
_NAV_LIVE_CACHE: dict[str, tuple[float, dict]] = {}


def _fund_code(code: str) -> str:
    identity = resolve_asset_identity(code, asset_kind="fund")
    return identity.normalized_code


def _is_off_exchange_fund_item(item: dict) -> bool:
    resolver = get_asset_identity_resolver()
    identity = resolver.resolve(
        item.get("symbol") or "",
        market=item.get("market"),
        exchange=item.get("exchange"),
        asset_kind="fund",
        listing_type=resolver.listing_type_for_exchange(
            item.get("exchange"), default="off_exchange"
        ),
    )
    return identity.resolved and identity.listing_type == "off_exchange"


def clear_nav_live_cache() -> None:
    _NAV_LIVE_CACHE.clear()


def snapshot_from_ifund_payload(payload: dict | None) -> dict | None:
    """从 iFund nav 响应取最新两条，按单位净值口径算当日快照。失败返回 None。"""
    if not isinstance(payload, dict):
        return None
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        return None
    rows: list[dict] = []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        unit = it.get("unit_nav")
        if unit is None:
            unit = it.get("nav")
        accum = it.get("accum_nav")
        if accum is None:
            accum = it.get("nav")
        rows.append(
            {
                "nav_date": it.get("date") or it.get("nav_date"),
                "unit_nav": unit,
                "accum_nav": accum,
                "nav": unit,
            }
        )
    if not rows:
        return None
    rows.sort(key=lambda r: str(r.get("nav_date") or ""))
    latest_two = rows[-2:]
    change = compute_nav_change(latest_two)
    if change.get("nav") is None and change.get("nav_date") is None:
        return None
    name = payload.get("name")
    previous_accum = None
    if len(latest_two) >= 2:
        prev_row = latest_two[-2]
        previous_accum = prev_row.get("accum_nav")
        if previous_accum is None:
            previous_accum = prev_row.get("nav")
    return {
        "nav": change.get("nav"),
        "nav_date": change.get("nav_date"),
        "unit_nav": change.get("unit_nav"),
        "accum_nav": change.get("accum_nav"),
        "previous_accum": previous_accum,
        "change": change.get("change"),
        "change_pct": change.get("change_pct"),
        "nav_current": change.get("nav_current"),
        "previous_nav": change.get("previous_nav"),
        "nav_prev_deprecated": change.get("nav_prev_deprecated", True),
        "name": name or "",
    }


async def fetch_live_nav_snapshot(
    code: str,
    *,
    client: FundDataClient | None = None,
    now: float | None = None,
) -> dict | None:
    """当日快照：命中策略 TTL 内存缓存则返回；否则穿透 iFund。永不抛异常。"""
    raw = _fund_code(code)
    if not raw:
        return None
    ts = time.monotonic() if now is None else now
    nav_policy = get_fund_strategy_policy()["nav_source_policy"]
    fresh_ttl = float(nav_policy["live_cache_ttl_seconds"])
    max_stale = nav_policy["live_cache_max_stale_seconds"]
    hit = _NAV_LIVE_CACHE.get(raw)
    age = max(0.0, ts - hit[0]) if hit is not None else None

    def annotate(snapshot: dict, *, cache_age: float, stale: bool) -> dict:
        return {
            **snapshot,
            "nav_source": "ifund",
            "cache_age_seconds": int(cache_age),
            "cache_stale": stale,
            "cache_max_stale_seconds": max_stale,
        }

    if hit is not None and age is not None and age < fresh_ttl:
        return annotate(hit[1], cache_age=age, stale=False)
    snap = None
    try:
        cli = client or FundDataClient()
        payload = await cli.ifund_nav(raw, limit=2)
        snap = snapshot_from_ifund_payload(payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("live nav %s failed: %s", raw, exc)
        snap = None
    if snap is not None:
        _NAV_LIVE_CACHE[raw] = (ts, snap)
        return annotate(snap, cache_age=0.0, stale=False)
    if hit is not None and age is not None and (
        max_stale is None or age <= float(max_stale)
    ):
        return annotate(hit[1], cache_age=age, stale=True)
    return None


async def fetch_live_nav_snapshots(codes: list[str]) -> dict[str, dict]:
    """批量取当日快照（共享一个 iFund 客户端 + 60s 缓存）。"""
    uniq: list[str] = []
    seen: set[str] = set()
    for c in codes:
        raw = _fund_code(c)
        if raw and raw not in seen:
            seen.add(raw)
            uniq.append(raw)
    if not uniq:
        return {}
    client = FundDataClient()

    async def _one(code: str) -> tuple[str, dict | None]:
        return code, await fetch_live_nav_snapshot(code, client=client)

    pairs = await asyncio.gather(*(_one(c) for c in uniq), return_exceptions=True)
    out: dict[str, dict] = {}
    for item in pairs:
        if isinstance(item, Exception):
            logger.warning("live nav batch item failed: %s", item)
            continue
        code, snap = item
        if snap:
            out[code] = snap
    return out


def _est_payload(est: dict | None, *, compact: bool = True) -> dict | None:
    if not est:
        return None
    raw_est_time = est.get("est_time")
    normalized_est_time = (
        normalize_quote_as_of(raw_est_time, naive_tz=BEIJING_TZ)
        if raw_est_time
        else None
    )
    if est.get("est_change_pct") is None and est.get("est_nav") is None:
        return {
            "est_change_pct": None,
            "est_nav": None,
            "est_time": normalized_est_time,
            "strategy": est.get("strategy"),
            "disclaimer": est.get("disclaimer") or DISCLAIMER,
            "error": est.get("error"),
            "policy_version": est.get("policy_version"),
            "policy_snapshot": est.get("policy_snapshot"),
            "backtest_status": est.get("backtest_status"),
            "data_as_of": est.get("data_as_of"),
            "calendar_status": est.get("calendar_status"),
        }
    out = {
        "est_change_pct": est.get("est_change_pct"),
        "est_nav": est.get("est_nav"),
        "est_time": normalized_est_time,
        "strategy": est.get("strategy"),
        "disclaimer": est.get("disclaimer") or DISCLAIMER,
        "confidence": est.get("confidence"),
        "alpha": est.get("alpha"),
        "bias": est.get("bias"),
        "bias_n": est.get("bias_n"),
        "policy_version": est.get("policy_version"),
        "policy_snapshot": est.get("policy_snapshot"),
        "backtest_status": est.get("backtest_status"),
        "data_as_of": est.get("data_as_of"),
        "calendar_status": est.get("calendar_status"),
    }
    if not compact:
        out["breakdown"] = est.get("breakdown")
        out["nav_prev"] = est.get("nav_prev")
        out["nav_date"] = est.get("nav_date")
        out["source"] = est.get("source")
        out["error"] = est.get("error")
    return out


def _cache_to_estimate(row: dict) -> dict:
    return restore_estimate_policy_metadata({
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
    })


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


async def fetch_fund_returns_many(codes: list[str]) -> dict[str, dict]:
    """并发直读 iFund fund_details 的区间收益（蛋卷口径，唯一事实源）。

    返回 {code: {"nav_date", "ret_3m", "ret_6m", "ret_12m"}}；
    单只失败/字段缺失 → 该键缺省，调用方展示为空。2026-09-01 起替代 fund_nav_return 缓存表。
    """
    if not codes:
        return {}
    client = FundDataClient()
    unique = list(dict.fromkeys(codes))

    async def _one(code: str) -> tuple[str, dict | None]:
        try:
            detail = await client.ifund_detail(code)
        except Exception:  # noqa: BLE001 - 单只失败不影响整体
            return code, None
        if not isinstance(detail, dict):
            return code, None
        rets = {
            "ret_3m": _num(detail.get("return_3m")),
            "ret_6m": _num(detail.get("return_6m")),
            "ret_12m": _num(detail.get("return_1y")),
        }
        if not any(v is not None for v in rets.values()):
            return code, None
        return code, {"nav_date": str(detail.get("trade_date") or ""), **rets}

    results = await asyncio.gather(*(_one(c) for c in unique))
    return {code: data for code, data in results if data is not None}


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
            """
            SELECT id, symbol, name, type, market, exchange, group_id
            FROM watchlist_item
            WHERE user_id = ? AND group_id = ? AND type = 'fund'
            ORDER BY id
            """,
            (user["id"], group_id),
        ).fetchall()
        rows = [dict(r) for r in items if _is_off_exchange_fund_item(dict(r))]

    payload = []
    need_refresh = False
    latest = None
    refresh_src = []
    codes = [_fund_code(r["symbol"]) for r in rows]
    nav_map = read_nav_cache_many(codes)
    est_map = read_estimate_cache_many(codes)
    live_map = await fetch_live_nav_snapshots(codes)
    # 区间收益直读 iFund fund_details（蛋卷口径，唯一事实源）——2026-09-01 起废弃 fund_nav_return 缓存表
    ret_map = await fetch_fund_returns_many(codes)
    for r in rows:
        code = _fund_code(r["symbol"])
        cached_nav = nav_map.get(code)
        live = live_map.get(code)
        snap = live or cached_nav or {}
        rets = ret_map.get(code) or {}
        est = est_map.get(code)
        # 当日快照不再用 fund_nav_cache TTL 驱动刷新；估算仍走 3s 轮询（QDII/黄金覆盖海外盘）。
        est_stale = is_est_stale(
            (est or {}).get("updated_at"),
            strategy=(est or {}).get("strategy"),
        )
        if est is None or est_stale:
            need_refresh = True
            refresh_src.append(r)
        updated = None
        updated_dt = None
        for candidate in (
            cached_nav.get("updated_at") if cached_nav else None,
            est.get("updated_at") if est else None,
        ):
            if not candidate:
                continue
            cand_dt = parse_market_ts(candidate)
            if updated is None:
                updated, updated_dt = candidate, cand_dt
            elif cand_dt is not None and (updated_dt is None or cand_dt > updated_dt):
                updated, updated_dt = candidate, cand_dt
            elif cand_dt is None and updated_dt is None and str(candidate) > str(updated):
                updated = candidate
        if updated:
            latest_dt = parse_market_ts(latest) if latest else None
            if latest is None:
                latest = updated
            elif updated_dt is not None and (latest_dt is None or updated_dt > latest_dt):
                latest = updated
            elif updated_dt is None and latest_dt is None and str(updated) > str(latest):
                latest = updated
        payload.append(
            {
                "id": r["id"],
                "symbol": r["symbol"],
                "code": code,
                "name": (live or {}).get("name") or (cached_nav or {}).get("name") or r.get("name") or "",
                "type": "fund",
                "group_id": r["group_id"],
                "nav": snap.get("nav"),
                "nav_date": snap.get("nav_date"),
                "unit_nav": snap.get("unit_nav"),
                "accum_nav": snap.get("accum_nav"),
                "change": snap.get("change"),
                "change_pct": snap.get("change_pct"),
                "nav_current": snap.get("nav_current"),
                "previous_nav": snap.get("previous_nav"),
                "nav_prev_deprecated": True,
                "nav_source": snap.get("nav_source") or ("cache" if cached_nav else None),
                "cache_age_seconds": snap.get("cache_age_seconds"),
                "cache_stale": snap.get("cache_stale", False),
                "ret_3m": rets.get("ret_3m"),
                "ret_6m": rets.get("ret_6m"),
                "ret_12m": rets.get("ret_12m"),
                "est": _est_payload(_cache_to_estimate(est) if est else None),
                "updated_at": updated,
            }
        )

    stale = bool(rows) and need_refresh
    if stale:
        # NAV snapshots above are read inline; only the estimate cache refresh is
        # deferred, and the split API role has no background supervisor for it.
        try:
            spawn_background_task(
                refresh_fund_rows(refresh_src), name=f"fund-watchlist-refresh-{user['id']}"
            )
        except BackgroundTaskRejected:
            pass
    return {"updated_at": latest, "stale": stale, "items": payload}


@router.get("/watchlist/funds/{code}/estimate")
async def get_fund_estimate(code: str, user: dict = Depends(get_current_user)):
    raw = _fund_code(code)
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
        try:
            spawn_background_task(
                refresh_fund_row(raw, name=(cached.get("name") or "")),
                name=f"fund-estimate-refresh-{raw}",
            )
            return _cache_to_estimate(cached)
        except BackgroundTaskRejected:
            pass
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
        "source_selection": hist.get("source_selection"),
        "policy_version": hist.get("policy_version"),
        "nav_source_policy_version": hist.get("nav_source_policy_version"),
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
    raw = _fund_code(code)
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
