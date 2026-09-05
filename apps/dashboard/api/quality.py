"""Cross-domain data quality aggregation for the dashboard.

This module intentionally consumes the existing fin-data and iFund contracts.
It does not run either service's checks or add a new synchronization path.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any

import httpx
from fastapi import APIRouter

from api.alerts import (
    list_quality_alerts,
    record_quality_observations,
)
from api.sse import broadcast_event

log = logging.getLogger("dashboard.quality")

router = APIRouter(prefix="/api/quality", tags=["quality"])

BEIJING_TZ = timezone(timedelta(hours=8))
QUALITY_DIMENSIONS = (
    "coverage",
    "latency",
    "freshness",
    "completeness",
    "format",
    "consistency",
    "continuity",
    "failure_queue",
)

STATUS_LABELS = {
    "ok": "正常",
    "warn": "注意",
    "critical": "严重",
    "unknown": "未知",
}
STATUS_RANK = {"ok": 0, "unknown": 1, "warn": 2, "critical": 3}
STATUS_ALIASES = {
    "healthy": "ok",
    "normal": "ok",
    "pass": "ok",
    "passed": "ok",
    "success": "ok",
    "enabled": "ok",
    "degraded": "warn",
    "warning": "warn",
    "stale": "warn",
    "empty": "warn",
    "paused": "warn",
    "fail": "critical",
    "failed": "critical",
    "error": "critical",
    "missing": "critical",
    "unreachable": "critical",
    "timeout": "critical",
    "down": "critical",
}

FIN_DATA_URL = os.getenv("FIN_DATA_URL", "http://localhost:8000").rstrip("/")
IFUND_URL = os.getenv("IFUND_URL", "http://localhost:8003").rstrip("/")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


UPSTREAM_TIMEOUT_SECONDS = max(1.0, _env_float("DASHBOARD_QUALITY_UPSTREAM_TIMEOUT", 8))
CACHE_TTL_OK_SECONDS = max(5.0, _env_float("DASHBOARD_QUALITY_CACHE_TTL", 45))
CACHE_TTL_FAIL_SECONDS = max(1.0, _env_float("DASHBOARD_QUALITY_FAILURE_CACHE_TTL", 8))

_cache_lock = threading.RLock()
_cache: dict[str, Any] | None = None
_last_quality_snapshot: dict[str, dict[str, Any]] | None = None


def normalize_status(value: Any, default: str = "unknown") -> str:
    """Return one of the four dashboard quality statuses."""
    if isinstance(value, bool):
        return "ok" if value else "critical"
    if value is None:
        return default
    key = str(value).strip().lower().replace("-", "_")
    if key in STATUS_LABELS:
        return key
    return STATUS_ALIASES.get(key, default)


def _worst_status(statuses: list[str]) -> str:
    if not statuses:
        return "unknown"
    return max((normalize_status(s) for s in statuses), key=lambda s: STATUS_RANK[s])


def _metric_status(statuses: list[str]) -> str:
    """Aggregate one dimension without letting missing evidence look healthy."""
    normalized = [normalize_status(s) for s in statuses]
    if not normalized:
        return "unknown"
    if "critical" in normalized:
        return "critical"
    if "warn" in normalized:
        return "warn"
    if "ok" in normalized and "unknown" in normalized:
        return "warn"
    return normalized[0]


def _now() -> datetime:
    return datetime.now(BEIJING_TZ)


def _parse_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=BEIJING_TZ)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if text.isdigit() and len(text) in (10, 13):
        try:
            seconds = float(text) / (1000 if len(text) == 13 else 1)
            return datetime.fromtimestamp(seconds, tz=BEIJING_TZ)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y%m%d", "%Y%m%d%H%M%S"):
            try:
                parsed = datetime.strptime(text[: len(text)], fmt).replace(
                    tzinfo=BEIJING_TZ
                )
                break
            except ValueError:
                parsed = None
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=BEIJING_TZ)
    return parsed.astimezone(BEIJING_TZ)


def _age_seconds(value: Any, now: datetime | None = None) -> int | None:
    parsed = _parse_datetime(value)
    if parsed is None:
        return None
    current = now or _now()
    return max(0, int((current - parsed).total_seconds()))


def _metric(
    value: Any = None,
    *,
    status: Any = "unknown",
    unit: str | None = None,
    reason: str = "",
    evidence: list[dict[str, Any]] | None = None,
    observed_at: Any = None,
) -> dict[str, Any]:
    return {
        "value": value,
        "unit": unit,
        "status": normalize_status(status),
        "available": value is not None,
        "reason": reason,
        "evidence": evidence or [],
        "observed_at": observed_at,
    }


def _empty_metrics() -> dict[str, dict[str, Any]]:
    return {dimension: _metric() for dimension in QUALITY_DIMENSIONS}


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _first_value(data: Any, *keys: str) -> Any:
    if not isinstance(data, dict):
        return None
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    for nested_key in ("summary", "stats", "data", "meta"):
        nested = data.get(nested_key)
        if isinstance(nested, dict):
            for key in keys:
                if key in nested and nested[key] not in (None, ""):
                    return nested[key]
    return None


def _latency_status(milliseconds: Any) -> str:
    value = _number(milliseconds)
    if value is None:
        return "unknown"
    if value <= 1000:
        return "ok"
    if value <= 3000:
        return "warn"
    return "critical"


def _age_status(age: int | None, *, warn_seconds: int, critical_seconds: int) -> str:
    if age is None:
        return "unknown"
    if age >= critical_seconds:
        return "critical"
    if age >= warn_seconds:
        return "warn"
    return "ok"


def _reason_for_result(result: dict[str, Any], fallback: str = "") -> str:
    status = normalize_status(result.get("result") or result.get("status"))
    details = result.get("details")
    if status == "ok":
        return fallback or "巡检通过"
    if isinstance(details, dict):
        for key, label in (
            ("missing_pct", "缺失率"),
            ("gap_holes", "缺口段"),
            ("gap_tails", "尾部缺口"),
            ("stale_count", "滞后任务"),
            ("invalid_symbol", "非法标的"),
            ("null_or_zero_close", "空/零收盘价"),
            ("null_or_zero_vol", "空/零成交量"),
        ):
            if details.get(key) not in (None, 0, ""):
                return f"{label}: {details[key]}"
    return (
        fallback
        or f"巡检状态: {result.get('result') or result.get('status') or '未知'}"
    )


def _quality_item(
    *,
    item_id: str,
    domain: str,
    dataset: str,
    label: str,
    metrics: dict[str, dict[str, Any]],
    source: str,
    source_endpoint: str,
    as_of: Any = None,
    reason: str = "",
    evidence: list[dict[str, Any]] | None = None,
    source_failed: bool = False,
    source_error: str | None = None,
    observed_status: Any = None,
) -> dict[str, Any]:
    statuses = [metric.get("status") for metric in metrics.values()]
    status = _worst_status(statuses)
    known_statuses = [
        normalize_status(s) for s in statuses if normalize_status(s) != "unknown"
    ]
    if status == "unknown" and known_statuses:
        status = "warn"
    if source_failed:
        status = "critical"
    unknown_dimensions = [
        dimension
        for dimension, metric in metrics.items()
        if normalize_status(metric.get("status")) == "unknown"
    ]
    reasons = []
    if reason:
        reasons.append(reason)
    reasons.extend(
        str(metric.get("reason"))
        for metric in metrics.values()
        if metric.get("reason") and metric.get("reason") not in reasons
    )
    if unknown_dimensions and not source_failed:
        reasons.append("未接入证据: " + ", ".join(unknown_dimensions))
    final_reason = "; ".join(dict.fromkeys(reasons)) or STATUS_LABELS[status]
    item = {
        "id": item_id,
        "domain": domain,
        "dataset": dataset,
        "label": label,
        "status": status,
        "status_label": STATUS_LABELS[status],
        "metrics": metrics,
        "source": source,
        "source_endpoint": source_endpoint,
        "as_of": as_of,
        "report_age_seconds": _age_seconds(as_of),
        "reason": final_reason,
        "evidence": evidence or [],
        "unknown_dimensions": unknown_dimensions,
        "source_failed": source_failed,
        "source_error": source_error,
        "observed_status": normalize_status(observed_status)
        if observed_status is not None
        else None,
    }
    # Used by alerting: an unknown quality dimension alone is an observability
    # gap, while an explicit stale/missing/failure signal is an actionable issue.
    item["actionable"] = source_failed or any(
        normalize_status(metric.get("status")) in ("warn", "critical")
        for metric in metrics.values()
    )
    return item


def _table_item(
    domain: dict[str, Any], source: dict[str, Any], endpoint: str
) -> dict[str, Any]:
    raw_status = normalize_status(source.get("status"))
    date_max = source.get("date_max") or None
    rows = source.get("rows")
    lag_days = _number(source.get("lag_days"))
    observed = date_max or source.get("date_max")
    evidence = [
        {
            "source": "fin-data/data-board",
            "metric": "table_snapshot",
            "detail": {
                "table": source.get("table"),
                "rows": rows,
                "rows_approx": bool(source.get("rows_approx")),
                "time_col": source.get("time_col") or None,
                "date_max": date_max,
                "report_period_max": source.get("report_period_max") or None,
                "semantic_status": source.get("semantic_status") or None,
                "backfill": source.get("backfill") or None,
                "lag_days": lag_days,
                "status": source.get("status"),
            },
        }
    ]
    metrics = _empty_metrics()
    metrics["coverage"] = _metric(
        rows,
        status=raw_status,
        unit="rows_observed",
        reason=source.get("label") or "表存在性快照",
        evidence=evidence,
        observed_at=observed,
    )
    metrics["freshness"] = _metric(
        lag_days,
        status=raw_status,
        unit="days_lag",
        reason=(
            f"数据滞后 {lag_days} 天"
            if lag_days is not None
            else source.get("label") or "无可用日期"
        ),
        evidence=evidence,
        observed_at=observed,
    )
    return _quality_item(
        item_id=f"fin-data/table/{source.get('table')}",
        domain=domain.get("key", "other"),
        dataset=source.get("table") or "unknown_table",
        label=source.get("table") or "未知表",
        metrics=metrics,
        source="fin-data/data-board",
        source_endpoint=endpoint,
        as_of=date_max,
        evidence=evidence,
        reason=source.get("label") or "表快照",
        observed_status=raw_status,
    )


def _quality_report_item(
    report: dict[str, Any],
    results: list[dict[str, Any]],
    endpoint: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    dimensions = report.get("dimensions") if isinstance(report, dict) else {}
    dimensions = dimensions if isinstance(dimensions, dict) else {}
    result_by_type = {
        str(item.get("check_type")): item
        for item in results
        if isinstance(item, dict) and item.get("check_type")
    }
    metrics = _empty_metrics()
    evidence: list[dict[str, Any]] = []
    dimension_map = {
        "coverage": "coverage",
        "freshness": "freshness",
        "completeness": "completeness",
        "consistency": "consistency",
        "continuity": "interruption",
    }
    for target, report_key in dimension_map.items():
        value = dimensions.get(report_key)
        if not isinstance(value, dict):
            continue
        details = value.get("details") if isinstance(value.get("details"), dict) else {}
        result = value.get("result") or value.get("status")
        target_value = value.get("score")
        unit = "score"
        if target == "freshness":
            target_value = details.get("lag_days")
            unit = "days_lag"
        elif target == "completeness":
            target_value = details.get("missing_pct")
            unit = "percent_missing"
        elif target == "consistency":
            target_value = details.get("invalid_symbol")
            if target_value is None:
                target_value = details.get("kline_orphan")
            unit = "invalid_rows"
        elif target == "continuity":
            target_value = details.get("stale_count")
            unit = "stale_jobs"
        result_item = result_by_type.get(report_key, {})
        reason = _reason_for_result(
            {"result": result, "details": details},
            f"{report_key}: {result or 'unknown'}",
        )
        detail = {
            "check_type": report_key,
            "result": result,
            "score": value.get("score"),
            "details": details,
            "result_id": value.get("result_id") or result_item.get("id"),
        }
        evidence.append(
            {"source": "fin-data/quality", "metric": target, "detail": detail}
        )
        metrics[target] = _metric(
            target_value,
            status=normalize_status(result),
            unit=unit,
            reason=reason,
            evidence=[evidence[-1]],
            observed_at=value.get("run_at") or report.get("run_at"),
        )

    pending = _number(report.get("alerts_pending"))
    pending_status = (
        "unknown"
        if pending is None
        else ("critical" if pending >= 10 else "warn" if pending else "ok")
    )
    pending_evidence = {
        "source": "fin-data/quality/report",
        "metric": "failure_queue",
        "detail": {"alerts_pending": pending},
    }
    evidence.append(pending_evidence)
    metrics["failure_queue"] = _metric(
        pending,
        status=pending_status,
        unit="alerts",
        reason=(f"待处理质量告警 {pending} 条" if pending else "无待处理质量告警")
        if pending is not None
        else "未提供待处理告警数",
        evidence=[pending_evidence],
        observed_at=report.get("run_at"),
    )
    item = _quality_item(
        item_id="fin-data/quality/daily_kline",
        domain="a_stock",
        dataset="daily_kline_quality",
        label="五维质量巡检",
        metrics=metrics,
        source="fin-data/quality",
        source_endpoint=endpoint,
        as_of=report.get("run_at"),
        evidence=evidence,
        reason="统一接入 fin-data /quality/report",
    )
    return item, evidence


def _probe_item(
    health: dict[str, Any], endpoint: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    evidence = [
        {
            "source": "fin-data/probe_stats_latest.json",
            "metric": "probe",
            "detail": health,
        }
    ]
    if not isinstance(health, dict) or health.get("error"):
        error = (
            (health or {}).get("error")
            if isinstance(health, dict)
            else "probe 数据无效"
        )
        return (
            _quality_item(
                item_id="fin-data/probe",
                domain="ops",
                dataset="endpoint_probe",
                label="端点健康探针",
                metrics=_empty_metrics(),
                source="fin-data/probe_stats_latest.json",
                source_endpoint=endpoint,
                reason=str(error or "探针不可用"),
                evidence=evidence,
                source_failed=True,
                source_error=str(error or "探针不可用"),
            ),
            evidence,
        )
    total = _number(health.get("total"))
    ok_count = _number(health.get("ok_200"))
    ratio = (float(ok_count) / float(total)) if total and ok_count is not None else None
    failures = sum(
        int(_number(health.get(key)) or 0)
        for key in ("http_4xx", "http_5xx", "timeout", "error")
    )
    if total is None or total <= 0:
        probe_status = "unknown"
    elif (
        health.get("http_5xx")
        or health.get("timeout")
        or (ratio is not None and ratio < 0.8)
    ):
        probe_status = "critical"
    elif failures or (ratio is not None and ratio < 1):
        probe_status = "warn"
    else:
        probe_status = "ok"
    probed_at = health.get("probed_at")
    age = _age_seconds(probed_at)
    metrics = _empty_metrics()
    metrics["coverage"] = _metric(
        round(ratio * 100, 2) if ratio is not None else None,
        status=probe_status,
        unit="percent_200",
        reason=f"HTTP 200: {ok_count}/{total}" if total else "无探针样本",
        evidence=evidence,
        observed_at=probed_at,
    )
    duration = _number(health.get("duration_sec"))
    metrics["latency"] = _metric(
        round(float(duration) * 1000, 2) if duration is not None else None,
        status=_latency_status(
            float(duration) * 1000 if duration is not None else None
        ),
        unit="ms_total",
        reason="探针总耗时",
        evidence=evidence,
        observed_at=probed_at,
    )
    metrics["freshness"] = _metric(
        age,
        status=_age_status(age, warn_seconds=3600, critical_seconds=7200),
        unit="seconds_old",
        reason=f"报告年龄 {age} 秒" if age is not None else "无探针时间",
        evidence=evidence,
        observed_at=probed_at,
    )
    metrics["failure_queue"] = _metric(
        failures,
        status="critical" if failures >= 3 else "warn" if failures else "ok",
        unit="probe_failures",
        reason=f"探针失败 {failures} 次" if failures else "探针无失败",
        evidence=evidence,
        observed_at=probed_at,
    )
    return (
        _quality_item(
            item_id="fin-data/probe",
            domain="ops",
            dataset="endpoint_probe",
            label="端点健康探针",
            metrics=metrics,
            source="fin-data/probe_stats_latest.json",
            source_endpoint=endpoint,
            as_of=probed_at,
            reason="探针快照",
            evidence=evidence,
            observed_status=probe_status,
        ),
        evidence,
    )


def _ifund_item(result: dict[str, Any], endpoint: str) -> dict[str, Any]:
    metrics = _empty_metrics()
    evidence = [
        {
            "source": "ifund/api/stats",
            "metric": "stats",
            "detail": result.get("data") or result.get("error"),
        }
    ]
    if not result.get("ok"):
        return _quality_item(
            item_id="ifund/stats",
            domain="ifund",
            dataset="ifund_stats",
            label="iFund 统计",
            metrics=metrics,
            source="ifund/api/stats",
            source_endpoint=endpoint,
            reason=str(result.get("error") or "iFund 不可用"),
            evidence=evidence,
            source_failed=True,
            source_error=str(result.get("error") or "iFund 不可用"),
        )
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    funds = _number(_first_value(data, "funds", "fund_count", "total_funds", "count"))
    as_of = _first_value(
        data,
        "fund_nav_latest",
        "fund_nav_date",
        "latest_nav_date",
        "latest",
        "as_of",
        "updated_at",
        "last_updated",
    )
    age = _age_seconds(as_of)
    if funds is not None:
        coverage_status = "ok" if funds > 0 else "warn"
    else:
        coverage_status = "unknown"
    metrics["coverage"] = _metric(
        funds,
        status=coverage_status,
        unit="funds",
        reason=f"基金数 {funds}" if funds is not None else "未提供基金总数",
        evidence=evidence,
        observed_at=as_of,
    )
    metrics["freshness"] = _metric(
        age,
        status=_age_status(age, warn_seconds=86400, critical_seconds=3 * 86400),
        unit="seconds_old",
        reason=f"统计年龄 {age} 秒" if age is not None else "未提供统计截至时间",
        evidence=evidence,
        observed_at=as_of,
    )
    metrics["format"] = _metric(
        1,
        status="ok",
        unit="json_object",
        reason="响应为 JSON 对象",
        evidence=evidence,
        observed_at=result.get("fetched_at"),
    )
    metrics["latency"] = _metric(
        result.get("elapsed_ms"),
        status=_latency_status(result.get("elapsed_ms")),
        unit="ms",
        reason="上游响应耗时",
        evidence=evidence,
        observed_at=result.get("fetched_at"),
    )
    failed_value = _first_value(
        data, "failure_queue", "failed", "failures", "errors", "pending"
    )
    if isinstance(failed_value, (list, tuple, dict)):
        failed_value = len(failed_value)
    failed = _number(failed_value)
    metrics["failure_queue"] = _metric(
        failed,
        status="critical"
        if failed is not None and failed >= 10
        else "warn"
        if failed
        else "ok"
        if failed == 0
        else "unknown",
        unit="items",
        reason=(f"失败队列 {failed}" if failed is not None else "iFund 未提供失败队列"),
        evidence=evidence,
        observed_at=as_of,
    )
    return _quality_item(
        item_id="ifund/stats",
        domain="ifund",
        dataset="ifund_stats",
        label="iFund 统计",
        metrics=metrics,
        source="ifund/api/stats",
        source_endpoint=endpoint,
        as_of=as_of,
        reason="iFund 统计快照",
        evidence=evidence,
    )


async def _fetch_json(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    fetched_at = _now().isoformat()
    try:
        response = await client.get(url, headers=headers or {})
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        try:
            data = response.json()
        except (TypeError, ValueError) as exc:
            return {
                "ok": False,
                "status_code": response.status_code,
                "error": f"invalid_json: {exc}",
                "elapsed_ms": elapsed_ms,
                "fetched_at": fetched_at,
            }
        if response.status_code != 200:
            return {
                "ok": False,
                "status_code": response.status_code,
                "error": f"http_{response.status_code}",
                "data": data if isinstance(data, dict) else None,
                "elapsed_ms": elapsed_ms,
                "fetched_at": fetched_at,
            }
        if not isinstance(data, dict):
            return {
                "ok": False,
                "status_code": response.status_code,
                "error": "payload_not_object",
                "elapsed_ms": elapsed_ms,
                "fetched_at": fetched_at,
            }
        if data.get("error") and not data.get("success"):
            return {
                "ok": False,
                "status_code": response.status_code,
                "error": str(data.get("error")),
                "data": data,
                "elapsed_ms": elapsed_ms,
                "fetched_at": fetched_at,
            }
        return {
            "ok": True,
            "status_code": response.status_code,
            "data": data,
            "elapsed_ms": elapsed_ms,
            "fetched_at": fetched_at,
        }
    except Exception as exc:  # noqa: BLE001 - an unavailable source is a quality signal
        return {
            "ok": False,
            "status_code": 0,
            "error": f"{type(exc).__name__}: {str(exc)[:160]}",
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            "fetched_at": fetched_at,
        }


def _fin_data_token() -> str:
    token = os.getenv("FIN_DATA_TOKEN", "").strip().strip("'\"")
    if token:
        return token
    path = os.getenv("FIN_DATA_TOKEN_FILE", os.path.expanduser("~/.fin-data/token"))
    try:
        return open(path, encoding="utf-8").read().strip()
    except OSError:
        return ""


def _cache_get() -> dict[str, Any] | None:
    with _cache_lock:
        if not _cache:
            return None
        age = max(0, int(time.monotonic() - _cache["stored_at"]))
        if age > _cache["ttl"]:
            return None
        payload = copy.deepcopy(_cache["payload"])
        payload["cache"] = {
            "state": _cache["state"],
            "stale": _cache["state"] != "fresh",
            "age_seconds": age,
            "ttl_seconds": _cache["ttl"],
        }
        return payload


def _cache_put(payload: dict[str, Any], *, failed: bool) -> None:
    global _cache
    ttl = CACHE_TTL_FAIL_SECONDS if failed else CACHE_TTL_OK_SECONDS
    with _cache_lock:
        _cache = {
            "stored_at": time.monotonic(),
            "ttl": ttl,
            "state": "degraded" if failed else "fresh",
            "payload": copy.deepcopy(payload),
        }


def clear_quality_cache() -> None:
    """Test/support hook; no production endpoint is exposed."""
    global _cache, _last_quality_snapshot
    with _cache_lock:
        _cache = None
    _last_quality_snapshot = None


def _domain_meta(board: dict[str, Any]) -> dict[str, dict[str, str]]:
    meta = {}
    for domain in board.get("domains", []) if isinstance(board, dict) else []:
        if isinstance(domain, dict) and domain.get("key"):
            meta[str(domain["key"])] = {
                "label": str(domain.get("label") or domain["key"]),
                "icon": str(domain.get("icon") or "📦"),
            }
    meta.setdefault("ifund", {"label": "iFund", "icon": "🪙"})
    return meta


def _aggregate_domain(
    key: str,
    meta: dict[str, str],
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    metrics: dict[str, dict[str, Any]] = {}
    for dimension in QUALITY_DIMENSIONS:
        dimension_metrics = [
            item["metrics"].get(dimension, _metric()) for item in items
        ]
        statuses = [metric.get("status") for metric in dimension_metrics]
        values = [
            metric.get("value")
            for metric in dimension_metrics
            if _number(metric.get("value")) is not None
        ]
        units = {
            metric.get("unit") for metric in dimension_metrics if metric.get("unit")
        }
        value = None
        if values and len(units) == 1:
            numeric = [float(_number(item)) for item in values]
            unit = next(iter(units))
            if unit in (
                "days_lag",
                "seconds_old",
                "ms",
                "ms_total",
                "invalid_rows",
                "stale_jobs",
                "items",
                "alerts",
                "probe_failures",
            ):
                value = max(numeric)
            elif unit in ("rows_observed", "funds", "alerts"):
                value = sum(numeric)
            else:
                value = round(sum(numeric) / len(numeric), 2)
            if all(float(n).is_integer() for n in numeric):
                value = int(value)
        metrics[dimension] = {
            "value": value,
            "unit": next(iter(units)) if len(units) == 1 else None,
            "status": _metric_status(statuses),
            "available": sum(
                1 for metric in dimension_metrics if metric.get("value") is not None
            ),
            "total": len(dimension_metrics),
            "reason": "; ".join(
                dict.fromkeys(
                    str(metric.get("reason"))
                    for metric in dimension_metrics
                    if metric.get("reason")
                    and normalize_status(metric.get("status")) != "ok"
                )
            )[:300],
            "evidence": [],
            "observed_at": None,
        }
    status = (
        _worst_status([item.get("status") for item in items]) if items else "unknown"
    )
    anomalies = [item for item in items if item.get("actionable")]
    as_ofs = [item.get("as_of") for item in items if item.get("as_of")]
    return {
        "key": key,
        "label": meta.get("label") or key,
        "icon": meta.get("icon") or "📦",
        "status": status,
        "status_label": STATUS_LABELS[status],
        "dataset_count": len(items),
        "counts": {
            state: sum(1 for item in items if item.get("status") == state)
            for state in STATUS_LABELS
        },
        "metrics": metrics,
        "as_of": max(
            as_ofs,
            key=lambda value: (
                _parse_datetime(value) or datetime.min.replace(tzinfo=BEIJING_TZ)
            ),
        )
        if as_ofs
        else None,
        "report_age_seconds": min(
            (
                item["report_age_seconds"]
                for item in items
                if item.get("report_age_seconds") is not None
            ),
            default=None,
        ),
        "reason": (
            "; ".join(
                dict.fromkeys(
                    str(item.get("reason")) for item in anomalies if item.get("reason")
                )
            )
            or ("域内无可用数据" if not items else STATUS_LABELS[status])
        )[:500],
        "evidence": [
            {
                "dataset": item.get("dataset"),
                "status": item.get("status"),
                "reason": item.get("reason"),
            }
            for item in anomalies[:8]
        ],
    }


def _failure_queue(
    board: dict[str, Any],
    report: dict[str, Any],
    probe: dict[str, Any],
    source_results: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []

    pending = (
        _number(report.get("alerts_pending")) if isinstance(report, dict) else None
    )
    if pending:
        entries.append(
            {
                "id": "fin-data/quality-alerts",
                "source": "fin-data/quality",
                "dataset": "ops_quality_alerts",
                "count": int(pending),
                "status": "critical" if pending >= 10 else "warn",
                "reason": f"待处理质量告警 {int(pending)} 条",
                "as_of": report.get("run_at"),
            }
        )

    for task in board.get("tasks", []) if isinstance(board, dict) else []:
        if not isinstance(task, dict):
            continue
        status = str(
            task.get("last_run_status") or task.get("last_status") or ""
        ).lower()
        if status in {"failed", "fail", "error", "timeout"}:
            entries.append(
                {
                    "id": f"fin-data/task/{task.get('id') or task.get('source_id')}",
                    "source": "fin-data/data-board",
                    "dataset": task.get("source_id") or task.get("label") or "task",
                    "count": 1,
                    "status": "critical",
                    "reason": f"任务最近一次状态: {status}",
                    "as_of": task.get("last_run"),
                }
            )

    health = probe if isinstance(probe, dict) else {}
    probe_failures = sum(
        int(_number(health.get(key)) or 0)
        for key in ("http_4xx", "http_5xx", "timeout", "error")
    )
    if probe_failures:
        entries.append(
            {
                "id": "fin-data/probe-failures",
                "source": "fin-data/probe_stats_latest.json",
                "dataset": "endpoint_probe",
                "count": probe_failures,
                "status": "critical"
                if health.get("http_5xx") or health.get("timeout")
                else "warn",
                "reason": f"探针失败 {probe_failures} 次",
                "as_of": health.get("probed_at"),
            }
        )

    for name, result in source_results.items():
        if not result.get("ok"):
            entries.append(
                {
                    "id": f"{name}/unreachable",
                    "source": name,
                    "dataset": "upstream",
                    "count": 1,
                    "status": "critical",
                    "reason": str(result.get("error") or "上游不可用"),
                    "as_of": result.get("fetched_at"),
                }
            )

    total = sum(int(entry.get("count") or 0) for entry in entries)
    status = (
        "critical"
        if any(entry.get("status") == "critical" for entry in entries)
        else "warn"
        if entries
        else "ok"
    )
    return {
        "total": total,
        "status": status,
        "status_label": STATUS_LABELS[status],
        "items": entries,
    }


def _quality_exceptions(
    items: list[dict[str, Any]], failure_queue: dict[str, Any]
) -> list[dict[str, Any]]:
    out = []
    for item in items:
        if not item.get("actionable"):
            continue
        out.append(
            {
                "id": item.get("id"),
                "source": item.get("source"),
                "domain": item.get("domain"),
                "dataset": item.get("dataset"),
                "label": item.get("label"),
                "status": item.get("status"),
                "status_label": item.get("status_label"),
                "reason": item.get("reason"),
                "evidence": item.get("evidence") or [],
                "as_of": item.get("as_of"),
                "report_age_seconds": item.get("report_age_seconds"),
                "source_endpoint": item.get("source_endpoint"),
                "unknown_dimensions": item.get("unknown_dimensions") or [],
            }
        )
    for entry in failure_queue.get("items", []):
        out.append(
            {
                "id": entry.get("id"),
                "source": entry.get("source"),
                "domain": "ops",
                "dataset": entry.get("dataset"),
                "label": entry.get("dataset"),
                "status": entry.get("status"),
                "status_label": STATUS_LABELS.get(entry.get("status"), "未知"),
                "reason": entry.get("reason"),
                "evidence": [
                    {
                        "source": entry.get("source"),
                        "metric": "failure_queue",
                        "detail": entry,
                    }
                ],
                "as_of": entry.get("as_of"),
                "report_age_seconds": _age_seconds(entry.get("as_of")),
                "source_endpoint": None,
                "unknown_dimensions": [],
            }
        )
    return sorted(
        out,
        key=lambda item: (
            STATUS_RANK.get(normalize_status(item.get("status")), 1),
            item.get("id") or "",
        ),
        reverse=True,
    )[:100]


async def _build_overview() -> dict[str, Any]:
    fin_headers = {}
    token = _fin_data_token()
    if token:
        fin_headers["X-Fin-Data-Token"] = token
    endpoints = {
        "ifund": f"{IFUND_URL}/api/stats",
        "data_board": f"{FIN_DATA_URL}/api/v1/composite/data-board/overview",
        "quality_report": f"{FIN_DATA_URL}/api/v1/quality/report",
        "quality_results": f"{FIN_DATA_URL}/api/v1/quality/results?limit=200",
    }
    async with httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT_SECONDS) as client:
        (
            ifund_result,
            board_result,
            report_result,
            results_result,
        ) = await asyncio.gather(
            _fetch_json(client, endpoints["ifund"]),
            _fetch_json(client, endpoints["data_board"], fin_headers),
            _fetch_json(client, endpoints["quality_report"], fin_headers),
            _fetch_json(client, endpoints["quality_results"], fin_headers),
        )

    board = board_result.get("data") if board_result.get("ok") else {}
    board = board if isinstance(board, dict) else {}
    report = report_result.get("data") if report_result.get("ok") else {}
    report = report if isinstance(report, dict) else {}
    result_payload = results_result.get("data") if results_result.get("ok") else {}
    quality_results = (
        result_payload.get("items", []) if isinstance(result_payload, dict) else []
    )
    quality_results = quality_results if isinstance(quality_results, list) else []

    items: list[dict[str, Any]] = []
    domains = board.get("domains") if isinstance(board.get("domains"), list) else []
    for domain in domains:
        if not isinstance(domain, dict):
            continue
        for source in (
            domain.get("sources", []) if isinstance(domain.get("sources"), list) else []
        ):
            if isinstance(source, dict):
                items.append(_table_item(domain, source, endpoints["data_board"]))

    if report_result.get("ok"):
        quality_item, _ = _quality_report_item(
            report, quality_results, endpoints["quality_report"]
        )
        items.append(quality_item)
    else:
        items.append(
            _quality_item(
                item_id="fin-data/quality/daily_kline",
                domain="a_stock",
                dataset="daily_kline_quality",
                label="五维质量巡检",
                metrics=_empty_metrics(),
                source="fin-data/quality",
                source_endpoint=endpoints["quality_report"],
                reason=str(report_result.get("error") or "质量报告不可用"),
                source_failed=True,
                source_error=str(report_result.get("error") or "质量报告不可用"),
            )
        )

    health = board.get("health") if isinstance(board.get("health"), dict) else {}
    probe_item, _ = _probe_item(health, endpoints["data_board"])
    items.append(probe_item)
    items.append(_ifund_item(ifund_result, endpoints["ifund"]))

    meta = _domain_meta(board)
    # Preserve empty domains from the existing data-board so the matrix shows
    # an explicit unknown rather than silently hiding a missing source.
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        grouped[item["domain"]].append(item)
    for key in meta:
        grouped.setdefault(key, [])
    quality_domains = [_aggregate_domain(key, meta[key], grouped[key]) for key in meta]
    for key, grouped_items in grouped.items():
        if key not in meta:
            meta[key] = {"label": key, "icon": "📦"}
            quality_domains.append(_aggregate_domain(key, meta[key], grouped_items))

    source_results = {
        "ifund": ifund_result,
        "fin-data/data-board": board_result,
        "fin-data/quality/report": report_result,
        "fin-data/quality/results": results_result,
    }
    failure_queue = _failure_queue(board, report, health, source_results)
    exceptions = _quality_exceptions(items, failure_queue)
    status_counts = {
        state: sum(1 for item in items if item.get("status") == state)
        for state in STATUS_LABELS
    }
    domain_statuses = [domain.get("status") for domain in quality_domains]
    overall_status = _worst_status(domain_statuses)
    if overall_status == "unknown" and any(
        status != "unknown" for status in domain_statuses
    ):
        overall_status = "warn"
    fetch_failures = sum(
        1 for result in source_results.values() if not result.get("ok")
    )
    generated_at = _now().isoformat()
    source_endpoint_map = {
        "ifund": endpoints["ifund"],
        "fin-data/data-board": endpoints["data_board"],
        "fin-data/quality/report": endpoints["quality_report"],
        "fin-data/quality/results": endpoints["quality_results"],
    }
    payload = {
        "protocol_version": "quality-overview.v1",
        "generated_at": generated_at,
        "summary": {
            "status": overall_status,
            "status_label": STATUS_LABELS[overall_status],
            "domain_total": len(quality_domains),
            "dataset_total": len(items),
            "counts": status_counts,
            "critical": status_counts["critical"],
            "warn": status_counts["warn"],
            "unknown": status_counts["unknown"],
            "ok": status_counts["ok"],
            "source_total": len(source_results),
            "source_failures": fetch_failures,
            "quality_results": len(quality_results),
        },
        "dimensions": list(QUALITY_DIMENSIONS),
        "domains": quality_domains,
        "datasets": items,
        "exceptions": exceptions,
        "failure_queue": failure_queue,
        "failed_tasks": board.get("failed_tasks", []),
        "source_status": [
            {
                "source": name,
                "endpoint": source_endpoint_map.get(name),
                "status": "ok" if result.get("ok") else "critical",
                "http_status": result.get("status_code"),
                "error": result.get("error"),
                "elapsed_ms": result.get("elapsed_ms"),
                "fetched_at": result.get("fetched_at"),
            }
            for name, result in source_results.items()
        ],
        # The old panel remains available to render latest dates, missing /
        # stale tables, cron status and permissions without another upstream call.
        "legacy": board,
        "quality_results": quality_results[:200],
    }

    observations = [
        {
            "key": exception.get("id"),
            "source": exception.get("source"),
            "dataset": exception.get("dataset"),
            "level": exception.get("status"),
            "title": exception.get("label") or exception.get("dataset"),
            "detail": exception.get("reason"),
            "evidence": exception.get("evidence"),
            "as_of": exception.get("as_of"),
        }
        for exception in exceptions
        if exception.get("id")
        and normalize_status(exception.get("status")) in ("warn", "critical")
    ]
    observed_keys = {item.get("id") for item in items if item.get("id")}
    # Queue issues are synthetic observations. Mark their source as checked
    # even when the current queue is empty, so an earlier alert can recover.
    if report_result.get("ok"):
        observed_keys.add("fin-data/quality-alerts")
    if board_result.get("ok"):
        observed_keys.add("fin-data/probe-failures")
        observed_keys.update(
            f"fin-data/task/{task.get('id') or task.get('source_id')}"
            for task in board.get("tasks", [])
            if isinstance(task, dict) and (task.get("id") or task.get("source_id"))
        )
    if ifund_result.get("ok"):
        observed_keys.add("ifund/unreachable")
    record_quality_observations(observations, observed_keys=observed_keys)
    payload["alerts"] = list_quality_alerts(limit=30)

    await _emit_changed_events(items)
    return payload


async def _emit_changed_events(items: list[dict[str, Any]]) -> None:
    global _last_quality_snapshot
    current = {
        str(item.get("id")): {
            "status": item.get("status"),
            "signature": json.dumps(
                {
                    "status": item.get("status"),
                    "metrics": {
                        dimension: {
                            "status": metric.get("status"),
                            "value": metric.get("value"),
                        }
                        for dimension, metric in (item.get("metrics") or {}).items()
                    },
                },
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            ),
        }
        for item in items
        if item.get("id")
    }
    previous = _last_quality_snapshot
    _last_quality_snapshot = current
    if previous is None:
        return
    for item_id, state in current.items():
        old = previous.get(item_id)
        if old and old.get("signature") != state.get("signature"):
            item = next(
                (candidate for candidate in items if candidate.get("id") == item_id),
                None,
            )
            if item:
                broadcast_event(
                    "changed",
                    {
                        "key": item_id,
                        "dataset": item.get("dataset"),
                        "source": item.get("source"),
                        "status": item.get("status"),
                        "previous_status": old.get("status"),
                        "reason": item.get("reason"),
                        "as_of": item.get("as_of"),
                        "report_age_seconds": item.get("report_age_seconds"),
                    },
                )


@router.get("/overview")
async def quality_overview() -> dict[str, Any]:
    hit = _cache_get()
    if hit:
        return hit
    payload = await _build_overview()
    failed = bool(payload.get("summary", {}).get("source_failures"))
    _cache_put(payload, failed=failed)
    payload["cache"] = {
        "state": "degraded" if failed else "fresh",
        "stale": failed,
        "age_seconds": 0,
        "ttl_seconds": CACHE_TTL_FAIL_SECONDS if failed else CACHE_TTL_OK_SECONDS,
    }
    return payload


@router.get("/alerts")
async def quality_alerts(limit: int = 30) -> dict[str, Any]:
    return {"alerts": list_quality_alerts(limit=max(1, min(100, int(limit))))}
