#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared helpers for the red-K short-wave paper-trade strategy."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests


BEIJING_TZ = timezone(timedelta(hours=8))
FIN_DATA_DIR = Path(__file__).resolve().parents[2]
DEFAULT_BASE_URL = "http://localhost:8000"
LOG_PATH = Path(os.environ.get("REDK_LOG_PATH", "/tmp/redk_strategy.log"))
REPORT_DIR = Path(
    os.environ.get("REDK_REPORT_DIR", str(FIN_DATA_DIR / "data" / "redk_reports"))
)
PUSH_STATE_PATH = Path(
    os.environ.get("REDK_PUSH_STATE_PATH", str(FIN_DATA_DIR / "data" / "redk_push_state.json"))
)
DISPATCH_PATH = Path(
    os.environ.get(
        "REDK_DISPATCH_PATH",
        str(FIN_DATA_DIR.parents[1] / "agents/stock-tracker/scripts/dispatch.py"),
    )
)
AGIM_ENV_PATH = Path(os.environ.get("REDK_AGIM_ENV_PATH", "/root/.agim/env"))

STRATEGY_NAME = os.environ.get("REDK_STRATEGY_NAME", "redk-short-wave")
STRATEGY_VERSION = os.environ.get("REDK_STRATEGY_VERSION", "deepseek-v4-pro")
BENCHMARK_CODE = os.environ.get("REDK_BENCHMARK_CODE", "sh000300")

WEEKLY_BUDGET = float(os.environ.get("REDK_WEEKLY_BUDGET", "20000"))
TARGET_BUY_COUNT = int(os.environ.get("REDK_TARGET_BUY_COUNT", "8"))
BASE_SLOT_AMOUNT = WEEKLY_BUDGET / TARGET_BUY_COUNT
HALF_POSITION_PREFIXES = ("300", "688")


def now_iso() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def today_str() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def log(message: str, level: str = "INFO") -> None:
    line = f"{now_iso()} [{level}] {message}"
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line)


