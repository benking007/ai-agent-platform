# -*- coding: utf-8 -*-
"""系统维护模式：app_settings 开关 + 30s 进程内缓存。"""
from __future__ import annotations

import threading
import time
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StrictBool

from .db import _is_mysql_conn, get_conn, table_columns
from .templates import get_admin_user

MAINTENANCE_KEY = "maintenance_mode"
CACHE_TTL_SECONDS = 30.0
TRUE_VALUES = frozenset({"1", "true"})

_APP_SETTINGS_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS app_settings (
    id INTEGER,
    k VARCHAR(64) NOT NULL,
    v TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (k)
);
"""

_APP_SETTINGS_MYSQL_DDL = (
    "CREATE TABLE IF NOT EXISTS app_settings ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "k VARCHAR(64) NOT NULL, "
    "v TEXT, "
    "updated_at VARCHAR(32) NOT NULL "
    "DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s')), "
    "PRIMARY KEY (k), "
    "UNIQUE KEY uq_app_settings_id (id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_UPSERT_SQL = (
    "INSERT INTO app_settings (k, v, updated_at) VALUES (?, ?, datetime('now')) "
    "ON CONFLICT(k) DO UPDATE SET v = excluded.v, updated_at = datetime('now')"
)

router = APIRouter(prefix="/api/admin", tags=["admin-maintenance"])

_cache_lock = threading.Lock()
_CACHE: dict[str, object] = {"value": None, "at": 0.0}


class MaintenanceIn(BaseModel):
    """维护开关请求体。"""

    enabled: StrictBool


def _monotonic() -> float:
    """可被测试 monkeypatch 的时钟。"""
    return time.monotonic()


def _invalidate_cache() -> None:
    """清空进程内缓存（写路径刷新 / 测试夹具）。"""
    with _cache_lock:
        _CACHE["value"] = None
        _CACHE["at"] = 0.0


def _write_cache(enabled: bool) -> None:
    with _cache_lock:
        _CACHE["value"] = bool(enabled)
        _CACHE["at"] = _monotonic()


def _read_cache() -> Optional[bool]:
    with _cache_lock:
        cached = _CACHE["value"]
        stamped = _CACHE["at"]
        if cached is None:
            return None
        if (_monotonic() - float(stamped)) >= CACHE_TTL_SECONDS:
            return None
        return bool(cached)


def _parse_flag(raw) -> bool:
    if raw is None:
        return False
    return str(raw).strip().lower() in TRUE_VALUES


def _row_value(row) -> object:
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get("v")
    return row[0]


def ensure_app_settings_table(conn) -> None:
    """幂等创建 app_settings(id, k PK, v, updated_at)。已存在则跳过。"""
    cols = table_columns(conn, "app_settings")
    if cols:
        return
    if _is_mysql_conn(conn):
        conn.execute(_APP_SETTINGS_MYSQL_DDL)
        return
    conn.executescript(_APP_SETTINGS_SQLITE_DDL)


def get_maintenance_mode() -> bool:
    """读取维护开关。缺行 / 非 1|true 视为关；命中 30s 缓存则不查库。"""
    cached = _read_cache()
    if cached is not None:
        return cached
    enabled = False
    try:
        with get_conn() as conn:
            ensure_app_settings_table(conn)
            row = conn.execute(
                "SELECT v FROM app_settings WHERE k = ?",
                (MAINTENANCE_KEY,),
            ).fetchone()
        enabled = _parse_flag(_row_value(row))
    except Exception:  # pylint: disable=broad-exception-caught
        enabled = False
    _write_cache(enabled)
    return enabled


def set_maintenance_mode(enabled: bool) -> bool:
    """UPSERT maintenance_mode 并立刻刷新缓存。"""
    flag = bool(enabled)
    value = "1" if flag else "0"
    with get_conn() as conn:
        ensure_app_settings_table(conn)
        conn.execute(_UPSERT_SQL, (MAINTENANCE_KEY, value))
    _write_cache(flag)
    return flag


def is_maintenance_mode() -> bool:
    """中间件用便捷别名。"""
    return get_maintenance_mode()


@router.get("/maintenance")
def admin_get_maintenance(_user: dict = Depends(get_admin_user)) -> dict[str, bool]:
    """查询维护开关。"""
    return {"enabled": get_maintenance_mode()}


@router.post("/maintenance")
def admin_set_maintenance(
    body: MaintenanceIn,
    _user: dict = Depends(get_admin_user),
) -> dict[str, bool]:
    """设置维护开关并返回新状态。"""
    return {"enabled": set_maintenance_mode(body.enabled)}
