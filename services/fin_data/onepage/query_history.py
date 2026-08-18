"""Persist OnePage 报告查询历史（按股票去重，最近检索在前）。

风格与 llm_settings.py / page_cache.py 一致：JSON 文件 + 原子写入 + 0600。
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


log = logging.getLogger("fin-data.onepage.query_history")

DEFAULT_HISTORY_PATH = Path(__file__).resolve().parent.parent / "data" / "onepage_history.json"
HISTORY_PATH = Path(os.getenv("ONEPAGE_HISTORY_PATH", str(DEFAULT_HISTORY_PATH)))
MAX_HISTORY_ITEMS = 20

_SAFE_CODE_RE = re.compile(r"^\d{6}$")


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
    return _positive_int(os.getenv("ONEPAGE_HISTORY_MAX_ITEMS", str(MAX_HISTORY_ITEMS)), MAX_HISTORY_ITEMS)


def _normalise_item(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    code = _normalise_code(str(raw.get("code") or ""))
    if code is None:
        return None
    name = str(raw.get("name") or "").strip()
    last_query_at = str(raw.get("last_query_at") or "").strip()
    return {"code": code, "name": name, "last_query_at": last_query_at}


def _sort_items(items: list[dict[str, str]]) -> list[dict[str, str]]:
    return sorted(items, key=lambda item: item.get("last_query_at") or "", reverse=True)


def _read_items() -> list[dict[str, str]]:
    path = Path(HISTORY_PATH)
    try:
        if not path.is_file():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        log.warning("onepage query history read failed path=%s error=%s", path, exc)
        return []

    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("items"), list):
        raw_items = payload["items"]
    else:
        return []

    seen: set[str] = set()
    items: list[dict[str, str]] = []
    for raw in raw_items:
        item = _normalise_item(raw)
        if item is None or item["code"] in seen:
            continue
        seen.add(item["code"])
        items.append(item)
    return _sort_items(items)


def _write_items(items: list[dict[str, str]]) -> None:
    path = Path(HISTORY_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"items": items}, ensure_ascii=False, indent=2)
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


def list_history(limit: int | None = None) -> list[dict[str, str]]:
    """Return history newest-first, capped by ``limit`` or the store max."""
    cap = _positive_int(limit, _max_items())
    cap = min(cap, _max_items())
    return _read_items()[:cap]


def record(code: Any, name: str = "") -> list[dict[str, str]]:
    """Upsert one query record and return the newest-first list."""
    normalized = _normalise_code(code)
    if normalized is None:
        return list_history()

    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")
    cleaned_name = str(name or "").strip()
    existing = _read_items()
    previous = next((item for item in existing if item["code"] == normalized), None)
    items = [item for item in existing if item["code"] != normalized]
    items.insert(
        0,
        {
            "code": normalized,
            "name": cleaned_name or (previous["name"] if previous else ""),
            "last_query_at": now,
        },
    )
    items = _sort_items(items)[: _max_items()]
    try:
        _write_items(items)
    except OSError as exc:
        log.warning("onepage query history write failed code=%s error=%s", normalized, exc)
    return items


def clear() -> list[dict[str, str]]:
    """Remove the history file and return an empty list."""
    path = Path(HISTORY_PATH)
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("onepage query history clear failed path=%s error=%s", path, exc)
    return []


__all__ = [
    "HISTORY_PATH",
    "MAX_HISTORY_ITEMS",
    "clear",
    "list_history",
    "record",
]
