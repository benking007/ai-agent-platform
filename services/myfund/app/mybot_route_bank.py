# -*- coding: utf-8 -*-
"""P3 题库发版：已发布 bank_version 入库，草稿不进在线决策。"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Mapping

from .db import _is_mysql_conn, get_conn, table_columns
from .mybot_route_correction import list_accepted_examples
from .route_question_bank import (
    BANK_ID,
    BANK_VERSION,
    ROUTE_OPTIONS,
    load_route_question_bank,
    next_bank_version,
    parse_bank_version,
    validate_route_question_bank,
)

logger = logging.getLogger(__name__)

CRITERIA_MIN_EXAMPLES = 2
CACHE_TTL_SEC = 5.0

_cache_lock = threading.Lock()
_published_cache: dict[str, Any] = {"bank": None, "expires": 0.0, "missing": False}

_SQLITE_BANK_DDL = """
CREATE TABLE IF NOT EXISTS route_question_bank (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    version         TEXT NOT NULL UNIQUE,
    status          TEXT NOT NULL,
    questions_json  TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'builtin',
    created_by      INTEGER,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_route_question_bank_status
    ON route_question_bank(status, id);
"""

_MYSQL_BANK_DDL = (
    "CREATE TABLE IF NOT EXISTS route_question_bank ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "version VARCHAR(32) NOT NULL, "
    "status VARCHAR(32) NOT NULL, "
    "questions_json MEDIUMTEXT NOT NULL, "
    "source VARCHAR(32) NOT NULL DEFAULT 'builtin', "
    "created_by BIGINT NULL, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "UNIQUE KEY uq_route_question_bank_version (version), "
    "KEY idx_route_question_bank_status (status, id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)


def invalidate_route_bank_cache() -> None:
    with _cache_lock:
        _published_cache["bank"] = None
        _published_cache["expires"] = 0.0
        _published_cache["missing"] = False


def ensure_route_bank_schema(conn=None) -> None:
    """幂等建 ``route_question_bank``；仅空表时种入内置 v1 一次。"""

    def apply(owned) -> None:
        if not table_columns(owned, "route_question_bank"):
            try:
                if _is_mysql_conn(owned):
                    owned.execute(_MYSQL_BANK_DDL)
                else:
                    owned.executescript(_SQLITE_BANK_DDL)
            except Exception as exc:  # noqa: BLE001 - 缺表则在线 fail-closed
                logger.warning("route_question_bank table unavailable: %s", exc)
                return
        _seed_builtin_if_empty(owned)

    if conn is not None:
        apply(conn)
        return
    with get_conn() as owned:
        apply(owned)


def _seed_builtin_if_empty(conn) -> None:
    if not table_columns(conn, "route_question_bank"):
        return
    row = conn.execute("SELECT COUNT(*) AS n FROM route_question_bank").fetchone()
    count = 0
    if row is not None:
        count = int(row["n"] if hasattr(row, "keys") else row[0])
    if count:
        return
    builtin = load_route_question_bank()
    payload = json.dumps(builtin, ensure_ascii=False)
    conn.execute(
        "INSERT INTO route_question_bank "
        "(version, status, questions_json, source) VALUES (?, ?, ?, ?)",
        (BANK_VERSION, "published", payload, "builtin"),
    )
    logger.info("seeded route_question_bank v1 from builtin constant once")
    invalidate_route_bank_cache()


def load_published_route_bank() -> dict[str, Any] | None:
    """最新已发布题库。草稿不会返回。缺发布行不回退内置常量。"""
    now = time.monotonic()
    with _cache_lock:
        cached = _published_cache["bank"]
        if cached is not None and now < float(_published_cache["expires"]):
            return cached
        if _published_cache["missing"] and now < float(_published_cache["expires"]):
            return None
    loaded = _read_published_route_bank()
    with _cache_lock:
        _published_cache["bank"] = loaded
        _published_cache["missing"] = loaded is None
        _published_cache["expires"] = time.monotonic() + CACHE_TTL_SEC
    return loaded


def _read_published_route_bank() -> dict[str, Any] | None:
    with get_conn() as conn:
        ensure_route_bank_schema(conn)
        if not table_columns(conn, "route_question_bank"):
            return None
        row = conn.execute(
            "SELECT questions_json FROM route_question_bank "
            "WHERE status = 'published' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    try:
        payload = json.loads(row["questions_json"])
    except (TypeError, ValueError, json.JSONDecodeError):
        logger.warning("published route_question_bank json invalid")
        return None
    return validate_route_question_bank(payload)


def list_route_banks() -> dict[str, Any]:
    with get_conn() as conn:
        ensure_route_bank_schema(conn)
        if not table_columns(conn, "route_question_bank"):
            return {"items": []}
        rows = conn.execute(
            "SELECT id, version, status, source, created_by, created_at "
            "FROM route_question_bank ORDER BY id DESC"
        ).fetchall()
    items = []
    for row in rows:
        items.append(
            {
                "id": int(row["id"]),
                "version": str(row["version"] or ""),
                "status": str(row["status"] or ""),
                "source": str(row["source"] or ""),
                "created_by": (
                    int(row["created_by"]) if row["created_by"] is not None else None
                ),
                "created_at": str(row["created_at"] or ""),
            }
        )
    return {"items": items}


def get_route_bank(version: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        if not table_columns(conn, "route_question_bank"):
            return None
        row = conn.execute(
            "SELECT id, version, status, questions_json, source, created_by, "
            "created_at FROM route_question_bank WHERE version = ? LIMIT 1",
            (str(version),),
        ).fetchone()
    if row is None:
        return None
    try:
        questions = json.loads(row["questions_json"])
    except (TypeError, ValueError, json.JSONDecodeError):
        questions = {}
    return {
        "id": int(row["id"]),
        "version": str(row["version"] or ""),
        "status": str(row["status"] or ""),
        "source": str(row["source"] or ""),
        "created_by": int(row["created_by"]) if row["created_by"] is not None else None,
        "created_at": str(row["created_at"] or ""),
        "bank": questions,
    }


def _highest_version(rows: list) -> str:
    if not rows:
        return BANK_VERSION
    best = BANK_VERSION
    best_n = parse_bank_version(BANK_VERSION)
    for row in rows:
        try:
            number = parse_bank_version(str(row["version"] or ""))
        except ValueError:
            continue
        if number > best_n:
            best_n = number
            best = str(row["version"])
    return best


def propose_bank_from_accepted(
    *,
    criteria_patches: Mapping[str, str] | None = None,
    created_by: int | None = None,
    min_examples: int = CRITERIA_MIN_EXAMPLES,
) -> dict[str, Any]:
    """从已接受样例（及可选人工补丁）生成下一版草稿，不自动发布。"""
    published = load_published_route_bank() or load_route_question_bank()
    draft = json.loads(json.dumps(published, ensure_ascii=False))
    accepted = list_accepted_examples()
    _apply_accepted_examples(draft, accepted, min_examples=min_examples)
    if criteria_patches:
        _apply_criteria_patches(draft, criteria_patches)
    with get_conn() as conn:
        ensure_route_bank_schema(conn)
        if not table_columns(conn, "route_question_bank"):
            raise RuntimeError("route_question_bank table unavailable")
        rows = conn.execute(
            "SELECT version, status FROM route_question_bank"
        ).fetchall()
        drafts = [row for row in rows if str(row["status"]) == "draft"]
        if drafts:
            version = _highest_version(drafts)
        else:
            version = next_bank_version(_highest_version(rows) if rows else published["version"])
        draft["id"] = BANK_ID
        draft["version"] = version
        draft["status"] = "draft"
        validated = validate_route_question_bank(draft)
        payload = json.dumps(validated, ensure_ascii=False)
        existing = conn.execute(
            "SELECT id FROM route_question_bank WHERE version = ? LIMIT 1",
            (version,),
        ).fetchone()
        if existing is None:
            conn.execute(
                "INSERT INTO route_question_bank "
                "(version, status, questions_json, source, created_by) "
                "VALUES (?, 'draft', ?, 'criteria_publish', ?)",
                (
                    version,
                    payload,
                    int(created_by) if created_by is not None else None,
                ),
            )
        else:
            conn.execute(
                "UPDATE route_question_bank SET status = 'draft', "
                "questions_json = ?, source = 'criteria_publish', created_by = ? "
                "WHERE version = ?",
                (
                    payload,
                    int(created_by) if created_by is not None else None,
                    version,
                ),
            )
    loaded = get_route_bank(version)
    if loaded is None:
        raise RuntimeError("proposed route_question_bank missing after write")
    invalidate_route_bank_cache()
    return loaded


def publish_route_bank(version: str, *, created_by: int | None = None) -> dict[str, Any]:
    """人工确认发布。只发布已有草稿/历史行，在线决策随后加载该版本。"""
    text = str(version or "").strip()
    current = get_route_bank(text)
    if current is None:
        raise KeyError(text)
    bank = validate_route_question_bank(current["bank"])
    if str(bank.get("version") or "") != text:
        raise ValueError("bank.version must match the published version")
    bank["status"] = "published"
    payload = json.dumps(bank, ensure_ascii=False)
    with get_conn() as conn:
        conn.execute(
            "UPDATE route_question_bank SET status = 'published', "
            "questions_json = ?, created_by = COALESCE(?, created_by) "
            "WHERE version = ?",
            (
                payload,
                int(created_by) if created_by is not None else None,
                text,
            ),
        )
    loaded = get_route_bank(text)
    if loaded is None:
        raise RuntimeError("published route_question_bank missing after write")
    invalidate_route_bank_cache()
    return loaded


def save_route_bank(
    version: str,
    bank: Mapping[str, Any],
    *,
    created_by: int | None = None,
) -> dict[str, Any]:
    """就地编辑草稿或已发布题库 JSON。改 published 会立刻影响在线加载。"""
    text = str(version or "").strip()
    current = get_route_bank(text)
    if current is None:
        raise KeyError(text)
    payload_bank = dict(bank)
    payload_bank["id"] = BANK_ID
    payload_bank["version"] = text
    payload_bank["status"] = current["status"]
    validated = validate_route_question_bank(payload_bank)
    payload = json.dumps(validated, ensure_ascii=False)
    with get_conn() as conn:
        conn.execute(
            "UPDATE route_question_bank SET questions_json = ?, "
            "created_by = COALESCE(?, created_by) WHERE version = ?",
            (
                payload,
                int(created_by) if created_by is not None else None,
                text,
            ),
        )
    invalidate_route_bank_cache()
    loaded = get_route_bank(text)
    if loaded is None:
        raise RuntimeError("saved route_question_bank missing after write")
    return loaded


def _apply_accepted_examples(
    bank: dict[str, Any],
    examples: list[Mapping[str, Any]],
    *,
    min_examples: int,
) -> None:
    grouped: dict[str, list[str]] = {opt: [] for opt in ROUTE_OPTIONS}
    for item in examples:
        route = str(item.get("gold_route") or "")
        text = str(item.get("text") or "").strip()
        if route not in grouped or not text:
            continue
        if text not in grouped[route]:
            grouped[route].append(text)
    route_q = _question(bank, "route")
    if route_q is None:
        return
    options = route_q.get("options") or []
    for opt in options:
        if not isinstance(opt, dict):
            continue
        route = str(opt.get("id") or "")
        samples = grouped.get(route) or []
        if len(samples) < min_examples:
            continue
        existing = [str(item) for item in (opt.get("examples") or []) if item]
        for sample in samples:
            if sample not in existing:
                existing.append(sample)
        opt["examples"] = existing
        preview = "；".join(samples[:3])
        note = f" 已确认样例：{preview}。"
        criteria = str(opt.get("criteria") or "").rstrip()
        if note.strip() not in criteria:
            opt["criteria"] = criteria + note


def _apply_criteria_patches(bank: dict[str, Any], patches: Mapping[str, str]) -> None:
    route_q = _question(bank, "route")
    if route_q is None:
        return
    options = route_q.get("options") or []
    for opt in options:
        if not isinstance(opt, dict):
            continue
        extra = str(patches.get(str(opt.get("id") or "")) or "").strip()
        if not extra:
            continue
        criteria = str(opt.get("criteria") or "").rstrip()
        if extra not in criteria:
            opt["criteria"] = f"{criteria} {extra}".strip()


def _question(bank: Mapping[str, Any], question_id: str) -> dict[str, Any] | None:
    for item in bank.get("questions") or []:
        if isinstance(item, dict) and item.get("id") == question_id:
            return item
    return None
