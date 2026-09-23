# -*- coding: utf-8 -*-
"""管理员用户列表、状态与点数管理 API。"""

from __future__ import annotations

import logging
import sqlite3
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StrictInt, field_validator

from .db import get_conn
from .points import (
    InsufficientPointBalanceError,
    adjust_points,
    get_point_summary,
)
from .templates import get_admin_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["admin-users"])


class AdminUserPatch(BaseModel):
    role: Optional[str] = Field(default=None)
    enabled: Optional[StrictInt] = None

    @field_validator("role")
    @classmethod
    def _role_allowed(cls, value: Optional[str]) -> Optional[str]:
        if value not in {"user", "admin"}:
            raise ValueError("role 仅支持 user 或 admin")
        return value

    @field_validator("enabled")
    @classmethod
    def _enabled_allowed(cls, value: Optional[int]) -> Optional[int]:
        if value not in (0, 1):
            raise ValueError("enabled 仅支持 0 或 1")
        return value


class PointsAdjustIn(BaseModel):
    delta: StrictInt
    note: Optional[str] = Field(default=None, max_length=500)


_USER_SEARCH_WHERE = (
    "(? = '' OR lower(username) LIKE ? OR lower(COALESCE(email, '')) LIKE ?)"
)


def _user_search_args(q: Optional[str]) -> tuple[str, str, str]:
    keyword = (q or "").strip().lower()
    like = f"%{keyword}%"
    return keyword, like, like


def _user_api(row: sqlite3.Row, conn: sqlite3.Connection) -> dict:
    points = get_point_summary(conn, int(row["id"]))
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "email": row["email"],
        "role": row["role"],
        "account_kind": row["account_kind"] or "local",
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        **points,
    }


@router.get("/users")
def list_admin_users(
    q: Optional[str] = Query(default=None, max_length=128),
    limit: int = Query(default=50, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    _admin: dict = Depends(get_admin_user),
):
    args = _user_search_args(q)
    with get_conn() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM user WHERE {_USER_SEARCH_WHERE}",
            args,
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT id, username, email, role, enabled, created_at, account_kind FROM user "
            f"WHERE {_USER_SEARCH_WHERE} "
            "ORDER BY id LIMIT ? OFFSET ?",
            (*args, int(limit), int(offset)),
        ).fetchall()
        return {"items": [_user_api(row, conn) for row in rows], "total": int(total)}


@router.get("/users/stats")
def admin_user_stats(_admin: dict = Depends(get_admin_user)):
    """用户大盘：单次聚合，避免 N+1。今日/近 7 日按 SQLite date('now')（UTC 日历日）。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT "
            "COUNT(*) AS total_users, "
            "COALESCE(SUM(CASE WHEN created_at >= date('now') THEN 1 ELSE 0 END), 0) "
            "AS today_new, "
            "COALESCE(SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END), 0) AS active_users, "
            "COALESCE(SUM(CASE WHEN enabled = 0 THEN 1 ELSE 0 END), 0) AS disabled_users, "
            "COALESCE(SUM(CASE WHEN role = 'admin' THEN 1 ELSE 0 END), 0) AS admin_count, "
            "COALESCE(SUM(CASE WHEN email IS NOT NULL AND email != '' THEN 1 ELSE 0 END), 0) "
            "AS with_email, "
            "COALESCE(SUM(CASE WHEN email IS NULL OR email = '' THEN 1 ELSE 0 END), 0) "
            "AS no_email, "
            "COALESCE(SUM(CASE WHEN created_at >= date('now', '-6 days') THEN 1 ELSE 0 END), 0) "
            "AS last_7d_new "
            "FROM user"
        ).fetchone()
    return {
        "total_users": int(row["total_users"]),
        "today_new": int(row["today_new"]),
        "active_users": int(row["active_users"]),
        "disabled_users": int(row["disabled_users"]),
        "admin_count": int(row["admin_count"]),
        "with_email": int(row["with_email"]),
        "no_email": int(row["no_email"]),
        "last_7d_new": int(row["last_7d_new"]),
    }


def _get_user(conn: sqlite3.Connection, user_id: int) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT id, username, email, role, enabled, created_at, account_kind "
        "FROM user WHERE id = ?",
        (int(user_id),),
    ).fetchone()


@router.patch("/users/{user_id}")
def patch_admin_user(
    user_id: int,
    body: AdminUserPatch,
    _admin: dict = Depends(get_admin_user),
):
    updates = body.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="没有可更新的字段")
    actor_id = int(_admin["id"])
    target_id = int(user_id)
    if target_id == actor_id:
        if updates.get("role") and updates["role"] != "admin":
            raise HTTPException(status_code=400, detail="不能降低自己的管理员角色")
        if updates.get("enabled") == 0:
            raise HTTPException(status_code=400, detail="不能禁用自己的账号")
    with get_conn() as conn:
        target = _get_user(conn, user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        if updates.get("role") == "user" and (target["role"] or "") == "admin":
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM user WHERE role = 'admin' AND enabled = 1"
            ).fetchone()
            if int(n["n"] or 0) <= 1:
                raise HTTPException(status_code=400, detail="至少保留一名启用中的管理员")
        assignments = []
        args = []
        for name, value in updates.items():
            assignments.append(f"{name} = ?")
            args.append(int(value) if name == "enabled" else value)
        args.append(int(user_id))
        conn.execute(f"UPDATE user SET {', '.join(assignments)} WHERE id = ?", args)
        logger.info(
            "admin_user_patch actor=%s target=%s fields=%s",
            actor_id,
            target_id,
            sorted(updates.keys()),
        )
        row = _get_user(conn, user_id)
        return _user_api(row, conn)


@router.post("/users/{user_id}/points")
def adjust_user_points(
    user_id: int,
    body: PointsAdjustIn,
    _admin: dict = Depends(get_admin_user),
):
    try:
        with get_conn() as conn:
            if _get_user(conn, user_id) is None:
                raise HTTPException(status_code=404, detail="用户不存在")
            balance = adjust_points(user_id, body.delta, body.note, conn=conn)
    except InsufficientPointBalanceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "balance": balance}
