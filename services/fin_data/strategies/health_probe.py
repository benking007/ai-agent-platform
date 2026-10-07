#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Probe fin-data GET/HEAD endpoints without polluting usage_stats.

The probe discovers endpoints from /openapi.json on each run, supplies small
default parameters for required fields, and writes an independent summary to
logs/probe_stats.jsonl. The API middleware skips requests carrying
X-Fin-Data-Probe: 1, so this monitor traffic does not inflate user usage.

Cron stall alerts are read from /health/dashboard and dispatched through the
shared channel adapter. FIN_DATA_CRON_ALERT_CHANNELS accepts dingtalk,email;
FIN_DATA_CRON_ALERT_EMAIL_TO selects the email recipient.

The cron entry runs this file as a script (``python strategies/health_probe.py``).
That puts ``strategies/`` first on ``sys.path``, so the sibling module
``strategies.py`` shadows the ``strategies`` package. Alert dispatch therefore
loads ``strategies.redk`` only after the service root is placed ahead of the
script directory.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

logger = logging.getLogger("fin-data.health_probe")


BJ_TZ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "logs"
PROBE_HEADER = "X-Fin-Data-Probe"
CRON_ALERT_CHANNELS_ENV = "FIN_DATA_CRON_ALERT_CHANNELS"
CRON_ALERT_EMAIL_ENV = "FIN_DATA_CRON_ALERT_EMAIL_TO"

PATH_DEFAULTS = {
    "source_id": "ths_flash",
    "item_id": "1",
    "task_id": "1",
    "log_id": "1",
    "id": "1",
    "run_id": "1",
    "code": "000001",
    "stock_code": "000001",
    "symbol": "sh000001",
    "ts_code": "000001.SZ",
}

QUERY_DEFAULTS = {
    "ts_code": "000001.SZ",
    "code": "000001",
    "stock_code": "000001",
    "symbol": "AAPL",
    "symbols": "sh000001,sz399001",
    "codes": "000001",
    "keyword": "人工智能",
    "industry": "银行",
    "listing": "CN",
    "source": "google",
    "market": "US",
    "strategy": "ai_agent",
    "q": "箱体突破",
    "products": "hf_XAU",
    "fund_code": "001302",
    "type": "gold",
    "exchange": "SSE",
    "exchange_id": "SSE",
    "limit": "1",
    "top": "1",
    "top_n": "1",
    "top_kline": "1",
    "top_org": "1",
    "top_popular": "1",
    "max_pages": "1",
    "page_size": "1",
    "page": "1",
    "offset": "1",
    "truncate": "200",
    "window": "30",
    "window_years": "1",
    "days": "30",
    "min_consecutive": "1",
    "min_red_days": "1",
    "active": "1",
    "recursive": "0",
    "add_index": "0",
}


def now_bj() -> datetime:
    return datetime.now(BJ_TZ)


def yyyymmdd(d: datetime | None = None) -> str:
    return (d or now_bj()).strftime("%Y%m%d")


def yyyy_mm_dd(d: datetime | None = None) -> str:
    return (d or now_bj()).strftime("%Y-%m-%d")


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        os.environ[key] = value.strip().strip('"').strip("'")


def default_for_param(path: str, param: dict[str, Any]) -> str | None:
    name = param.get("name") or ""
    schema = param.get("schema") or {}
    if "default" in schema and schema["default"] is not None:
        return str(schema["default"])
    enum = schema.get("enum")
    if enum:
        return str(enum[0])

    if name == "trade_date":
        return yyyymmdd()
    if name in {"start_date", "end_date"}:
        return yyyymmdd()
    if name in {"date", "start", "end"}:
        return yyyy_mm_dd()
    if name == "products" and "/realtime/sge" in path:
        return "AU9999"
    if name == "type" and "/flow/hsgt/list" in path:
        return "SH"
    if name == "symbol" and "/web/quote" in path:
        return "AAPL"
    if name in QUERY_DEFAULTS:
        return QUERY_DEFAULTS[name]
    if schema.get("type") in {"integer", "number"}:
        return "1"
    if schema.get("type") == "boolean":
        return "false"
    return "1" if param.get("required") else None


