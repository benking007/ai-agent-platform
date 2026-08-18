"""Persist full OnePage input data for the Agim agent to inspect on demand.

The interactive prompt only contains a compact, recent slice of the data.  The
JSON written here remains the source of truth for an Agim job that needs to
look up an older factor, research record, or event.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Mapping


log = logging.getLogger("fin-data.onepage.llm_file_store")

DEFAULT_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "onepage_llm_cache"
CACHE_DIR = Path(os.getenv("ONEPAGE_LLM_CACHE_DIR", str(DEFAULT_CACHE_DIR)))
MAX_CACHE_FILES = 200
MAX_INDEX_CHARS = 8_000

_SAFE_CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_IMPORTANT_PATHS = (
    "factors.history",
    "research.records",
    "valuation.history",
    "fundamental.cashflow_history",
    "kline.ohlc_qfq",
    "kline.ohlc",
    "northbound.items",
    "events.dividend.items",
    "events.share_float.items",
    "events.repurchase.items",
)
_PATH_PRIORITY = {path: index for index, path in enumerate(_IMPORTANT_PATHS)}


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


def _json_payload(summary: Any) -> str | None:
    try:
        return json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False)
    except (TypeError, ValueError, OverflowError) as exc:
        log.warning("onepage LLM cache cannot serialize summary: %s", exc)
        return None


def _file_sort_key(path: Path) -> tuple[int, str]:
    try:
        return (path.stat().st_mtime_ns, path.name)
    except OSError:
        return (0, path.name)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("onepage LLM cache cleanup failed path=%s error=%s", path, exc)


def _cleanup_cache(code: str, newest: Path) -> None:
    """Keep one file for ``code`` and enforce the global cache cap."""
    try:
        same_code = [
            path
            for path in CACHE_DIR.glob(f"{code}_*.json")
            if path.is_file() and path != newest
        ]
        for path in same_code:
            _unlink_quietly(path)

        all_files = [path for path in CACHE_DIR.glob("*.json") if path.is_file()]
        max_files = _positive_int_env("ONEPAGE_LLM_CACHE_MAX_FILES", MAX_CACHE_FILES)
        for path in sorted(all_files, key=_file_sort_key, reverse=True)[max_files:]:
            _unlink_quietly(path)
    except OSError as exc:
        # Cache maintenance must never make interpretation unavailable.
        log.warning("onepage LLM cache cleanup unavailable error=%s", exc)


def save(code: Any, summary: Any) -> Path | None:
    """Write ``summary`` to the OnePage cache and return its absolute path.

    The payload is deliberately written without an envelope so an Agim agent
    can read the exact aggregate structure that the caller received.
    Invalid input or an unwritable cache is reported as ``None`` rather than
    breaking the interpretation fallback path.
    """
    normalized_code = _normalise_code(code)
    payload = _json_payload(summary)
    if normalized_code is None or payload is None:
        return None

    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
        filename = f"{normalized_code}_{timestamp}.json"
        target = CACHE_DIR / filename
        temporary = CACHE_DIR / f".{filename}.{os.getpid()}.{time.time_ns()}.tmp"
        try:
            temporary.write_text(payload, encoding="utf-8")
            os.replace(temporary, target)
        finally:
            _unlink_quietly(temporary)
        _cleanup_cache(normalized_code, target)
        return target.resolve()
    except (OSError, ValueError) as exc:
        log.warning("onepage LLM cache write failed code=%s error=%s", normalized_code, exc)
        return None


def _iter_record_lists(value: Any, prefix: str = "") -> Iterator[tuple[str, int]]:
    if isinstance(value, list):
        yield prefix or "<root>", len(value)
        return
    if not isinstance(value, Mapping):
        return
    for key, child in value.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        yield from _iter_record_lists(child, path)


def _field_description(path: str) -> str:
    exact = {
        "factors.history": "完整技术因子历史",
        "research.records": "完整研报记录",
        "valuation.history": "完整估值历史",
        "fundamental.cashflow_history": "完整现金流历史",
        "kline.ohlc_qfq": "完整复权K线历史",
        "kline.ohlc": "完整原始K线历史",
        "northbound.items": "完整北向持股记录",
        "events.dividend.items": "完整分红事件",
        "events.share_float.items": "完整解禁事件",
        "events.repurchase.items": "完整回购事件",
    }
    if path in exact:
        return exact[path]
    leaf = path.rsplit(".", 1)[-1]
    return f"完整 {leaf} 记录"


def build_file_index(path: Any, summary: Any) -> str:
    """Return a compact, human-readable index for the persisted JSON file."""
    file_path = str(path) if path not in (None, "") else "（文件未生成）"
    lines = [
        "【完整数据文件索引】",
        f"完整数据文件：{file_path}",
        "字段路径 → 文件路径；记录数；说明：",
    ]
    try:
        records = list(_iter_record_lists(summary))
    except (TypeError, ValueError, RecursionError) as exc:
        log.warning("onepage LLM cache index failed error=%s", exc)
        records = []

    records.sort(key=lambda item: (_PATH_PRIORITY.get(item[0], len(_PATH_PRIORITY)), item[0]))
    if not records:
        lines.append(f"- （无列表字段） → {file_path}；0 条；完整聚合数据")
    else:
        for field_path, count in records:
            lines.append(
                f"- {field_path} → {file_path}；{count} 条；{_field_description(field_path)}"
            )

    index = "\n".join(lines)
    if len(index) <= MAX_INDEX_CHARS:
        return index
    return index[: MAX_INDEX_CHARS - 32].rstrip() + "\n- ……其余字段索引已截断"


__all__ = ["CACHE_DIR", "MAX_CACHE_FILES", "build_file_index", "save"]
