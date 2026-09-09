"""条件选股 badcase 的结构化读写。"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from typing import Any

from core._timeutil import BJ_TZ
from core.db_connection import get_connection

logger = logging.getLogger("fin-data.screen-badcase")


def _dump_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _load_text(value: Any) -> Any:
    if value is None or isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="replace")
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return value


def _db_datetime(value: datetime | str) -> datetime | str:
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(BJ_TZ).replace(tzinfo=None)
    return value


def _row_to_item(row: Any) -> dict[str, Any]:
    item = {key: _jsonable(value) for key, value in dict(row).items()}
    item["reviewed"] = bool(item.get("reviewed"))
    item["parsed_contract"] = _load_text(item.get("parsed_contract"))
    item["upstream_response"] = _load_text(item.get("upstream_response"))
    return item


def insert_screen_badcase(
    *,
    user_id: int | None,
    surface: str,
    trace_id: str,
    raw_query: str,
    stage: str,
    fail_code: str,
    reason: str,
    parsed_contract: Any = None,
    upstream_response: Any = None,
    created_at: datetime | None = None,
) -> int | None:
    """写入一条 badcase；任何失败都只记录日志并返回 None。"""
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO `screen_badcase` "
            "(`created_at`, `user_id`, `surface`, `trace_id`, `raw_query`, "
            "`stage`, `fail_code`, `reason`, `parsed_contract`, `upstream_response`) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                _db_datetime(created_at)
                if created_at is not None
                else datetime.now(BJ_TZ).replace(tzinfo=None),
                user_id,
                surface,
                trace_id,
                raw_query,
                stage,
                fail_code,
                reason,
                _dump_text(parsed_contract),
                _dump_text(upstream_response),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001, S110 - preserve silent degradation
                pass
        logger.exception("insert screen_badcase failed; screening continues")
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001, S110 - preserve silent degradation
                pass


def list_screen_badcases(
    reviewed: bool | None = None,
    fail_code: str | None = None,
    from_dt: datetime | str | None = None,
    to_dt: datetime | str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """按复盘状态、失败码和创建时间分页查询。"""
    limit = min(500, max(1, int(limit)))
    offset = max(0, int(offset))
    where: list[str] = []
    params: list[Any] = []
    if reviewed is not None:
        where.append("`reviewed` = %s")
        params.append(int(reviewed))
    if fail_code:
        where.append("`fail_code` = %s")
        params.append(fail_code)
    if from_dt is not None:
        where.append("`created_at` >= %s")
        params.append(_db_datetime(from_dt))
    if to_dt is not None:
        where.append("`created_at` <= %s")
        params.append(_db_datetime(to_dt))
    clause = (" WHERE " + " AND ".join(where)) if where else ""

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT COUNT(*) AS total FROM `screen_badcase`{clause}",
            params,
        )
        total = int(cur.fetchone()["total"])
        cur.execute(
            "SELECT `id`, `created_at`, `user_id`, `surface`, `trace_id`, "
            "`raw_query`, `stage`, `fail_code`, `reason`, `parsed_contract`, "
            "`upstream_response`, `reviewed`, `review_note` "
            f"FROM `screen_badcase`{clause} "
            "ORDER BY `created_at` DESC, `id` DESC LIMIT %s OFFSET %s",
            [*params, limit, offset],
        )
        return {
            "items": [_row_to_item(row) for row in cur.fetchall()],
            "total": total,
        }
    finally:
        conn.close()


def mark_reviewed(id: int, note: str) -> bool:
    """把一条 badcase 标记为已复盘；不存在时返回 False。"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `screen_badcase` SET `reviewed` = 1, `review_note` = %s "
            "WHERE `id` = %s",
            (note, int(id)),
        )
        conn.commit()
        if int(cur.rowcount or 0) > 0:
            return True
        cur.execute("SELECT 1 FROM `screen_badcase` WHERE `id` = %s", (int(id),))
        return cur.fetchone() is not None
    finally:
        conn.close()


__all__ = ["insert_screen_badcase", "list_screen_badcases", "mark_reviewed"]
