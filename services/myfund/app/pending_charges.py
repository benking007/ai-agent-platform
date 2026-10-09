"""Failed consume 的待补扣：同一 ref_id 在充值后可重放。"""

from __future__ import annotations

import json
import logging
from typing import Any

from .db import _is_mysql_conn, get_conn, table_columns

logger = logging.getLogger(__name__)

KIND_AUTOMATION_RUN = "automation_run"
KIND_AUX = "aux"
KIND_REMAINDER = "remainder"

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS pending_point_charge (
    ref_id     TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    run_id     INTEGER,
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_pending_point_charge_user
    ON pending_point_charge(user_id);
"""

_MYSQL_DDL = (
    "CREATE TABLE IF NOT EXISTS pending_point_charge ("
    "ref_id VARCHAR(191) NOT NULL, "
    "user_id BIGINT NOT NULL, "
    "kind VARCHAR(32) NOT NULL, "
    "run_id BIGINT NULL, "
    "payload LONGTEXT NOT NULL, "
    "created_at VARCHAR(32) NOT NULL "
    "DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s')), "
    "PRIMARY KEY (ref_id), "
    "KEY idx_pending_point_charge_user (user_id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)


def automation_run_pending_ref(run_id: int) -> str:
    return f"run:{int(run_id)}"


def ensure_pending_point_charge_table(conn=None) -> None:
    """幂等建表；服务账号无 CREATE 时只记日志。"""

    def apply(owned) -> None:
        if table_columns(owned, "pending_point_charge"):
            return
        try:
            if _is_mysql_conn(owned):
                owned.execute(_MYSQL_DDL)
            else:
                owned.executescript(_SQLITE_DDL)
        except Exception as exc:
            logger.warning("pending_point_charge table unavailable: %s", exc)

    if conn is not None:
        apply(conn)
        return
    try:
        with get_conn() as owned:
            apply(owned)
    except Exception as exc:
        logger.warning("pending_point_charge ensure skipped: %s", exc)


def record_pending_charge(
    *,
    ref_id: str,
    user_id: int,
    kind: str,
    payload: dict[str, Any],
    run_id: int | None = None,
) -> None:
    ref = str(ref_id or "").strip()
    if not ref:
        return
    body = json.dumps(payload, ensure_ascii=False, default=str)
    try:
        with get_conn() as conn:
            ensure_pending_point_charge_table(conn)
            if not table_columns(conn, "pending_point_charge"):
                return
            conn.execute(
                "INSERT INTO pending_point_charge "
                "(ref_id, user_id, kind, run_id, payload) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(ref_id) DO UPDATE SET "
                "user_id = excluded.user_id, kind = excluded.kind, "
                "run_id = excluded.run_id, payload = excluded.payload",
                (ref, int(user_id), str(kind), run_id, body),
            )
    except Exception as exc:
        logger.warning(
            "record pending charge failed ref_id=%s: %s", ref, type(exc).__name__
        )


def clear_pending_charge(ref_id: str) -> None:
    ref = str(ref_id or "").strip()
    if not ref:
        return
    try:
        with get_conn() as conn:
            if not table_columns(conn, "pending_point_charge"):
                return
            conn.execute("DELETE FROM pending_point_charge WHERE ref_id = ?", (ref,))
    except Exception as exc:
        logger.warning(
            "clear pending charge failed ref_id=%s: %s", ref, type(exc).__name__
        )


def replay_pending_charges(user_id: int) -> int:
    """充值后按同一 ref_id 重放待补扣；余额仍不足则停止。"""
    from .automation_runner import charge_automation_run, charge_llm_result
    from .points import InsufficientPointsError

    try:
        with get_conn() as conn:
            ensure_pending_point_charge_table(conn)
            if not table_columns(conn, "pending_point_charge"):
                return 0
            rows = conn.execute(
                "SELECT ref_id, kind, run_id, payload FROM pending_point_charge "
                "WHERE user_id = ? ORDER BY created_at, ref_id",
                (int(user_id),),
            ).fetchall()
    except Exception as exc:
        logger.warning("list pending charges failed user_id=%s: %s", user_id, exc)
        return 0

    replayed = 0
    for row in rows:
        ref = str(row["ref_id"])
        try:
            payload = json.loads(row["payload"] or "{}")
        except (TypeError, ValueError):
            logger.warning("pending charge payload invalid ref_id=%s", ref)
            continue
        if not isinstance(payload, dict):
            continue
        try:
            if row["kind"] == KIND_REMAINDER:
                from .points import consume_fixed_points

                consume_fixed_points(
                    int(payload.get("user_id") or user_id),
                    int(payload.get("remaining_points") or 0),
                    str(payload.get("ref_id") or ref),
                    note="overdraft-remainder",
                )
            elif row["kind"] == KIND_AUTOMATION_RUN:
                charge_automation_run(
                    user_id=int(payload["user_id"]),
                    run_id=int(payload["run_id"]),
                    model_key=str(payload.get("model_key") or "flash"),
                    usage=payload.get("usage"),
                    prompt=str(payload.get("prompt") or ""),
                    answer=str(payload.get("answer") or ""),
                    usage_by_model=payload.get("usage_by_model"),
                )
            else:
                charge_llm_result(
                    int(payload["user_id"]),
                    payload.get("result"),
                    str(payload.get("prompt") or ""),
                    str(payload.get("ref_id") or ref),
                )
        except InsufficientPointsError:
            break
        except Exception:
            logger.exception("replay pending charge failed ref_id=%s", ref)
            continue
        clear_pending_charge(ref)
        replayed += 1
    return replayed
