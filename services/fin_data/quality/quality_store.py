#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ops.quality_checks / quality_results / quality_alerts 读写。"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from core.db_connection import get_connection

logger = logging.getLogger("fin-data.quality")

# status 列历史上是 VARCHAR(16)。skipped_no_channel 有 18 个字符，
# 能加宽时存全名；加宽失败时退回 15 字符的 skip_no_channel，避免写失败后行仍停在 pending。
ALERT_STATUS_SKIPPED_NO_CHANNEL = "skipped_no_channel"
ALERT_STATUS_SKIPPED_NO_CHANNEL_NARROW = "skip_no_channel"
_alert_status_width: Optional[int] = None

BEIJING_TZ = timezone(timedelta(hours=8))

DEFAULT_CHECKS: list[dict[str, Any]] = [
    {
        "scope": "daily_kline",
        "name": "coverage",
        "check_type": "coverage",
        "rule": {"listed_status": "L", "exclude_index": True, "window_days": 10},
        "threshold": "95",
        "schedule": "0 22 * * *",
    },
    {
        "scope": "daily_kline",
        "name": "freshness",
        "check_type": "freshness",
        "rule": {"markets": ["SH", "SZ", "BJ"]},
        "threshold": "3",
        "schedule": "0 22 * * *",
    },
    {
        "scope": "daily_kline",
        "name": "completeness",
        "check_type": "completeness",
        "rule": {"fields": ["close", "vol"], "lookback_days": 5},
        "threshold": "5",
        "schedule": "0 22 * * *",
    },
    {
        "scope": "daily_kline",
        "name": "consistency",
        "check_type": "consistency",
        "rule": {},
        "threshold": "0",
        "schedule": "0 22 * * *",
    },
    {
        "scope": "ops.jobs",
        "name": "interruption",
        "check_type": "interruption",
        "rule": {"heartbeat_minutes": 30},
        "threshold": "30",
        "schedule": "0 22 * * *",
    },
    {
        "scope": "daily_basic",
        "name": "column_completeness",
        "check_type": "daily_basic_columns",
        "rule": {
            "hard_fields": ["close", "turnover_rate_f", "source"],
            "warn_fields": ["ps_ttm"],
            "hard_threshold": 0.99,
            "warn_threshold": 0.99,
            "ps_ttm_policy": "warn_only",
        },
        "threshold": "0.99",
        "schedule": "0 22 * * *",
    },
    {
        "scope": "a_share_triad",
        "name": "mirror_only",
        "check_type": "a_share_mirror_only",
        "rule": {
            "full_day_min": 5000,
            "datasets": ["kline", "basic", "adj"],
        },
        "threshold": "0",
        "schedule": "0 22 * * *",
    },
]


def _now() -> datetime:
    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def _dumps(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, str):
        return val
    return json.dumps(val, ensure_ascii=False, default=str)


def _loads(val: Any) -> Any:
    if val is None or val == "":
        return None
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, (bytes, bytearray)):
        val = val.decode("utf-8")
    try:
        return json.loads(val)
    except (TypeError, ValueError):
        return val


