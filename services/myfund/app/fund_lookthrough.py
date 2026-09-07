# -*- coding: utf-8 -*-
"""自选基金穿透共享模块（sync）：三策略任务脚本共用。

数据源只读：iFund :8003（detail + holdings）与 fin-data :8000
（tushare fund/nav、fund/portfolio）。估算走 ``fund_estimate.estimate``
的 ``asyncio.run`` 桥接。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from .db import get_conn
from .fund_estimate import (
    _pct,
    bare_code,
    classify_strategy,
    empty_estimate,
    estimate,
    to_of_code,
    to_stock_symbol,
)
from .fund_strategy_policy import get_fund_strategy_policy
from .tasksdk.api import _as_float, _as_str, _norm_date, _rows
from .tasksdk.errors import DataError
from .tasksdk.fin_data_client import FinDataClient
from .tasksdk.ifund_client import IfundClient

logger = logging.getLogger("myfund.fund_lookthrough")

_CN_TZ = timezone(timedelta(hours=8))

PROFILE_FIELDS = (
    "code",
    "name",
    "strategy",
    "fund_type",
    "benchmark",
    "nav_prev",
    "nav_date",
    "position_stock",
    "position_bond",
    "position_cash",
    "top10",
    "holdings_asof",
    "est_change_pct",
    "est_time",
    "policy_version",
    "policy_snapshot",
    "backtest_status",
    "data_as_of",
    "calendar_status",
    "source",
)


def _num(value: Any) -> float | None:
    return _as_float(value)


def _hold_frac(row: Mapping[str, Any]) -> float:
    """持仓占比 → 0–1 分数。兼容百分点与小数。"""
    raw = row.get("hold_ratio")
    if raw is None:
        raw = row.get("stk_mkv_ratio")
    pct = _pct(raw)
    if pct is None:
        return 0.0
    return max(0.0, pct / 100.0)


def _norm_weights(
    profiles: Sequence[Mapping[str, Any]],
    weights: Sequence[float] | None = None,
) -> list[float]:
    n = len(profiles)
    if n == 0:
        return []
    if weights and len(weights) == n:
        vals = [float(w) for w in weights]
        total = sum(vals)
        if total > 0:
            return [w / total for w in vals]
    return [1.0 / n] * n


def _holdings_of(profile: Mapping[str, Any]) -> list[dict[str, Any]]:
    full = profile.get("holdings") or profile.get("full_holdings")
    if isinstance(full, list) and full:
        return [h for h in full if isinstance(h, dict)]
    top10 = profile.get("top10")
    if isinstance(top10, list):
        return [h for h in top10 if isinstance(h, dict)]
    return []


def _asset_code(row: Mapping[str, Any]) -> str:
    raw = (
        row.get("asset_code")
        or row.get("symbol")
        or row.get("ts_code")
        or row.get("code")
        or ""
    )
    text = str(raw).strip()
    if not text:
        return ""
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 6:
        return digits[-6:]
    if len(digits) == 5:
        return digits.zfill(5)
    return text.split(".")[0]


def list_user_funds(user_id: Any) -> list[dict[str, str]]:
    """自选基金列表 ``{code, name}``，来自 ``watchlist_item type=fund``。"""
    if user_id is None or str(user_id).strip() == "":
        return []
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return []
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT symbol, name FROM watchlist_item "
            "WHERE user_id = ? AND type = 'fund' "
            "AND COALESCE(exchange, '') NOT IN "
            "('SH', 'SZ', 'XSHG', 'XSHE', 'SSE', 'SZSE') "
            "ORDER BY id ASC",
            (uid,),
        ).fetchall()
    out: list[dict[str, str]] = []
    for row in rows:
        code = bare_code(str(row["symbol"] or ""))
        if not code:
            continue
        out.append({"code": code, "name": str(row["name"] or "")})
    return out


def estimate_sync(code: str) -> dict[str, Any]:
    """``asyncio.run(fund_estimate.estimate)`` 桥接；已在事件循环内则开线程。"""

    async def _run() -> dict[str, Any]:
        return await estimate(code)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            return asyncio.run(_run())
        except Exception as exc:  # noqa: BLE001
            logger.warning("estimate_sync failed %s: %s", code, exc)
            return empty_estimate(code, error=str(exc)[:200])

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: asyncio.run(_run())).result(timeout=60)
    except Exception as exc:  # noqa: BLE001
        logger.warning("estimate_sync threaded failed %s: %s", code, exc)
        return empty_estimate(code, error=str(exc)[:200])


def _map_holding(row: Mapping[str, Any]) -> dict[str, Any]:
    code = _asset_code(row)
    name = _as_str(row.get("name") or row.get("stk_name") or row.get("asset_name")) or ""
    return {
        "asset_code": code,
        "name": name,
        "hold_ratio": _pct(row.get("hold_ratio") if row.get("hold_ratio") is not None else row.get("stk_mkv_ratio")),
        "sw_l1": _as_str(row.get("sw_l1") or row.get("industry") or row.get("industry_name")) or "",
        "sw_l2": _as_str(row.get("sw_l2")) or "",
        "sw_l3": _as_str(row.get("sw_l3")) or "",
        "holding_type": _as_str(row.get("holding_type") or row.get("ann_date") and "stock") or "stock",
    }


def _holding_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("holdings", "items", "records", "data"):
        raw = payload.get(key)
        if isinstance(raw, list):
            return [r for r in raw if isinstance(r, dict)]
    return []


def _holdings_asof(detail: Mapping[str, Any] | None, holdings: Sequence[Mapping[str, Any]]) -> str:
    if isinstance(detail, Mapping):
        for key in ("holdings_asof", "report_date", "end_date", "quarter", "period"):
            text = _as_str(detail.get(key))
            if text:
                return text
    for row in holdings:
        for key in ("quarter", "end_date", "report_date", "ann_date"):
            text = _as_str(row.get(key))
            if text:
                if re.match(r"\d{4}Q[1-4]", text):
                    return text
                compact = text.replace("-", "")[:8]
                if len(compact) == 8 and compact.isdigit():
                    year = int(compact[:4])
                    month = int(compact[4:6])
                    qn = (month - 1) // 3 + 1
                    return f"{year}Q{qn}"
                return text
    return ""


def _position_of(
    detail: Mapping[str, Any] | None,
    key: str,
    holdings: Sequence[Mapping[str, Any]],
) -> float | None:
    if isinstance(detail, Mapping):
        n = _num(detail.get(key))
        if n is not None:
            return n
        ai = detail.get("ai") if isinstance(detail.get("ai"), dict) else {}
        n = _num(ai.get(key))
        if n is not None:
            return n
    if key == "position_stock" and holdings:
        total = sum(_pct(h.get("hold_ratio") or h.get("stk_mkv_ratio")) or 0.0 for h in holdings)
        if total > 0:
            return min(99.0, total * 1.15) if total < 80 else total
    return None


def _nav_from_tushare(code: str, http: FinDataClient) -> tuple[float | None, str | None]:
    ts = to_of_code(code)
    try:
        payload = http.get(
            "/api/v1/tushare/fund/nav",
            {"ts_code": ts, "limit": 8},
            source="/api/v1/tushare/fund/nav",
        )
    except DataError as exc:
        logger.info("tushare nav skip %s: %s", code, exc)
        return None, None
    rows = _rows(payload, "items")
    if not rows:
        return None, None
    newest = max(
        rows,
        key=lambda r: str(r.get("nav_date") or r.get("end_date") or r.get("trade_date") or ""),
    )
    nav = _num(newest.get("unit_nav") or newest.get("nav"))
    date = _norm_date(newest.get("nav_date") or newest.get("end_date") or newest.get("trade_date"))
    return nav, date


def _portfolio_rows(code: str, http: FinDataClient) -> list[dict[str, Any]]:
    ts = to_of_code(code)
    try:
        payload = http.get(
            "/api/v1/tushare/fund/portfolio",
            {"ts_code": ts, "limit": 80},
            source="/api/v1/tushare/fund/portfolio",
        )
    except DataError as exc:
        logger.info("tushare portfolio skip %s: %s", code, exc)
        return []
    return _rows(payload, "items")


def load_profile(
    code: str,
    *,
    full_holdings: bool = False,
    with_estimate: bool = True,
    ifund: IfundClient | None = None,
    client: FinDataClient | None = None,
) -> dict[str, Any]:
    """单基金穿透档案。契约见模块 ``PROFILE_FIELDS``。缺数据时降级，不抛。"""
    code = bare_code(code)
    ifund_c = ifund or IfundClient()
    http = client or FinDataClient()
    detail: dict[str, Any] = {}
    holdings_payload: Any = None
    source_bits: list[str] = []

    try:
        raw = ifund_c.detail(code)
        if isinstance(raw, dict) and (raw.get("name") or raw.get("fund_name")):
            detail = raw
            source_bits.append("ifund")
    except DataError as exc:
        logger.info("ifund detail skip %s: %s", code, exc)

    try:
        holdings_payload = ifund_c.holdings(code)
        if holdings_payload:
            source_bits.append("ifund.holdings")
    except DataError as exc:
        logger.info("ifund holdings skip %s: %s", code, exc)

    raw_holdings = _holding_rows(holdings_payload)
    if not raw_holdings and isinstance(detail.get("holdings"), list):
        raw_holdings = [h for h in detail["holdings"] if isinstance(h, dict)]

    mapped = [_map_holding(h) for h in raw_holdings]
    mapped = [h for h in mapped if h.get("asset_code") or h.get("name")]
    mapped.sort(key=lambda h: float(h.get("hold_ratio") or 0.0), reverse=True)
    top10 = mapped[:10]

    full: list[dict[str, Any]] = []
    if full_holdings:
        port = _portfolio_rows(code, http)
        if port:
            source_bits.append("tushare.portfolio")
            full = [_map_holding(h) for h in port]
            full = [h for h in full if h.get("asset_code")]
        else:
            full = list(mapped)

    name = ""
    benchmark = ""
    fund_type = ""
    ai: dict[str, Any] = {}
    if detail:
        name = str(detail.get("name") or detail.get("fund_name") or "")
        benchmark = str(detail.get("benchmark") or "")
        fund_type = str(detail.get("fund_type") or "")
        ai = detail.get("ai") if isinstance(detail.get("ai"), dict) else {}

    pos_s = _position_of(detail, "position_stock", mapped)
    pos_b = _position_of(detail, "position_bond", mapped)
    pos_c = _position_of(detail, "position_cash", mapped)
    if pos_s is None and not mapped:
        port = full or _portfolio_rows(code, http)
        if port:
            pos_s = min(
                99.0,
                sum(_num(x.get("stk_mkv_ratio") or x.get("hold_ratio")) or 0.0 for x in port[:50]),
            )

    nav_prev = _num(detail.get("nav") or detail.get("unit_nav") or detail.get("nav_unit"))
    nav_date = _norm_date(detail.get("nav_date") or detail.get("trade_date") or detail.get("date"))
    ts_nav, ts_date = _nav_from_tushare(code, http)
    if ts_nav is not None:
        nav_prev = ts_nav
        nav_date = ts_date or nav_date
        source_bits.append("tushare.nav")

    strategy = classify_strategy(
        name=name,
        fund_type=fund_type,
        ai=ai,
        benchmark=benchmark,
        holdings=mapped,
        position_stock=pos_s,
        position_bond=pos_b,
    )

    est_change_pct = None
    est_time = None
    policy_version = None
    policy_snapshot = None
    backtest_status = None
    data_as_of = None
    calendar_status = None
    if with_estimate:
        est = estimate_sync(code)
        if isinstance(est, dict):
            est_change_pct = est.get("est_change_pct")
            est_time = est.get("est_time")
            policy_version = est.get("policy_version")
            policy_snapshot = est.get("policy_snapshot")
            backtest_status = est.get("backtest_status")
            data_as_of = est.get("data_as_of")
            calendar_status = est.get("calendar_status")
            if not name:
                name = str(est.get("name") or "")
            if nav_prev is None:
                nav_prev = est.get("nav_prev")
            if not nav_date:
                nav_date = est.get("nav_date")
            if not strategy or strategy == "none":
                strategy = str(est.get("strategy") or strategy)

    asof_src = holdings_payload if isinstance(holdings_payload, dict) else detail
    holdings_asof = _holdings_asof(asof_src if isinstance(asof_src, dict) else None, raw_holdings or full)

    profile: dict[str, Any] = {
        "code": code,
        "name": name,
        "strategy": strategy,
        "fund_type": fund_type,
        "benchmark": benchmark,
        "nav_prev": nav_prev,
        "nav_date": nav_date,
        "position_stock": pos_s,
        "position_bond": pos_b,
        "position_cash": pos_c,
        "top10": top10,
        "holdings_asof": holdings_asof,
        "est_change_pct": est_change_pct,
        "est_time": est_time,
        "policy_version": policy_version,
        "policy_snapshot": policy_snapshot,
        "backtest_status": backtest_status,
        "data_as_of": data_as_of,
        "calendar_status": calendar_status,
        "source": "+".join(dict.fromkeys(source_bits)) or None,
    }
    if full_holdings:
        profile["holdings"] = full or mapped
        profile["coverage"] = "full" if full and len(full) > len(top10) else "top10"
    return profile


def industry_exposure(
    profiles: Sequence[Mapping[str, Any]],
    weights: Sequence[float] | None = None,
) -> list[dict[str, Any]]:
    """组合行业暴露：``industry_w[j] = Σ_i w_i · h_ij``（h 为分数）。"""
    ws = _norm_weights(profiles, weights)
    industry_proxies = get_fund_strategy_policy()["benchmark_proxy_registry"][
        "industry_proxies"
    ]
    agg: dict[str, dict[str, Any]] = {}
    for w, profile in zip(ws, profiles):
        by_ind: dict[str, float] = {}
        for row in _holdings_of(profile):
            ind = str(row.get("sw_l1") or "").strip() or "未分类"
            by_ind[ind] = by_ind.get(ind, 0.0) + _hold_frac(row)
        code = str(profile.get("code") or "")
        name = str(profile.get("name") or "")
        for ind, h_ij in by_ind.items():
            contrib = w * h_ij
            item = agg.setdefault(
                ind,
                {
                    "industry": ind,
                    "weight": 0.0,
                    "funds": [],
                    "proxy": industry_proxies.get(ind),
                },
            )
            item["weight"] += contrib
            label = f"{name} {code}".strip() or code
            if label and label not in item["funds"]:
                item["funds"].append(label)
    out = sorted(agg.values(), key=lambda x: -float(x["weight"]))
    for item in out:
        item["weight"] = round(float(item["weight"]), 6)
        item["weight_pct"] = round(float(item["weight"]) * 100.0, 4)
    return out


def stock_exposure(
    profiles: Sequence[Mapping[str, Any]],
    weights: Sequence[float] | None = None,
) -> list[dict[str, Any]]:
    """穿透个股暴露：``stock_w[k] = Σ_i w_i · hold_ratio_{i,k}``。"""
    ws = _norm_weights(profiles, weights)
    agg: dict[str, dict[str, Any]] = {}
    for w, profile in zip(ws, profiles):
        code = str(profile.get("code") or "")
        fname = str(profile.get("name") or "")
        label = f"{fname} {code}".strip() or code
        for row in _holdings_of(profile):
            asset = _asset_code(row)
            if not asset:
                continue
            contrib = w * _hold_frac(row)
            item = agg.setdefault(
                asset,
                {
                    "asset_code": asset,
                    "name": str(row.get("name") or ""),
                    "weight": 0.0,
                    "fund_count": 0,
                    "funds": [],
                    "sw_l1": str(row.get("sw_l1") or ""),
                    "symbol": to_stock_symbol(asset),
                },
            )
            item["weight"] += contrib
            if label and label not in item["funds"]:
                item["funds"].append(label)
                item["fund_count"] = len(item["funds"])
            if not item.get("name") and row.get("name"):
                item["name"] = row.get("name")
    out = sorted(agg.values(), key=lambda x: -float(x["weight"]))
    for item in out:
        item["weight"] = round(float(item["weight"]), 6)
        item["weight_pct"] = round(float(item["weight"]) * 100.0, 4)
    return out


def overlap_matrix(profiles: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """基金两两重叠：余弦 + Jaccard + 共持列表。上三角，跳过自比较。"""
    vecs: list[dict[str, float]] = []
    sets: list[set[str]] = []
    labels: list[tuple[str, str]] = []
    for profile in profiles:
        weights: dict[str, float] = {}
        names: set[str] = set()
        for row in _holdings_of(profile):
            asset = _asset_code(row)
            if not asset:
                continue
            weights[asset] = weights.get(asset, 0.0) + _hold_frac(row)
            names.add(asset)
        vecs.append(weights)
        sets.append(names)
        labels.append((str(profile.get("code") or ""), str(profile.get("name") or "")))

    def _cosine(a: Mapping[str, float], b: Mapping[str, float]) -> float:
        keys = set(a) | set(b)
        if not keys:
            return 0.0
        dot = sum(a.get(k, 0.0) * b.get(k, 0.0) for k in keys)
        na = math.sqrt(sum(v * v for v in a.values()))
        nb = math.sqrt(sum(v * v for v in b.values()))
        if na <= 0 or nb <= 0:
            return 0.0
        return dot / (na * nb)

    out: list[dict[str, Any]] = []
    n = len(profiles)
    for i in range(n):
        for j in range(i + 1, n):
            inter = sets[i] & sets[j]
            union = sets[i] | sets[j]
            jaccard = (len(inter) / len(union)) if union else 0.0
            out.append(
                {
                    "a": labels[i][0],
                    "a_name": labels[i][1],
                    "b": labels[j][0],
                    "b_name": labels[j][1],
                    "cosine": round(_cosine(vecs[i], vecs[j]), 6),
                    "jaccard": round(jaccard, 6),
                    "shared_count": len(inter),
                    "shared": sorted(inter),
                }
            )
    out.sort(key=lambda x: -float(x["cosine"]))
    return out


def concentration(
    profiles: Sequence[Mapping[str, Any]],
    weights: Sequence[float] | None = None,
) -> dict[str, Any]:
    """集中度：单基金 top10 占比 + 组合行业 HHI + 个股 CR5/CR10。"""
    funds: list[dict[str, Any]] = []
    for profile in profiles:
        top10 = [h for h in (profile.get("top10") or []) if isinstance(h, dict)]
        p10 = sum(_hold_frac(h) for h in top10[:10])
        funds.append(
            {
                "code": profile.get("code"),
                "name": profile.get("name"),
                "top10_ratio": round(p10, 6),
                "top10_pct": round(p10 * 100.0, 4),
                "holdings_asof": profile.get("holdings_asof"),
            }
        )
    industries = industry_exposure(profiles, weights)
    hhi = sum(float(item["weight"]) ** 2 for item in industries) * 10000.0
    stocks = stock_exposure(profiles, weights)
    cr5 = sum(float(s["weight"]) for s in stocks[:5])
    cr10 = sum(float(s["weight"]) for s in stocks[:10])
    return {
        "funds": funds,
        "port_hhi": round(hhi, 4),
        "cr5": round(cr5, 6),
        "cr10": round(cr10, 6),
        "industry_count": len(industries),
        "stock_count": len(stocks),
    }


def port_weighted_estimate(
    profiles: Sequence[Mapping[str, Any]],
    weights: Sequence[float] | None = None,
) -> dict[str, Any]:
    """组合加权估算。v1 等权；``confidence < 0.5`` 或 ``strategy=none`` 剔除。"""
    usable: list[tuple[Mapping[str, Any], float]] = []
    skipped: list[str] = []
    raw_w = list(weights) if weights and len(weights) == len(profiles) else None
    for idx, profile in enumerate(profiles):
        pct = profile.get("est_change_pct")
        strategy = str(profile.get("strategy") or "")
        conf = profile.get("confidence")
        if pct is None or strategy == "none" or (conf is not None and float(conf) < 0.5):
            skipped.append(str(profile.get("code") or idx))
            continue
        w = float(raw_w[idx]) if raw_w else 1.0
        usable.append((profile, w))
    if not usable:
        return {
            "port_est_pct": None,
            "n": len(profiles),
            "n_usable": 0,
            "weight_mode": "equal" if not weights else "custom",
            "skipped": skipped,
        }
    total_w = sum(w for _, w in usable) or 1.0
    port = sum(float(p["est_change_pct"]) * (w / total_w) for p, w in usable)
    return {
        "port_est_pct": round(port, 4),
        "n": len(profiles),
        "n_usable": len(usable),
        "weight_mode": "equal" if not weights else "custom",
        "skipped": skipped,
    }


def _parse_iso(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def decide_alert(
    now: datetime,
    direction: str | None,
    state: Mapping[str, Any] | None,
    cooldown_minutes: int = 120,
) -> tuple[bool, dict[str, Any]]:
    """估算预警防抖：首次即报 / 同方向冷却 / 方向反转立即报。

    ``direction`` 为 ``up`` / ``down`` / ``None``（未突破）。
    返回 ``(should_notify, new_state)``。
    """
    prev = dict(state or {})
    now_iso = now.isoformat()
    if direction not in {"up", "down"}:
        return False, prev

    last_dir = prev.get("last_notify_dir")
    cooling_until = _parse_iso(prev.get("cooling_until"))
    new_state = {
        "last_breach_at": now_iso,
        "last_notify_dir": last_dir,
        "cooling_until": prev.get("cooling_until"),
        "streak": int(prev.get("streak") or 0) + 1,
    }
    until = now + timedelta(minutes=max(int(cooldown_minutes), 0))

    if last_dir and direction != last_dir:
        new_state.update(
            {
                "last_notify_dir": direction,
                "cooling_until": until.isoformat(),
                "streak": 1,
            }
        )
        return True, new_state

    if not last_dir:
        new_state.update(
            {
                "last_notify_dir": direction,
                "cooling_until": until.isoformat(),
                "streak": 1,
            }
        )
        return True, new_state

    if cooling_until is not None:
        cool = cooling_until
        if cool.tzinfo is None and now.tzinfo is not None:
            cool = cool.replace(tzinfo=now.tzinfo)
        elif cool.tzinfo is not None and now.tzinfo is None:
            now = now.replace(tzinfo=cool.tzinfo)
        if now < cool:
            return False, new_state

    new_state.update(
        {
            "last_notify_dir": direction,
            "cooling_until": until.isoformat(),
        }
    )
    return True, new_state


def in_a_share_session(now: datetime | None = None) -> bool:
    """交易日盘中 09:30–15:00（含午休）。周末直接否。"""
    ts = now or datetime.now(_CN_TZ)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=_CN_TZ)
    local = ts.astimezone(_CN_TZ)
    if local.weekday() >= 5:
        return False
    hm = local.hour * 100 + local.minute
    return 930 <= hm <= 1500


def load_alert_state(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            obj = json.loads(fh.read())
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_alert_state(path: str, state: Mapping[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(state), ensure_ascii=False, indent=2) + "\n")


def style_drift(profiles: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """名称/主题宣称 vs 实际行业持仓。缺行业数据时该项 ``unable``。"""
    out: list[dict[str, Any]] = []
    for profile in profiles:
        name = str(profile.get("name") or "")
        strategy = str(profile.get("strategy") or "")
        by_ind: dict[str, float] = {}
        for row in _holdings_of(profile):
            ind = str(row.get("sw_l1") or "").strip()
            if not ind:
                continue
            by_ind[ind] = by_ind.get(ind, 0.0) + _hold_frac(row)
        if not by_ind:
            out.append(
                {
                    "code": profile.get("code"),
                    "name": name,
                    "status": "unable",
                    "reason": "无行业持仓，无法判定",
                }
            )
            continue
        top_ind, top_w = max(by_ind.items(), key=lambda kv: kv[1])
        claimed = ""
        for token in (
            "白酒",
            "医药",
            "银行",
            "证券",
            "新能源",
            "消费",
            "芯片",
            "人工智能",
            "军工",
            "地产",
            "传媒",
            "食品饮料",
            "电子",
            "计算机",
        ):
            if token in name:
                claimed = token
                break
        drifted = False
        if strategy == "sector" and top_w < 0.60:
            drifted = True
        if claimed and claimed not in top_ind and top_w < 0.60:
            drifted = True
        out.append(
            {
                "code": profile.get("code"),
                "name": name,
                "status": "drift" if drifted else "ok",
                "claimed": claimed or strategy,
                "actual_industry": top_ind,
                "actual_weight": round(top_w, 6),
                "threshold": 0.60,
            }
        )
    return out


def sw_index_map() -> dict[str, str]:
    """申万一级 → 代理指数代码（盘前行情兜底）。"""
    return dict(
        get_fund_strategy_policy()["benchmark_proxy_registry"]["industry_proxies"]
    )