def _push_state() -> dict[str, Any]:
    try:
        value = json.loads(PUSH_STATE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def notification_sent(event_key: str) -> bool:
    """Return whether a DingTalk event was acknowledged successfully before."""
    return bool(event_key and event_key in _push_state())


def mark_notification_sent(event_key: str) -> None:
    if not event_key:
        return
    state = _push_state()
    state[event_key] = {"sent_at": now_iso()}
    PUSH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp_path = PUSH_STATE_PATH.with_suffix(PUSH_STATE_PATH.suffix + ".tmp")
    temp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_path.replace(PUSH_STATE_PATH)


def write_markdown_report(report_name: str, content: str) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORT_DIR / Path(report_name).name
    report_path.write_text(content, encoding="utf-8")
    return report_path


def dispatch_markdown(
    title: str,
    content: str,
    *,
    event_key: str = "",
    report_name: str = "redk-notification.md",
    dry_run: bool = False,
    channels: list[str] | None = None,
    mail_to: str = "",
) -> dict[str, Any]:
    """Send one markdown report through the shared channel dispatcher.

    The state marker is written only after dispatch reports success, so a failed
    channel can be retried without suppressing the event permanently.
    """
    if dry_run:
        log(f"DRY-RUN skip channel dispatch title={title}")
        return {"ok": True, "dry_run": True, "skipped": True}
    if event_key and notification_sent(event_key):
        return {"ok": True, "skipped": True, "reason": "already_sent", "event_key": event_key}
    if not DISPATCH_PATH.is_file():
        result = {"ok": False, "error": f"dispatch_not_found: {DISPATCH_PATH}"}
        log(str(result), "ERROR")
        return result

    report_path = write_markdown_report(report_name, content)
    python_bin = os.environ.get("REDK_DISPATCH_PYTHON", sys.executable)
    selected_channels = [
        channel
        for channel in (channels or ["dingtalk"])
        if channel in {"dingtalk", "email"}
    ]
    if not selected_channels:
        return {"ok": False, "error": "no_supported_notification_channel"}
    dispatch_args = [
        python_bin,
        str(DISPATCH_PATH),
        "--title",
        title,
        "--md",
        str(report_path),
        "--channels",
        ",".join(selected_channels),
    ]
    if mail_to:
        dispatch_args.extend(["--mail-to", mail_to])
    # The webhook is operator-managed in /root/.agim/env. Use bash only to
    # source that file; all user/data arguments remain positional and quoted.
    command = [
        "/bin/bash",
        "-lc",
        "set -a; if [ -f \"$1\" ]; then . \"$1\"; fi; set +a; shift; exec \"$@\"",
        "redk-dispatch",
        str(AGIM_ENV_PATH),
        *dispatch_args,
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        result = {"ok": False, "error": f"dispatch_exception: {exc}"}
        log(str(result), "ERROR")
        return result

    try:
        result = json.loads(completed.stdout or "")
    except ValueError:
        result = {
            "ok": False,
            "error": "dispatch_invalid_json",
            "returncode": completed.returncode,
            "stdout": (completed.stdout or "")[-1000:],
            "stderr": (completed.stderr or "")[-1000:],
        }
    if not isinstance(result, dict):
        result = {"ok": False, "error": "dispatch_invalid_result", "result": result}
    if completed.returncode != 0:
        result["ok"] = False
        result.setdefault("returncode", completed.returncode)
    if result.get("ok"):
        if event_key:
            mark_notification_sent(event_key)
        log(f"Channel dispatch succeeded title={title} event={event_key or '-'}")
    else:
        log(f"Channel dispatch failed title={title}: {result}", "ERROR")
    return result


def load_dotenv() -> None:
    env_file = FIN_DATA_DIR / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value


def base_url() -> str:
    return os.environ.get("FIN_DATA_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def admin_password() -> str:
    load_dotenv()
    return os.environ.get("FIN_DATA_ADMIN_PASSWORD", "")


def is_dry_run(flag: bool = False) -> bool:
    return flag or os.environ.get("DRY_RUN", "").strip() in {"1", "true", "TRUE", "yes", "YES"}


def request_json(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    admin: bool = False,
    timeout: float = 30.0,
) -> dict[str, Any]:
    url = f"{base_url()}{path}"
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if admin:
        pw = admin_password()
        if not pw:
            return {"ok": False, "http_status": 0, "error": "missing_FIN_DATA_ADMIN_PASSWORD"}
        headers["X-Admin-Password"] = pw

    try:
        resp = requests.request(
            method,
            url,
            params=params,
            data=data,
            headers=headers,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        log(f"API request failed {method} {path}: {exc}", "ERROR")
        return {"ok": False, "http_status": 0, "error": str(exc)}

    text = resp.text or "{}"
    try:
        payload: Any = resp.json()
    except ValueError:
        payload = {"raw": text[:800]}
    if not isinstance(payload, dict):
        payload = {"data": payload}
    if resp.status_code >= 400:
        payload.setdefault("ok", False)
        payload.setdefault("http_status", resp.status_code)
        log(f"API returned {resp.status_code} for {method} {path}: {payload}", "ERROR")
    return payload


def items_from(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items = payload.get("items") if isinstance(payload, dict) else None
    return [x for x in (items or []) if isinstance(x, dict)]


def api_failed(payload: dict[str, Any]) -> bool:
    if not payload:
        return True
    if payload.get("ok") is False:
        return True
    return bool(payload.get("error") or payload.get("detail"))


def normalize_code(code: Any) -> str:
    raw = str(code or "").strip().upper()
    if not raw:
        return ""
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) >= 6:
        return digits[:6]
    return raw


def to_ts_code(code: Any) -> str:
    raw = str(code or "").strip().upper()
    if raw.endswith((".SH", ".SZ", ".BJ")):
        return raw
    norm = normalize_code(raw)
    if norm.startswith(("60", "68", "90")):
        return f"{norm}.SH"
    if norm.startswith(("00", "30", "20")):
        return f"{norm}.SZ"
    if norm.startswith(("43", "83", "87", "88", "92")):
        return f"{norm}.BJ"
    return norm


def to_realtime_symbol(code: Any) -> str:
    norm = normalize_code(code)
    if norm.startswith(("60", "68", "90")):
        return f"sh{norm}"
    if norm.startswith(("00", "30", "20")):
        return f"sz{norm}"
    if norm.startswith(("43", "83", "87", "88", "92")):
        return f"bj{norm}"
    return norm.lower()


def parse_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    try:
        return float(str(value).strip().replace("%", ""))
    except (TypeError, ValueError):
        return default


def parse_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def normalize_return_rate(value: Any) -> float:
    """Return decimal rate. Values over 1.5 are treated as legacy percent points."""
    rate = parse_float(value, 0.0) or 0.0
    if abs(rate) > 1.5:
        return rate / 100.0
    return rate


def yyyymmdd(date_str: str) -> str:
    return date_str.replace("-", "")


def date_from_yyyymmdd(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if len(raw) != 8 or not raw.isdigit():
        return None
    try:
        return datetime.strptime(raw, "%Y%m%d")
    except ValueError:
        return None


def quote_price(item: dict[str, Any]) -> float | None:
    for key in ("last", "price", "current", "latest", "close"):
        price = parse_float(item.get(key))
        if price is not None and price > 0:
            return price
    return None


def quote_pct_chg(item: dict[str, Any]) -> float | None:
    for key in ("pct_chg", "pct", "change_pct", "change_percent", "percent", "changePercent"):
        pct = parse_float(item.get(key))
        if pct is not None:
            return pct
    return None


def fetch_realtime_quotes(codes: list[str]) -> dict[str, dict[str, Any]]:
    mapping = {to_realtime_symbol(code): normalize_code(code) for code in codes if normalize_code(code)}
    if not mapping:
        return {}
    payload = request_json(
        "GET",
        "/api/v1/realtime/quotes",
        params={"symbols": ",".join(mapping.keys())},
        timeout=20,
    )
    if api_failed(payload):
        return {}

    out: dict[str, dict[str, Any]] = {}
    for item in items_from(payload):
        symbol = str(item.get("symbol") or "").strip().lower()
        code = normalize_code(item.get("code") or item.get("ts_code") or symbol)
        if not code and symbol in mapping:
            code = mapping[symbol]
        price = quote_price(item)
        if not code or price is None:
            continue
        out[code] = {
            "price": price,
            "pct_chg": quote_pct_chg(item),
            "trade_time": item.get("time") or item.get("trade_time") or now_iso(),
            "raw": item,
        }
    return out


def list_open_positions() -> list[dict[str, Any]]:
    payload = request_json(
        "GET",
        "/api/v1/paper-trade/positions",
        params={"status": "open", "limit": 500},
        timeout=30,
    )
    if api_failed(payload):
        return []
    return items_from(payload)


def redk_open_positions() -> list[dict[str, Any]]:
    return [p for p in list_open_positions() if p.get("strategy_name") == STRATEGY_NAME]


def close_position(
    position_id: int,
    sell_price: float,
    close_reason: str,
    *,
    quantity: int | None = None,
    dry_run: bool = False,
    sell_time: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "sell_price": sell_price,
        "sell_time": sell_time or now_iso(),
        "close_reason": close_reason,
    }
    if quantity is not None:
        payload["quantity"] = int(quantity)
    if dry_run:
        log(f"DRY-RUN close position#{position_id}: {payload}")
        return {"ok": True, "dry_run": True, "position_id": position_id, **payload}
    return request_json(
        "POST",
        f"/api/v1/paper-trade/positions/{position_id}/close",
        body=payload,
        admin=True,
        timeout=30,
    )


def print_json(data: dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def fail(message: str, code: int = 1) -> int:
    log(message, "ERROR")
    return code


if str(FIN_DATA_DIR) not in sys.path:
    sys.path.insert(0, str(FIN_DATA_DIR))
