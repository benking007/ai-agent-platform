"""OnePage 同业对比 + 行业分位（短缓存，不阻塞首屏评分）。

数据源：``/api/v1/tushare/index/member/sw`` + ``stock/daily-basic``
（ROE / 毛利率再补 ``fina/indicator``）。对比表限前 10 只；
行业分位用全样本分布，仅展示、不进主评分。
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import httpx

from core._timeutil import BJ_TZ

from .calculator import cross_sectional_percentile

log = logging.getLogger("fin-data.onepage.peers")

INTERNAL_BASE_URL = os.getenv("FIN_DATA_INTERNAL_BASE_URL", "http://127.0.0.1:8000")
PEER_TIMEOUT_SECONDS = float(os.getenv("FIN_DATA_ONEPAGE_PEER_TIMEOUT", "5"))
PEER_CACHE_TTL_SECONDS = float(os.getenv("FIN_DATA_ONEPAGE_PEER_CACHE_TTL", "300"))
PEER_TABLE_LIMIT = 10
VALID_LEVELS = ("L2", "L1")
PEER_METRICS = {
    "pe_ttm": {"label": "PE(TTM)", "unit": "倍", "source": "daily-basic", "field": "pe_ttm"},
    "pb": {"label": "PB(LF)", "unit": "倍", "source": "daily-basic", "field": "pb"},
    "roe": {"label": "ROE", "unit": "%", "source": "fina-indicator", "field": "roe"},
    "grossprofit_margin": {
        "label": "毛利率",
        "unit": "%",
        "source": "fina-indicator",
        "field": "grossprofit_margin",
    },
}

_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_cache_lock = asyncio.Lock()


def _ts_code(code: str) -> str:
    return f"{code}.SH" if code.startswith("6") else f"{code}.SZ"


def _bare_code(value: Any) -> str:
    return str(value or "").strip().upper().split(".", 1)[0]


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, Mapping):
        return []
    for key in ("items", "records", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _first_value(row: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


def _normalise_metric(metric: Any) -> str:
    key = str(metric or "pe_ttm").strip().lower()
    aliases = {
        "pe": "pe_ttm",
        "roe_dt": "roe",
        "roe_3y": "roe",
        "gross": "grossprofit_margin",
        "grossprofit": "grossprofit_margin",
        "gross_margin": "grossprofit_margin",
    }
    key = aliases.get(key, key)
    return key if key in PEER_METRICS else "pe_ttm"


def _normalise_level(level: Any) -> str:
    value = str(level or "L2").strip().upper()
    return value if value in {"L1", "L2"} else "L2"


def _industry_field(level: str, kind: str) -> str:
    prefix = "l2" if level == "L2" else "l1"
    return f"{prefix}_{kind}"


def _reason_for_status(status: str, error: str | None = None) -> str:
    if status == "sample_empty" or error in {"industry_members_empty", "industry_not_found"}:
        return "sample_empty"
    if status in {"timeout", "unavailable", "error"}:
        return "peers_unavailable"
    if status == "loaded":
        return "ok"
    return "peers_not_loaded"


def empty_peer_payload(
    code: str,
    *,
    metric: str = "pe_ttm",
    level: str = "L2",
    status: str = "not_loaded",
    error: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    spec = PEER_METRICS[_normalise_metric(metric)]
    return {
        "ok": status == "loaded",
        "code": code,
        "metric": _normalise_metric(metric),
        "metric_label": spec["label"],
        "level": _normalise_level(level),
        "industry": {"code": None, "name": None, "level": _normalise_level(level)},
        "items": [],
        "sample_count": 0,
        "percentile": None,
        "percentiles": {
            "pe_ttm": None,
            "pb": None,
            "roe": None,
            "grossprofit_margin": None,
        },
        "status": status,
        "error": error,
        "reason": reason or _reason_for_status(status, error),
        "cache_ttl": PEER_CACHE_TTL_SECONDS,
    }


def select_table_rows(
    rows: list[dict[str, Any]],
    code: str,
    *,
    limit: int = PEER_TABLE_LIMIT,
) -> list[dict[str, Any]]:
    """Keep the queried stock plus the largest remaining names, capped at ``limit``."""
    target = _bare_code(code)
    ranked = sorted(
        rows,
        key=lambda row: (_as_float(row.get("total_mv")) or 0.0),
        reverse=True,
    )
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    self_row = next((row for row in ranked if _bare_code(row.get("ts_code")) == target), None)
    if self_row is not None:
        selected.append(self_row)
        seen.add(target)
    for row in ranked:
        bare = _bare_code(row.get("ts_code"))
        if not bare or bare in seen:
            continue
        selected.append(row)
        seen.add(bare)
        if len(selected) >= limit:
            break
    return selected


def industry_percentile_from_values(values: list[Any], current: Any) -> float | None:
    """Rank ``current`` inside an industry cross-section; missing stays missing."""
    finite = [value for value in (_as_float(item) for item in values) if value is not None]
    if current is not None:
        current_value = _as_float(current)
        if current_value is not None and current_value not in finite:
            finite.append(current_value)
    return cross_sectional_percentile(finite, current)


def build_peer_snapshot(
    code: str,
    *,
    membership: Mapping[str, Any] | None,
    members: list[Mapping[str, Any]],
    basics: list[Mapping[str, Any]],
    indicators: Mapping[str, Mapping[str, Any]] | None = None,
    metric: str = "pe_ttm",
    level: str = "L2",
) -> dict[str, Any]:
    """Pure join of SW members + daily-basic (+ optional indicator rows)."""
    metric_key = _normalise_metric(metric)
    level_key = _normalise_level(level)
    payload = empty_peer_payload(code, metric=metric_key, level=level_key, status="loaded")
    membership = membership if isinstance(membership, Mapping) else {}
    industry_code = _first_value(membership, _industry_field(level_key, "code"), "l1_code", "l2_code")
    industry_name = _first_value(membership, _industry_field(level_key, "name"), "l1_name", "l2_name")
    payload["industry"] = {
        "code": str(industry_code) if industry_code else None,
        "name": str(industry_name) if industry_name else None,
        "level": level_key,
    }

    basics_by_code = {
        _bare_code(_first_value(row, "ts_code", "code")): dict(row)
        for row in basics
        if isinstance(row, Mapping) and _bare_code(_first_value(row, "ts_code", "code"))
    }
    indicators = indicators or {}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for member in members:
        if not isinstance(member, Mapping):
            continue
        ts_code = str(_first_value(member, "ts_code", "code") or "")
        bare = _bare_code(ts_code)
        if not bare or bare in seen:
            continue
        seen.add(bare)
        basic = basics_by_code.get(bare, {})
        indicator = indicators.get(bare) or indicators.get(ts_code.upper()) or {}
        if not isinstance(indicator, Mapping):
            indicator = {}
        pe = _as_float(_first_value(basic, "pe_ttm", "pe"))
        pb = _as_float(_first_value(basic, "pb"))
        roe = _as_float(_first_value(indicator, "roe", "roe_dt"))
        gross = _as_float(_first_value(indicator, "grossprofit_margin"))
        rows.append(
            {
                "ts_code": ts_code or _ts_code(bare),
                "code": bare,
                "name": str(_first_value(member, "name", "stock_name") or basic.get("name") or ""),
                "is_self": bare == _bare_code(code),
                "pe_ttm": pe,
                "pb": pb,
                "roe": roe,
                "grossprofit_margin": gross,
                "total_mv": _as_float(_first_value(basic, "total_mv")),
                "trade_date": str(_first_value(basic, "trade_date") or ""),
            }
        )

    payload["sample_count"] = len(rows)
    self_row = next((row for row in rows if row["is_self"]), None)
    percentiles = {
        key: industry_percentile_from_values(
            [row.get(key) for row in rows],
            (self_row or {}).get(key),
        )
        for key in ("pe_ttm", "pb", "roe", "grossprofit_margin")
    }
    payload["percentiles"] = percentiles
    payload["percentile"] = percentiles.get(metric_key)
    table = []
    for row in select_table_rows(rows, code):
        value = row.get(metric_key)
        table.append(
            {
                **row,
                "value": value,
                "display": "数据缺失" if value is None else value,
            }
        )
    payload["items"] = table
    payload["ok"] = True
    payload["reason"] = "ok"
    if not rows:
        payload["status"] = "not_loaded"
        payload["ok"] = False
        payload["error"] = "industry_members_empty"
        payload["reason"] = "sample_empty"
    return payload


def peek_cache(code: str, metric: str = "pe_ttm", level: str = "L2") -> dict[str, Any] | None:
    """Return a warm cache entry without hitting the network."""
    key = (_bare_code(code), _normalise_metric(metric), _normalise_level(level))
    hit = _cache.get(key)
    if hit is None or hit[0] <= time.monotonic():
        return None
    return hit[1]


def peek_percentiles(code: str) -> dict[str, Any]:
    """Best-effort cached percentiles for the main report (no network)."""
    result: dict[str, Any] = {
        "pe_ttm": None,
        "pb": None,
        "roe": None,
        "grossprofit_margin": None,
        "status": "not_loaded",
        "reason": "peers_not_loaded",
    }
    for metric in ("pe_ttm", "roe", "grossprofit_margin", "pb"):
        cached = peek_cache(code, metric=metric)
        if not cached or not isinstance(cached.get("percentiles"), dict):
            continue
        for key, value in cached["percentiles"].items():
            if result.get(key) is None and value is not None:
                result[key] = value
        result["status"] = "cached"
        result["level"] = cached.get("level") or result.get("level")
        result["industry"] = cached.get("industry") or result.get("industry")
        if any(result.get(key) is not None for key in ("pe_ttm", "pb", "roe", "grossprofit_margin")):
            result["reason"] = None
        else:
            result["reason"] = cached.get("reason") or _reason_for_status(
                str(cached.get("status") or "not_loaded"),
                cached.get("error") if isinstance(cached.get("error"), str) else None,
            )
    return result


def _store_cache(code: str, metric: str, level: str, payload: dict[str, Any]) -> None:
    key = (_bare_code(code), _normalise_metric(metric), _normalise_level(level))
    _cache[key] = (time.monotonic() + PEER_CACHE_TTL_SECONDS, payload)


def clear_cache() -> None:
    _cache.clear()


async def _get_json(
    client: httpx.AsyncClient,
    path: str,
    params: dict[str, Any],
) -> Any:
    response = await client.get(path, params=params)
    response.raise_for_status()
    return response.json()


def _latest_indicator(payload: Any) -> dict[str, Any]:
    rows = _items(payload)
    if not rows:
        return {}
    return max(
        rows,
        key=lambda row: str(_first_value(row, "end_date", "ann_date") or ""),
    )


async def _fetch_peer_snapshot(
    code: str,
    metric: str,
    level: str,
) -> dict[str, Any]:
    ts_code = _ts_code(code)
    timeout = httpx.Timeout(PEER_TIMEOUT_SECONDS, connect=2.0)
    limits = httpx.Limits(max_connections=12, max_keepalive_connections=6)
    async with httpx.AsyncClient(
        base_url=INTERNAL_BASE_URL,
        timeout=timeout,
        limits=limits,
    ) as client:
        membership_payload = await _get_json(
            client,
            "/api/v1/tushare/index/member/sw",
            {"ts_code": ts_code, "is_new": "Y", "limit": 10},
        )
        membership = _items(membership_payload)[0] if _items(membership_payload) else {}
        industry_code = _first_value(membership, _industry_field(level, "code"), "l1_code")
        if not industry_code and level == "L2":
            level = "L1"
            industry_code = _first_value(membership, "l1_code")
        if not industry_code:
            payload = empty_peer_payload(code, metric=metric, level=level, error="industry_not_found")
            payload["industry"]["name"] = _first_value(membership, "l1_name", "l2_name")
            return payload

        members_payload = await _get_json(
            client,
            "/api/v1/tushare/index/member/sw",
            {_industry_field(level, "code"): industry_code, "is_new": "Y", "limit": 10000},
        )
        members = _items(members_payload)
        if not any(_bare_code(_first_value(row, "ts_code")) == code for row in members):
            members = [membership, *members] if membership else members

        self_basic_payload = await _get_json(
            client,
            "/api/v1/tushare/stock/daily-basic",
            {"ts_code": ts_code, "limit": 1, "fields": "ts_code,trade_date,close,pe_ttm,pb,total_mv"},
        )
        self_basic = _items(self_basic_payload)
        trade_date = str(_first_value(self_basic[0], "trade_date") if self_basic else "")
        if len(trade_date) == 10:
            trade_date = trade_date.replace("-", "")
        if not (len(trade_date) == 8 and trade_date.isdigit()):
            trade_date = datetime.now(BJ_TZ).strftime("%Y%m%d")

        basics: list[dict[str, Any]] = []
        for candidate in (
            trade_date,
            (datetime.now(BJ_TZ) - timedelta(days=1)).strftime("%Y%m%d"),
            (datetime.now(BJ_TZ) - timedelta(days=2)).strftime("%Y%m%d"),
        ):
            basic_payload = await _get_json(
                client,
                "/api/v1/tushare/stock/daily-basic",
                {
                    "trade_date": candidate,
                    "limit": 6000,
                    "fields": "ts_code,trade_date,close,pe_ttm,pb,total_mv,name",
                },
            )
            basics = _items(basic_payload)
            if basics:
                break
        if self_basic:
            basics = [*self_basic, *basics]

        snapshot = build_peer_snapshot(
            code,
            membership=membership,
            members=members,
            basics=basics,
            metric=metric,
            level=level,
        )
        spec = PEER_METRICS[metric]
        if spec["source"] == "fina-indicator" and snapshot["items"]:
            indicator_results = await asyncio.gather(
                *(
                    _get_json(
                        client,
                        "/api/v1/tushare/fina/indicator",
                        {
                            "ts_code": str(item.get("ts_code") or _ts_code(item["code"])),
                            "limit": 1,
                            "fields": "ts_code,end_date,roe,roe_dt,grossprofit_margin",
                        },
                    )
                    for item in snapshot["items"]
                ),
                return_exceptions=True,
            )
            indicators: dict[str, dict[str, Any]] = {}
            for item, result in zip(snapshot["items"], indicator_results):
                if isinstance(result, Exception):
                    continue
                latest = _latest_indicator(result)
                if latest:
                    indicators[_bare_code(item.get("ts_code"))] = latest
            snapshot = build_peer_snapshot(
                code,
                membership=membership,
                members=members,
                basics=basics,
                indicators=indicators,
                metric=metric,
                level=level,
            )
        return snapshot


async def fetch_peers(
    code: str,
    *,
    metric: str = "pe_ttm",
    level: str = "L2",
) -> dict[str, Any]:
    """Fetch or return a 300s-cached peer snapshot. Hard-capped at 5 seconds."""
    metric_key = _normalise_metric(metric)
    level_key = _normalise_level(level)
    cached = peek_cache(code, metric_key, level_key)
    if cached is not None:
        result = dict(cached)
        result["cache"] = {"hit": True}
        return result

    async with _cache_lock:
        cached = peek_cache(code, metric_key, level_key)
        if cached is not None:
            result = dict(cached)
            result["cache"] = {"hit": True}
            return result
        snapshot: dict[str, Any] | None = None
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                snapshot = await asyncio.wait_for(
                    _fetch_peer_snapshot(code, metric_key, level_key),
                    timeout=PEER_TIMEOUT_SECONDS,
                )
                last_error = None
                break
            except TimeoutError as exc:
                last_error = exc
                if attempt == 0:
                    log.warning("onepage peers timeout retry code=%s metric=%s", code, metric_key)
                    continue
            except Exception as exc:  # noqa: BLE001 - peer data must stay optional
                last_error = exc
                log.warning("onepage peers fetch failed code=%s error=%s", code, exc)
                break
        if snapshot is None:
            if isinstance(last_error, TimeoutError):
                snapshot = empty_peer_payload(
                    code,
                    metric=metric_key,
                    level=level_key,
                    status="timeout",
                    error="peer_timeout",
                    reason="peers_unavailable",
                )
            else:
                snapshot = empty_peer_payload(
                    code,
                    metric=metric_key,
                    level=level_key,
                    status="unavailable",
                    error=str(last_error)[:200] if last_error else "peer_unavailable",
                    reason="peers_unavailable",
                )
        snapshot["cache"] = {"hit": False}
        if snapshot.get("status") == "loaded":
            _store_cache(code, metric_key, level_key, snapshot)
        return snapshot


async def warmup_percentiles(code: str) -> dict[str, Any]:
    """Sync-warm industry percentiles for the first screen.

    One snapshot (daily-basic + table-row indicators) fills PE/PB/ROE/毛利率
    slots. Hard-capped at ``PEER_TIMEOUT_SECONDS``; timeout leaves
    ``not_loaded`` so the page still returns.
    """
    peeked = peek_percentiles(code)
    if peeked.get("status") == "cached" and any(
        peeked.get(key) is not None for key in ("pe_ttm", "roe", "grossprofit_margin")
    ):
        return peeked

    async with _cache_lock:
        peeked = peek_percentiles(code)
        if peeked.get("status") == "cached" and any(
            peeked.get(key) is not None for key in ("pe_ttm", "roe", "grossprofit_margin")
        ):
            return peeked
        try:
            snapshot = await asyncio.wait_for(
                _fetch_peer_snapshot(code, "roe", "L2"),
                timeout=PEER_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - 首屏分位必须可降级
            log.warning("onepage peers warmup failed code=%s error=%s", code, exc)
            peeked = peek_percentiles(code)
            if peeked.get("status") != "cached":
                peeked["reason"] = "peers_unavailable"
            return peeked
        if snapshot.get("status") == "loaded":
            level = str(snapshot.get("level") or "L2")
            for metric in PEER_METRICS:
                _store_cache(code, metric, level, snapshot)
            return peek_percentiles(code)
        peeked = peek_percentiles(code)
        peeked["reason"] = snapshot.get("reason") or _reason_for_status(
            str(snapshot.get("status") or "not_loaded"),
            snapshot.get("error") if isinstance(snapshot.get("error"), str) else None,
        )
        peeked["status"] = snapshot.get("status") or peeked.get("status")
        if snapshot.get("error"):
            peeked["error"] = snapshot.get("error")
        return peeked


__all__ = [
    "PEER_CACHE_TTL_SECONDS",
    "PEER_METRICS",
    "PEER_TABLE_LIMIT",
    "PEER_TIMEOUT_SECONDS",
    "build_peer_snapshot",
    "clear_cache",
    "empty_peer_payload",
    "fetch_peers",
    "industry_percentile_from_values",
    "peek_cache",
    "peek_percentiles",
    "select_table_rows",
    "warmup_percentiles",
]