def fill_path(path: str) -> str:
    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        return PATH_DEFAULTS.get(name, "1")

    return re.sub(r"\{([^}]+)\}", repl, path)


def build_query(path: str, op: dict[str, Any]) -> dict[str, str]:
    query: dict[str, str] = {}
    for param in op.get("parameters") or []:
        if param.get("in") != "query":
            continue
        name = param.get("name")
        if not name:
            continue
        value = default_for_param(path, param)
        if value is None and not param.get("required"):
            continue
        if value is not None:
            query[name] = value
    return query



# ─── Endpoints that proxy to external APIs ─────────────────
# These should NOT be probed at high frequency (every 5 min)
# because they consume downstream API quotas (Tushare/Eastmoney/mootdx/腾讯).
# They are probed only at the HOURLY tier (see --tier below).
EXTERNAL_API_ENDPOINTS = {
    # Tushare 探针保留低频以减少上游调用；hk_daily 以 0.3s 间隔连续 6 次成功，
    # 小时级探测是本地策略，非上游 1 次/小时硬限频。（2026-09-30 实测更新）
    "/api/v1/tushare/",
    "/api/v1/hk/quote",          # → Tushare hk_daily
    "/api/v1/hk/fina",           # → Tushare hk_fina
    # ASPD 直连 — Eastmoney 实时调用
    "/api/v1/aspd/moneyflow",    # → Eastmoney 资金流
    "/api/v1/aspd/quote",        # → mootdx 五档盘口
    "/api/v1/aspd/f10",          # → mootdx F10
    "/api/v1/aspd/transaction",  # → mootdx 逐笔成交
    "/api/v1/aspd/announcements",# → 巨潮公告
    "/api/v1/aspd/eps",          # → 同花顺 EPS
    # Composite — calls multiple external APIs internally
    "/api/v1/composite/gold",    # → multiple upstream gold APIs
    "/api/v1/composite/stock",   # → multiple upstream stock APIs
    # Finnhub — external API key required
    "/api/v1/finnhub/",
    # Web quote — Google Finance / Yahoo
    "/api/v1/web/quote",
    # Tushare finance (legacy)
    "/api/v1/tushare/fina/",
    "/api/v1/tushare/flow/",
    "/api/v1/tushare/margin",
    "/api/v1/tushare/moneyflow",
    "/api/v1/tushare/hk",
    "/api/v1/tushare/us",
    "/api/v1/tushare/fund",
    "/api/v1/tushare/fut",
    "/api/v1/tushare/index",
    "/api/v1/tushare/stock/limit",
    # Sources that trigger external data fetch
    "/api/v1/sources/tushare",
    "/api/v1/sources/yp_topic/latest",  # triggers Tushare limit_cpt_list
}

def is_external_api(path: str) -> bool:
    """Check if this endpoint calls an external API with rate limits."""
    for prefix in EXTERNAL_API_ENDPOINTS:
        if path.startswith(prefix):
            return True
    return False


# safe 档只打本地轻端点（源目录 / aspd 观察态 / 进程健康），不打 composite a-share。
SAFE_TIER_PREFIXES = (
    "/health",
    "/api/v1/health",
    "/api/v1/sources",
    "/api/v1/aspd/health",
)
A_SHARE_COMPOSITE_PREFIX = "/api/v1/composite/a-share"


def is_safe_tier_path(path: str) -> bool:
    """safe 档白名单：轻量本地端点，排除外部配额与 a-share composite。"""
    p = path or ""
    if p.startswith(A_SHARE_COMPOSITE_PREFIX):
        return False
    if is_external_api(p):
        return False
    for prefix in SAFE_TIER_PREFIXES:
        if p == prefix or p.startswith(prefix + "/") or p.startswith(prefix):
            return True
    return False