def _jsonable(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", errors="replace")
    return val


def _row_check(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["rule"] = _loads(d.get("rule"))
    d["enabled"] = int(d.get("enabled") or 0)
    return d


def _row_result(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["details"] = _loads(d.get("details"))
    d["run_at"] = _jsonable(d.get("run_at"))
    return d


def _row_alert(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["sent_at"] = _jsonable(d.get("sent_at"))
    return d


def seed_default_checks() -> int:
    """INSERT IGNORE / INSERT OR IGNORE 默认五维规则。返回新插入行数（约数）。"""
    from core.db_config import is_mysql
    from jobs.sync_definitions import ensure_sqlite_ops_schema

    ensure_sqlite_ops_schema()
    conn = get_connection()
    inserted = 0
    verb = "INSERT IGNORE INTO" if is_mysql() else "INSERT OR IGNORE INTO"
    try:
        cur = conn.cursor()
        for item in DEFAULT_CHECKS:
            cur.execute(
                f"{verb} `ops_quality_checks` "
                "(`scope`, `name`, `check_type`, `rule`, `threshold`, `schedule`, `enabled`) "
                "VALUES (%s, %s, %s, %s, %s, %s, 1)",
                (
                    item["scope"],
                    item["name"],
                    item["check_type"],
                    _dumps(item["rule"]),
                    str(item["threshold"]),
                    item["schedule"],
                ),
            )
            inserted += max(0, int(cur.rowcount or 0))
        conn.commit()
        return inserted
    finally:
        conn.close()


def list_checks(*, enabled_only: bool = False) -> list[dict[str, Any]]:
    clause = " WHERE enabled = 1" if enabled_only else ""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, scope, name, check_type, rule, threshold, schedule, enabled "
            f"FROM `ops_quality_checks`{clause} ORDER BY id ASC"
        )
        return [_row_check(r) for r in cur.fetchall()]
    finally:
        conn.close()


def insert_result(
    check_id: int,
    scope: str,
    result: str,
    score: Optional[float],
    details: Any,
    *,
    run_at: Optional[datetime] = None,
) -> int:
    run_at = run_at or _now()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO `ops_quality_results` "
            "(`check_id`, `run_at`, `scope`, `result`, `score`, `details`) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (int(check_id), run_at, scope, result, score, _dumps(details)),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_results(
    *,
    scope: Optional[str] = None,
    date_str: Optional[str] = None,
    check_type: Optional[str] = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    limit = min(500, max(1, int(limit)))
    where: list[str] = []
    args: list[Any] = []
    if scope:
        where.append("r.scope = %s")
        args.append(scope)
    if date_str:
        where.append("DATE(r.run_at) = %s")
        args.append(date_str)
    if check_type:
        where.append("c.check_type = %s")
        args.append(check_type)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT r.id, r.check_id, r.run_at, r.scope, r.result, r.score, r.details, "
            "c.name, c.check_type, c.threshold "
            "FROM `ops_quality_results` r "
            "LEFT JOIN `ops_quality_checks` c ON c.id = r.check_id "
            f"{clause} ORDER BY r.id DESC LIMIT %s",
            args + [limit],
        )
        out = []
        for r in cur.fetchall():
            item = _row_result(r)
            item["name"] = r.get("name")
            item["check_type"] = r.get("check_type")
            item["threshold"] = r.get("threshold")
            out.append(item)
        return out
    finally:
        conn.close()


def latest_results_by_type() -> dict[str, dict[str, Any]]:
    """每个 check_type 取最新一条。"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT r.id, r.check_id, r.run_at, r.scope, r.result, r.score, r.details, "
            "c.name, c.check_type, c.threshold "
            "FROM `ops_quality_results` r "
            "JOIN `ops_quality_checks` c ON c.id = r.check_id "
            "JOIN ("
            "  SELECT c2.check_type, MAX(r2.id) AS max_id "
            "  FROM `ops_quality_results` r2 "
            "  JOIN `ops_quality_checks` c2 ON c2.id = r2.check_id "
            "  GROUP BY c2.check_type"
            ") t ON t.max_id = r.id "
            "ORDER BY c.check_type"
        )
        out: dict[str, dict[str, Any]] = {}
        for r in cur.fetchall():
            item = _row_result(r)
            item["name"] = r.get("name")
            item["check_type"] = r.get("check_type")
            item["threshold"] = r.get("threshold")
            key = item.get("check_type") or item.get("name") or str(item["id"])
            out[str(key)] = item
        return out
    finally:
        conn.close()


def has_alert_today(check_id: int, scope: str) -> bool:
    today = _now().strftime("%Y-%m-%d")
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT a.id FROM `ops_quality_alerts` a "
            "JOIN `ops_quality_results` r ON r.id = a.result_id "
            "WHERE r.check_id = %s AND r.scope = %s AND DATE(r.run_at) = %s "
            "LIMIT 1",
            (int(check_id), scope, today),
        )
        return cur.fetchone() is not None
    finally:
        conn.close()


def alert_status_width() -> int:
    """返回 status 列可用宽度。短于 32 时尝试 MODIFY 成 VARCHAR(32)。"""
    global _alert_status_width
    if _alert_status_width is not None:
        return _alert_status_width
    width = 16
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "SELECT CHARACTER_MAXIMUM_LENGTH AS n FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ops_quality_alerts' "
            "AND COLUMN_NAME = 'status'"
        )
        row = cur.fetchone() or {}
        raw = row.get("n") if isinstance(row, dict) else None
        if raw is not None:
            width = int(raw)
        if width < 32:
            cur.execute(
                "ALTER TABLE `ops_quality_alerts` "
                "MODIFY COLUMN `status` VARCHAR(32) DEFAULT NULL"
            )
            conn.commit()
            width = 32
        _alert_status_width = width
        return width
    except Exception as ex:  # noqa: BLE001 - 无 ALTER 权限时退回短状态
        logger.warning("ops_quality_alerts.status width stays %s: %s", width, ex)
        _alert_status_width = width
        return width
    finally:
        if conn is not None:
            conn.close()


def fit_alert_status(status: str) -> str:
    """把状态收成当前列能存下的值。"""
    text = (status or "pending").strip() or "pending"
    if len(text) <= 16:
        return text
    try:
        width = alert_status_width()
    except Exception as ex:  # noqa: BLE001
        logger.warning("quality alert status width unknown: %s", ex)
        width = 16
    if len(text) <= width:
        return text[:32]
    if text == ALERT_STATUS_SKIPPED_NO_CHANNEL:
        logger.warning(
            "ops_quality_alerts.status is VARCHAR(%s); storing %s as %s",
            width,
            ALERT_STATUS_SKIPPED_NO_CHANNEL,
            ALERT_STATUS_SKIPPED_NO_CHANNEL_NARROW,
        )
        return ALERT_STATUS_SKIPPED_NO_CHANNEL_NARROW
    return text[:width]


def insert_alert(
    result_id: int,
    level: str,
    message: str,
    *,
    channel: str = "email",
    status: str = "pending",
    sent_at: Optional[datetime] = None,
) -> int:
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO `ops_quality_alerts` "
            "(`result_id`, `level`, `message`, `channel`, `sent_at`, `status`) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (int(result_id), (level or "warn")[:8], (message or "")[:512],
             (channel or "email")[:32], sent_at, fit_alert_status(status or "pending")),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def mark_alert_sent(alert_id: int, status: str = "sent") -> None:
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `ops_quality_alerts` SET status = %s, sent_at = %s WHERE id = %s",
            (fit_alert_status(status), _now(), int(alert_id)),
        )
        conn.commit()
    finally:
        conn.close()


def mark_alert_failure(alert_id: int, error: str) -> None:
    """标记发送失败。sent_at 保持 NULL，错误追加进 message。"""
    err = (error or "email send failed").replace("\n", " ").strip()[:400]
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `ops_quality_alerts` SET status = %s, sent_at = NULL, "
            "message = LEFT(CONCAT(IFNULL(message, ''), ' | send_error: ', %s), 512) "
            "WHERE id = %s",
            ("failed", err or "email send failed", int(alert_id)),
        )
        conn.commit()
    finally:
        conn.close()


def relabel_pending_no_channel() -> int:
    """把仍为 pending 的行改成缺通道状态。不发送、不删除、不写 sent_at。"""
    status = fit_alert_status(ALERT_STATUS_SKIPPED_NO_CHANNEL)
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `ops_quality_alerts` SET status = %s WHERE status = 'pending'",
            (status,),
        )
        conn.commit()
        return max(0, int(cur.rowcount or 0))
    finally:
        conn.close()


def expire_stale_pending_alerts(
    *,
    max_age_hours: int = 24,
    now: Optional[datetime] = None,
) -> int:
    """把过期的 pending 质量告警标成 expired，不发送、不删除。

    ``ops_quality_alerts`` 没有创建时间，年龄取关联 ``ops_quality_results.run_at``
    （无关联结果的行也视为过期）。只改 ``status``，``sent_at`` 保持 NULL。
    ``max_age_hours <= 0`` 时不做任何更新。历史 pending 没有重放入口，
    这个更新是为了避免以后若有人按 pending 批量投递时把积压一次性打出。
    """
    hours = int(max_age_hours)
    if hours <= 0:
        return 0
    cutoff = (now or _now()) - timedelta(hours=hours)
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `ops_quality_alerts` a "
            "LEFT JOIN `ops_quality_results` r ON r.id = a.result_id "
            "SET a.status = 'expired' "
            "WHERE a.status = 'pending' "
            "AND (r.run_at IS NULL OR r.run_at < %s)",
            (cutoff,),
        )
        conn.commit()
        return max(0, int(cur.rowcount or 0))
    finally:
        conn.close()


def count_pending_alerts() -> int:
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS c FROM `ops_quality_alerts` WHERE status = 'pending'"
        )
        row = cur.fetchone()
        return int(row["c"]) if row else 0
    finally:
        conn.close()
