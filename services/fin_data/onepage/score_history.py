"""Persist OnePage 评分/评级历史（append-only，按 code 分文件）。

风格与 query_history.py 一致：JSON 文件 + 原子写入 + 0600。
旧一期数据不回溯；每次生成/重算追加一条。
"""

from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import re
import tempfile
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("fin-data.onepage.score_history")

DEFAULT_HISTORY_DIR = Path(__file__).resolve().parent.parent / "data" / "onepage_score_history"
HISTORY_DIR = Path(os.getenv("ONEPAGE_SCORE_HISTORY_DIR", str(DEFAULT_HISTORY_DIR)))
MAX_HISTORY_ITEMS = 365

_SAFE_CODE_RE = re.compile(r"^\d{6}$")
_BREAKDOWN_KEYS = ("business", "company", "finance", "price", "catalyst")
_APPEND_GUARD = threading.Lock()


def _normalise_code(code: Any) -> str | None:
    if not isinstance(code, str):
        return None
    value = code.strip()
    return value if _SAFE_CODE_RE.fullmatch(value) else None


def _positive_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _max_items() -> int:
    return _positive_int(
        os.getenv("ONEPAGE_SCORE_HISTORY_MAX_ITEMS", str(MAX_HISTORY_ITEMS)),
        MAX_HISTORY_ITEMS,
    )


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _path_for(code: str) -> Path:
    return Path(HISTORY_DIR) / f"{code}.json"


def _normalise_breakdown(raw: Any) -> dict[str, float | None]:
    source = raw if isinstance(raw, Mapping) else {}
    return {key: _as_float(source.get(key)) for key in _BREAKDOWN_KEYS}


def _normalise_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    code = _normalise_code(str(raw.get("code") or ""))
    if code is None:
        return None
    score = _as_float(raw.get("score"))
    if score is None:
        score = _as_float(raw.get("total"))
    return {
        "code": code,
        "as_of": str(raw.get("as_of") or "").strip()[:10],
        "score": score,
        "rating": str(raw.get("rating") or "").strip() or None,
        "breakdown": _normalise_breakdown(raw.get("breakdown")),
        "style": str(raw.get("style") or "").strip() or None,
        "industry_class": str(raw.get("industry_class") or "").strip() or None,
        "recorded_at": str(raw.get("recorded_at") or "").strip(),
    }


def _sort_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        items,
        key=lambda item: (item.get("as_of") or "", item.get("recorded_at") or ""),
    )


def _collapse_adjacent(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop consecutive identical observations after chronological sort."""
    collapsed: list[dict[str, Any]] = []
    for item in items:
        if collapsed and _same_observation(collapsed[-1], item):
            continue
        collapsed.append(item)
    return collapsed


def _latest_recorded(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not items:
        return None
    return max(items, key=lambda item: str(item.get("recorded_at") or ""))


def _is_placeholder_score(item: Mapping[str, Any]) -> bool:
    """True when most dimensions are the 50-neutral fill from missing coverage."""
    breakdown = item.get("breakdown") if isinstance(item.get("breakdown"), Mapping) else {}
    return sum(1 for key in _BREAKDOWN_KEYS if breakdown.get(key) == 50.0) >= 3


def _read_items(code: str) -> list[dict[str, Any]]:
    path = _path_for(code)
    try:
        if not path.is_file():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        log.warning("onepage score history read failed path=%s error=%s", path, exc)
        return []

    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("items"), list):
        raw_items = payload["items"]
    else:
        return []

    items = [item for raw in raw_items if (item := _normalise_item(raw)) is not None]
    if any(not _is_placeholder_score(item) for item in items):
        items = [item for item in items if not _is_placeholder_score(item)]
    return _collapse_adjacent(_sort_items(items))


def _write_items(code: str, items: list[dict[str, Any]]) -> None:
    path = _path_for(code)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"code": code, "items": items}, ensure_ascii=False, indent=2)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        dir=str(path.parent),
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def _same_observation(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    return (
        left.get("as_of") == right.get("as_of")
        and left.get("score") == right.get("score")
        and left.get("rating") == right.get("rating")
        and left.get("breakdown") == right.get("breakdown")
    )


def list_history(code: Any, limit: int | None = None) -> list[dict[str, Any]]:
    """Return chronological score history for one stock."""
    normalized = _normalise_code(code)
    if normalized is None:
        return []
    cap = _positive_int(limit, _max_items())
    cap = min(cap, _max_items())
    items = _read_items(normalized)
    return items[-cap:] if cap < len(items) else items


def append(
    code: Any,
    *,
    as_of: Any = "",
    score: Any = None,
    rating: Any = "",
    breakdown: Mapping[str, Any] | None = None,
    style: Any = None,
    industry_class: Any = None,
) -> list[dict[str, Any]]:
    """Append one score observation. Identical consecutive rows are skipped."""
    normalized = _normalise_code(code)
    if normalized is None:
        return []

    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")
    item = _normalise_item(
        {
            "code": normalized,
            "as_of": as_of,
            "score": score,
            "rating": rating,
            "breakdown": breakdown or {},
            "style": style,
            "industry_class": industry_class,
            "recorded_at": now,
        }
    )
    if item is None or item["score"] is None:
        return list_history(normalized)

    lock_path = _path_for(normalized).with_suffix(".json.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _APPEND_GUARD, lock_path.open("a", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            items = _read_items(normalized)
            latest = _latest_recorded(items)
            if latest and _same_observation(latest, item):
                return items
            has_real = any(not _is_placeholder_score(row) for row in items)
            if _is_placeholder_score(item) and has_real:
                return items
            items.append(item)
            items = _collapse_adjacent(_sort_items(items))[-_max_items():]
            try:
                _write_items(normalized, items)
            except OSError as exc:
                log.warning("onepage score history write failed code=%s error=%s", normalized, exc)
            return items
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def clear(code: Any | None = None) -> list[dict[str, Any]]:
    """Remove one code file, or the whole store when ``code`` is omitted."""
    if code is None:
        path = Path(HISTORY_DIR)
        try:
            if path.is_dir():
                for child in path.glob("*.json"):
                    child.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("onepage score history clear-all failed path=%s error=%s", path, exc)
        return []

    normalized = _normalise_code(code)
    if normalized is None:
        return []
    path = _path_for(normalized)
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("onepage score history clear failed path=%s error=%s", path, exc)
    return []


__all__ = [
    "HISTORY_DIR",
    "MAX_HISTORY_ITEMS",
    "append",
    "clear",
    "list_history",
]