def filter_endpoints_by_tier(endpoints: list[dict[str, Any]], tier: str) -> list[dict[str, Any]]:
    """--tier=safe 过滤；full 原样返回。"""
    if tier != "safe":
        return list(endpoints)
    kept: list[dict[str, Any]] = []
    for ep in endpoints:
        path = str(ep.get("path") or ep.get("path_template") or "")
        if is_safe_tier_path(path):
            kept.append(ep)
    return kept


def discover(base_url: str, timeout: float) -> list[dict[str, Any]]:
    headers = {PROBE_HEADER: "1", "X-FinProbe": "1", "User-Agent": "fin-data-health-probe/1.0"}
    url = base_url.rstrip("/") + "/openapi.json"
    resp = requests.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    spec = resp.json()
    endpoints = []
    for path, item in sorted((spec.get("paths") or {}).items()):
        for method in ("get", "head"):
            op = item.get(method)
            if not op:
                continue
            endpoints.append({
                "method": method.upper(),
                "path_template": path,
                "path": fill_path(path),
                "query": build_query(path, op),
                "operation_id": op.get("operationId") or "",
            })
    return endpoints


def classify(status: int | None, error: str | None) -> str:
    if error == "timeout":
        return "timeout"
    if error:
        return "error"
    if status == 200:
        return "200"
    if status is not None and 200 <= status < 300:
        return "2xx"
    if status is not None and 400 <= status < 500:
        return "4xx"
    if status is not None and status >= 500:
        return "5xx"
    return "error"


def probe_one(base_url: str, endpoint: dict[str, Any], timeout: float, headers: dict[str, str]) -> dict[str, Any]:
    path = endpoint["path"]
    query = dict(endpoint.get("query") or {})
    query.setdefault("probe", "1")
    url = base_url.rstrip("/") + path
    if query:
        url += "?" + urlencode(query)
    started = time.time()
    status: int | None = None
    error: str | None = None
    body_bytes = 0
    try:
        with requests.request(
            endpoint["method"],
            url,
            headers=headers,
            timeout=timeout,
            stream=True,
        ) as resp:
            status = resp.status_code
            body_bytes = int(resp.headers.get("content-length") or 0)
            resp.close()
    except requests.Timeout:
        error = "timeout"
    except requests.RequestException as exc:
        error = exc.__class__.__name__
    elapsed_ms = round((time.time() - started) * 1000, 1)
    return {
        "method": endpoint["method"],
        "path_template": endpoint["path_template"],
        "path": path,
        "query": query,
        "status": status,
        "kind": classify(status, error),
        "elapsed_ms": elapsed_ms,
        "body_bytes": body_bytes,
        "error": error,
    }


