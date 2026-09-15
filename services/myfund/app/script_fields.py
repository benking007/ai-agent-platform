"""Discover gate-addressable script fields and merge their cached metadata."""

import json
import logging
import re
import time

from .db import get_conn, is_mysql

logger = logging.getLogger(__name__)


def discover_fields(data) -> list[dict]:
    """Expose top-level fields and one dictionary level; arrays/null are objects."""
    if not isinstance(data, dict):
        return []
    fields = []

    def add(path, value):
        kind = (
            "bool"
            if isinstance(value, bool)
            else "number"
            if isinstance(value, (int, float))
            else "string"
            if isinstance(value, str)
            else "object"
        )
        sample = (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        )
        fields.append({"path": path, "type": kind, "example": sample[:200]})

    for key, value in data.items():
        if not isinstance(key, str) or not re.fullmatch(r"[^.\s]+", key):
            continue
        if len(key) <= 128:
            add(key, value)
        if isinstance(value, dict):
            for child, leaf in value.items():
                if not isinstance(child, str) or not re.fullmatch(r"[^.\s]+", child):
                    continue
                path = f"{key}.{child}"
                if len(path) <= 128:
                    add(path, leaf)
    return fields


def cache_fields(script_key: str, fields: list[dict]) -> None:
    # Legacy script keys may be 128 chars; never truncate into another key's cache.
    if not fields or len(script_key) > 64:
        return
    suffix = (
        "ON DUPLICATE KEY UPDATE type = VALUES(type), sample = VALUES(sample), "
        "updated_at = VALUES(updated_at)"
        if is_mysql()
        else "ON CONFLICT(script_key, path) DO UPDATE SET type = excluded.type, "
        "sample = excluded.sample, updated_at = excluded.updated_at"
    )
    now = time.time()
    try:
        with get_conn() as conn:
            for field in fields:
                conn.execute(
                    "INSERT INTO script_field_cache "
                    "(script_key, path, type, sample, updated_at) VALUES (?, ?, ?, ?, ?) "
                    + suffix,
                    (script_key, field["path"], field["type"], field["example"], now),
                )
    except Exception:
        # Discovery is auxiliary: a cache outage must not change a gate verdict.
        logger.warning("Cannot cache fields for script %s", script_key, exc_info=True)


def cached_fields() -> dict[str, list[dict]]:
    result = {}
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT script_key, path, type, sample FROM script_field_cache "
                "ORDER BY script_key, path"
            ).fetchall()
        for row in rows:
            result.setdefault(row["script_key"], []).append(
                {"path": row["path"], "type": row["type"], "example": row["sample"]}
            )
    except Exception:
        logger.warning("Cannot read script field cache", exc_info=True)
    return result


def merge_outputs(declared, discovered: list[dict]) -> list[dict]:
    """First declaration wins; append cached paths in deterministic order."""
    merged, seen = [], set()
    for field in (declared if isinstance(declared, list) else []) + sorted(
        discovered, key=lambda field: field["path"]
    ):
        if not isinstance(field, dict):
            continue
        path = field.get("path")
        if not isinstance(path, str) or not path or path in seen:
            continue
        merged.append(dict(field))
        seen.add(path)
    return merged
