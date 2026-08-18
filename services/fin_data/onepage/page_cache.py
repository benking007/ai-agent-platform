"""Persist OnePage aggregate + AI interpretation in one file per stock code.

查询命中时直接返回缓存；「重新评估」绕过缓存强制重建。AI 解读与聚合数据
共用同一条目，避免两套键/两套存储。

TTL：聚合默认 4 小时（行情/评分），解读默认 24 小时。关键源失败的半成品
（partial/degraded）改写短 TTL（默认 30 分钟，``ONEPAGE_CACHE_PARTIAL_TTL_MIN``），
GET 时一律标 stale 并后台重建，避免把 503 半成品冻满 4 小时。
旧文件缺少 expires_at 按过期处理；无 degraded 标记但 errors 非空的老缓存
也按 degraded 处理。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping


log = logging.getLogger("fin-data.onepage.page_cache")

DEFAULT_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "onepage_cache"
CACHE_DIR = Path(os.getenv("ONEPAGE_PAGE_CACHE_DIR", str(DEFAULT_CACHE_DIR)))
MAX_CACHE_FILES = 500
DEFAULT_AGGREGATE_TTL_HOURS = 4.0
DEFAULT_INTERPRET_TTL_HOURS = 24.0
DEFAULT_PARTIAL_TTL_MINUTES = 30.0
KEY_SOURCE_ERROR_KEYS = frozenset(
    {
        "income",
        "cashflow",
        "balance_sheet",
        "balancesheet",
        "mainbz",
        "fundamental",
    }
)

_SAFE_CODE_RE = re.compile(r"^\d{6}$")


def _normalise_code(code: Any) -> str | None:
    if not isinstance(code, str):
        return None
    value = code.strip()
    return value if _SAFE_CODE_RE.fullmatch(value) else None


def _positive_int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _positive_float_env(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def aggregate_ttl_hours() -> float:
    return _positive_float_env("ONEPAGE_CACHE_TTL_HOURS", DEFAULT_AGGREGATE_TTL_HOURS)


def interpret_ttl_hours() -> float:
    return _positive_float_env("ONEPAGE_INTERPRET_TTL_HOURS", DEFAULT_INTERPRET_TTL_HOURS)


def partial_ttl_minutes() -> float:
    return _positive_float_env("ONEPAGE_CACHE_PARTIAL_TTL_MIN", DEFAULT_PARTIAL_TTL_MINUTES)


def _has_key_source_errors(errors: Any) -> bool:
    if not isinstance(errors, Mapping) or not errors:
        return False
    return any(key in KEY_SOURCE_ERROR_KEYS for key in errors)


def _statements_hollow(aggregate: Mapping[str, Any]) -> bool:
    statements = aggregate.get("statements")
    if not isinstance(statements, Mapping):
        statements = {}
    income = statements.get("income") or aggregate.get("income_rows") or []
    cashflow = statements.get("cashflow") or aggregate.get("cashflow_rows") or []
    balancesheet = statements.get("balancesheet") or aggregate.get("balance_rows") or []
    return not (isinstance(income, list) and income and isinstance(cashflow, list) and cashflow and isinstance(balancesheet, list) and balancesheet)


def aggregate_is_degraded(aggregate: Mapping[str, Any] | None) -> bool:
    """True when the payload is a half-built aggregate that should not freeze for 4h."""
    if not isinstance(aggregate, Mapping):
        return False
    if aggregate.get("degraded") is True:
        return True
    if aggregate.get("status") in {"partial", "degraded"}:
        return True
    return _has_key_source_errors(aggregate.get("errors"))


def is_degraded_entry(entry: Mapping[str, Any] | None) -> bool:
    """Detect degraded cache, including legacy files without a degraded flag."""
    if not isinstance(entry, Mapping):
        return False
    if "degraded" in entry:
        return bool(entry.get("degraded"))
    if entry.get("status") in {"partial", "degraded"}:
        return True
    aggregate = entry.get("aggregate")
    if isinstance(aggregate, Mapping):
        if "degraded" in aggregate:
            return bool(aggregate.get("degraded"))
        if aggregate.get("status") in {"partial", "degraded"}:
            return True
        errors = aggregate.get("errors")
        if isinstance(errors, Mapping) and errors:
            # 老缓存无 degraded 标记：errors 非空即按半成品处理（含茅台 17:45）。
            return True
        if errors and _statements_hollow(aggregate):
            return True
    return False


def _path_for(code: str) -> Path:
    return CACHE_DIR / f"{code}.json"


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    if isinstance(value, dict):
        return {str(key): _json_safe(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_json_safe(child) for child in value]
    if isinstance(value, tuple):
        return [_json_safe(child) for child in value]
    return value


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("onepage page cache cleanup failed path=%s error=%s", path, exc)


def _cleanup(newest: Path | None = None) -> None:
    try:
        files = [path for path in CACHE_DIR.glob("*.json") if path.is_file()]
        max_files = _positive_int_env("ONEPAGE_PAGE_CACHE_MAX_FILES", MAX_CACHE_FILES)
        if newest is not None:
            files = [path for path in files if path != newest]
            keep = max_files - 1
        else:
            keep = max_files
        files.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
        for path in files[max(keep, 0) :]:
            _unlink_quietly(path)
    except OSError as exc:
        log.warning("onepage page cache cleanup unavailable error=%s", exc)


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    local = moment.astimezone()
    return local.isoformat(timespec="seconds")


def _is_past(expires_at: Any, *, now: datetime | None = None) -> bool:
    expires = _parse_iso(expires_at)
    if expires is None:
        return True
    current = now or _now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current >= expires.astimezone(timezone.utc)


def is_aggregate_expired(entry: Mapping[str, Any] | None, *, now: datetime | None = None) -> bool:
    """True when aggregate TTL elapsed, degraded, or the record has no expires_at (legacy)."""
    if not isinstance(entry, Mapping):
        return True
    if is_degraded_entry(entry):
        return True
    if "expires_at" not in entry:
        return True
    return _is_past(entry.get("expires_at"), now=now)


def is_interpret_expired(entry: Mapping[str, Any] | None, *, now: datetime | None = None) -> bool:
    """True when interpret TTL elapsed.

    Legacy files without interpret_expires_at keep a present interpret (grandfather),
    so rolling out TTL does not force a mass LLM refresh.
    """
    if not isinstance(entry, Mapping):
        return True
    interpret = entry.get("interpret")
    if not isinstance(interpret, Mapping):
        return True
    if "interpret_expires_at" not in entry:
        return False
    if entry.get("interpret_expires_at") in (None, ""):
        return True
    return _is_past(entry.get("interpret_expires_at"), now=now)


def load(code: Any) -> dict[str, Any] | None:
    """Load the cache entry for ``code``, or ``None`` on miss / corruption.

    Expired entries are still returned so callers can serve stale-while-revalidate.
    """
    normalized = _normalise_code(code)
    if normalized is None:
        return None
    path = _path_for(normalized)
    try:
        if not path.is_file():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        log.warning("onepage page cache read failed code=%s error=%s", normalized, exc)
        return None
    if not isinstance(payload, dict):
        return None
    aggregate = payload.get("aggregate")
    if not isinstance(aggregate, dict):
        return None
    return payload


def save(
    code: Any,
    *,
    aggregate: Mapping[str, Any] | None = None,
    interpret: Mapping[str, Any] | None = None,
    clear_interpret: bool = False,
) -> Path | None:
    """Merge and persist aggregate / interpret under one code-keyed file."""
    normalized = _normalise_code(code)
    if normalized is None:
        return None

    existing = load(normalized) or {
        "code": normalized,
        "as_of": None,
        "created_at": None,
        "cached_at": None,
        "expires_at": None,
        "interpret_expires_at": None,
        "aggregate": None,
        "interpret": None,
    }

    now = _now()
    if not existing.get("created_at"):
        existing["created_at"] = _iso(now)

    if aggregate is not None:
        existing["aggregate"] = _json_safe(dict(aggregate))
        existing["as_of"] = str(aggregate.get("as_of") or existing.get("as_of") or "")[:10] or None
        degraded = aggregate_is_degraded(aggregate)
        existing["degraded"] = degraded
        existing["status"] = "degraded" if degraded else "fresh"
        ttl = (
            timedelta(minutes=partial_ttl_minutes())
            if degraded
            else timedelta(hours=aggregate_ttl_hours())
        )
        existing["expires_at"] = _iso(now + ttl)
    if clear_interpret:
        existing["interpret"] = None
        existing["interpret_expires_at"] = None
    elif interpret is not None:
        existing["interpret"] = _json_safe(dict(interpret))
        existing["interpret_expires_at"] = _iso(now + timedelta(hours=interpret_ttl_hours()))

    if existing.get("aggregate") is None:
        return None

    existing["code"] = normalized
    existing["cached_at"] = _iso(now)

    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        target = _path_for(normalized)
        temporary = CACHE_DIR / f".{normalized}.{os.getpid()}.{time.time_ns()}.tmp"
        payload = json.dumps(existing, ensure_ascii=False, indent=2, allow_nan=False)
        try:
            temporary.write_text(payload, encoding="utf-8")
            os.replace(temporary, target)
        finally:
            _unlink_quietly(temporary)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        _cleanup(target)
        return target.resolve()
    except (OSError, TypeError, ValueError) as exc:
        log.warning("onepage page cache write failed code=%s error=%s", normalized, exc)
        return None


def invalidate(code: Any) -> bool:
    """Delete the cache file for ``code``. Returns True when removed or absent."""
    normalized = _normalise_code(code)
    if normalized is None:
        return False
    path = _path_for(normalized)
    if not path.exists():
        return True
    try:
        path.unlink()
        return True
    except OSError as exc:
        log.warning("onepage page cache invalidate failed code=%s error=%s", normalized, exc)
        return False


__all__ = [
    "CACHE_DIR",
    "DEFAULT_AGGREGATE_TTL_HOURS",
    "DEFAULT_INTERPRET_TTL_HOURS",
    "DEFAULT_PARTIAL_TTL_MINUTES",
    "KEY_SOURCE_ERROR_KEYS",
    "MAX_CACHE_FILES",
    "aggregate_is_degraded",
    "aggregate_ttl_hours",
    "interpret_ttl_hours",
    "invalidate",
    "is_aggregate_expired",
    "is_degraded_entry",
    "is_interpret_expired",
    "load",
    "partial_ttl_minutes",
    "save",
]