def write_outputs(results: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    day = now_bj().strftime("%Y%m%d")
    with (LOG_DIR / "probe_stats.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(summary, ensure_ascii=False, sort_keys=True) + "\n")
    with (LOG_DIR / f"probe_stats_detail_{day}.jsonl").open("a", encoding="utf-8") as fh:
        for row in results:
            out = dict(row)
            out["run_id"] = summary["run_id"]
            fh.write(json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n")
    (LOG_DIR / "probe_stats_latest.json").write_text(
        json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def fetch_cron_alerts(
    base_url: str, timeout: float, headers: dict[str, str]
) -> list[dict[str, Any]]:
    """Read structured cron alerts from the local health dashboard."""
    response = requests.get(
        base_url.rstrip("/") + "/health/dashboard",
        headers=headers,
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    alerts = payload.get("cron_alerts") if isinstance(payload, dict) else None
    return [item for item in (alerts or []) if isinstance(item, dict)]


def _alert_channels(raw: str | None = None) -> list[str]:
    configured = raw if raw is not None else os.getenv(CRON_ALERT_CHANNELS_ENV, "dingtalk")
    allowed = {"dingtalk", "email"}
    return [
        channel
        for channel in (part.strip().lower() for part in configured.split(","))
        if channel in allowed
    ]


def _prefer_service_root_on_path() -> None:
    """Make ``import strategies`` resolve to the package, not ``strategies.py``.

    Cron runs ``python strategies/health_probe.py`` with ``PYTHONPATH`` set to
    the service root. Python still inserts the script directory at
    ``sys.path[0]``, and ``strategies/strategies.py`` is a module. The import
    ``strategies.redk`` then fails with ``ModuleNotFoundError: No module named
    'strategies.redk'; 'strategies' is not a package``. The ``strategies/redk``
    package itself is present; PRs #49/#50 did not move it.
    """
    root = str(ROOT)
    loaded = sys.modules.get("strategies")
    shadowed = loaded is not None and getattr(loaded, "__path__", None) is None
    script_dir_first = False
    if sys.path and sys.path[0]:
        try:
            script_dir_first = Path(sys.path[0]).resolve() == (ROOT / "strategies").resolve()
        except OSError:
            script_dir_first = False
    if shadowed:
        del sys.modules["strategies"]
    if shadowed or script_dir_first or root not in sys.path:
        if root in sys.path:
            sys.path.remove(root)
        sys.path.insert(0, root)


def _load_dispatch_markdown():
    """Return ``strategies.redk.common.dispatch_markdown`` despite script-dir shadowing."""
    _prefer_service_root_on_path()
    from strategies.redk.common import dispatch_markdown

    return dispatch_markdown


def _alert_source_id(alert: dict[str, Any]) -> str:
    return str(alert.get("source_id") or "unknown")


def _failed_dispatch(alert: dict[str, Any], exc: BaseException) -> dict[str, Any]:
    return {
        "source_id": _alert_source_id(alert),
        "status": "failed",
        "result": {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"},
    }


def _dispatch_status(result: Any) -> str:
    if isinstance(result, dict) and result.get("skipped"):
        return "skipped"
    if isinstance(result, dict) and result.get("ok"):
        return "sent"
    return "failed"


def dispatch_cron_alerts(
    alerts: list[dict[str, Any]], *, dry_run: bool = False
) -> list[dict[str, Any]]:
    """Send at most one alert per source/day through configured D3-style channels.

    One source that fails to format or send is logged and marked ``failed``.
    The remaining alerts are still dispatched, and this function does not raise.
    """
    if not alerts:
        return []
    try:
        dispatch_markdown = _load_dispatch_markdown()
    except Exception as exc:  # noqa: BLE001 - probe must outlive a broken dispatcher
        logger.exception("cron alert dispatcher import failed")
        return [_failed_dispatch(alert, exc) for alert in alerts]

    channels = _alert_channels()
    mail_to = os.getenv(CRON_ALERT_EMAIL_ENV, "").strip()
    day = now_bj().strftime("%Y-%m-%d")
    dispatched: list[dict[str, Any]] = []
    for alert in alerts:
        source_id = _alert_source_id(alert)
        health = alert.get("health") or {}
        reasons = "；".join(str(item) for item in health.get("reasons") or [])
        content = (
            f"- source: {source_id}\n"
            f"- task_id: {alert.get('task_id')}\n"
            f"- last_run_at: {alert.get('last_run_at') or 'N/A'}\n"
            f"- last_success_at: {health.get('last_success_at') or 'N/A'}\n"
            f"- 原因: {reasons or 'cron 停滞'}\n"
            f"- last_error: {alert.get('last_error') or 'N/A'}"
        )
        try:
            result = dispatch_markdown(
                f"fin-data cron 停滞：{source_id}",
                content,
                event_key=f"cron_health_{source_id}_{day}",
                report_name=f"cron-health-{source_id}-{day}.md",
                dry_run=dry_run,
                channels=channels,
                mail_to=mail_to,
            )
        except Exception as exc:  # noqa: BLE001 - one source must not abort the probe
            logger.exception("cron alert dispatch failed source_id=%s", source_id)
            dispatched.append(_failed_dispatch(alert, exc))
            continue
        dispatched.append(
            {"source_id": source_id, "status": _dispatch_status(result), "result": result}
        )
    return dispatched


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.getenv("FIN_DATA_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--timeout", type=float, default=float(os.getenv("FIN_DATA_PROBE_TIMEOUT", "5")))
    parser.add_argument("--workers", type=int, default=int(os.getenv("FIN_DATA_PROBE_WORKERS", "8")))
    parser.add_argument("--limit", type=int, default=0, help="Probe only the first N discovered endpoints")
    parser.add_argument("--tier", type=str, default="safe", choices=["safe", "full"],
                        help="Probe tier: safe (no external APIs, every 5 min) or full (all endpoints, hourly)")
    parser.add_argument("--no-write", action="store_true", help="Print only; do not write logs")
    parser.add_argument("--no-alert", action="store_true", help="Do not dispatch cron stall alerts")
    args = parser.parse_args(argv)

    load_env_file(ROOT / ".env")

    started_at = now_bj()
    run_id = started_at.strftime("%Y%m%dT%H%M%S%z")
    base_url = args.base_url.rstrip("/")
    headers = {
        PROBE_HEADER: "1",
        "X-FinProbe": "1",
        "User-Agent": "fin-data-health-probe/1.0",
    }
    admin_password = os.getenv("FIN_DATA_ADMIN_PASSWORD")
    if admin_password:
        headers["X-Admin-Password"] = admin_password

    endpoints = discover(base_url, args.timeout)
    endpoints = filter_endpoints_by_tier(endpoints, args.tier)
    if args.limit and args.limit > 0:
        endpoints = endpoints[: args.limit]

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = [pool.submit(probe_one, base_url, ep, args.timeout, headers) for ep in endpoints]
        for fut in as_completed(futures):
            results.append(fut.result())

    counts: dict[str, int] = {"200": 0, "2xx": 0, "4xx": 0, "5xx": 0, "timeout": 0, "error": 0}
    for row in results:
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
    results.sort(key=lambda r: (r["path_template"], r["method"]))
    finished_at = now_bj()
    summary = {
        "run_id": run_id,
        "base_url": base_url,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "duration_sec": round((finished_at - started_at).total_seconds(), 2),
        "total": len(results),
        "ok_200": counts.get("200", 0),
        "http_2xx_non_200": counts.get("2xx", 0),
        "http_4xx": counts.get("4xx", 0),
        "http_5xx": counts.get("5xx", 0),
        "timeout": counts.get("timeout", 0),
        "error": counts.get("error", 0),
        "tier": args.tier,
    }
    try:
        cron_alerts = fetch_cron_alerts(base_url, args.timeout, headers)
        alert_error = None
    except Exception as exc:  # noqa: BLE001 - endpoint probe remains successful
        cron_alerts = []
        alert_error = f"{exc.__class__.__name__}: {exc}"
    dispatch_error = None
    try:
        alert_dispatches = [] if args.no_alert else dispatch_cron_alerts(cron_alerts)
    except Exception as exc:  # noqa: BLE001 - endpoint probe remains successful
        logger.exception("cron alert dispatch aborted")
        alert_dispatches = []
        dispatch_error = f"{exc.__class__.__name__}: {exc}"
    summary["cron_health"] = {
        "alerts": cron_alerts,
        "alert_count": len(cron_alerts),
        "dispatches": alert_dispatches,
        "dispatch_suppressed": bool(args.no_alert),
        "error": alert_error,
        "dispatch_error": dispatch_error,
    }
    if not args.no_write:
        write_outputs(results, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
