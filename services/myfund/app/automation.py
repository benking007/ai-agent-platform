# -*- coding: utf-8 -*-
"""自动化任务 CRUD（需 JWT）。

- GET    /api/automations            我的任务列表
- POST   /api/automations            创建任务
- PATCH  /api/automations/{id}       部分更新（仅本人）
- DELETE /api/automations/{id}       删除（仅本人）

校验：task_type / schedule_type 为枚举（非法值 422）；enabled 只接受 true/false
（StrictBool，字符串 "true"/数字 1 一律 422）；symbols 为 JSON 字符串数组。
"""
from __future__ import annotations

import json
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool

from .auth import get_current_user
from .db import get_conn

router = APIRouter(prefix="/api/automations", tags=["automations"])

TaskType = Literal[
    "W1_WATCH_TIME",
    "W2_WATCH_REASON",
    "W3_CONDITION",
    "W4_PORTFOLIO_REVIEW",
    "W5_INDUSTRY_CHAIN",
    "W6_SCHEDULED_REPORT",
]
ScheduleType = Literal["cron", "interval", "daily"]


class AutomationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    task_type: TaskType
    schedule_type: ScheduleType
    schedule_value: str = Field(min_length=1, max_length=256)
    symbols: List[str] = Field(default_factory=list, max_length=200)
    enabled: StrictBool = True


class AutomationPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    description: Optional[str] = Field(default=None, max_length=2000)
    task_type: Optional[TaskType] = None
    schedule_type: Optional[ScheduleType] = None
    schedule_value: Optional[str] = Field(default=None, min_length=1, max_length=256)
    symbols: Optional[List[str]] = Field(default=None, max_length=200)
    enabled: Optional[StrictBool] = None


def _row_to_dict(row) -> dict:
    """sqlite Row → API dict（symbols 反序列化、enabled 转 bool）。"""
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "task_type": row["task_type"],
        "schedule_type": row["schedule_type"],
        "schedule_value": row["schedule_value"],
        "symbols": json.loads(row["symbols"] or "[]"),
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
    }


def _get_task_or_404(conn, task_id: int, user_id: int):
    row = conn.execute(
        "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
        (task_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="自动化任务不存在")
    return row


@router.get("")
def list_automations(user: dict = Depends(get_current_user)):
    """我的自动化任务列表（新→旧）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM automation_task WHERE user_id = ? ORDER BY id DESC",
            (user["id"],),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


@router.post("", status_code=201)
def create_automation(body: AutomationCreate, user: dict = Depends(get_current_user)):
    """创建自动化任务。task_type/schedule_type 非法值由校验层返回 422。"""
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO automation_task "
            "(user_id, name, description, task_type, schedule_type, schedule_value, symbols, enabled) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user["id"],
                body.name.strip(),
                body.description.strip(),
                body.task_type,
                body.schedule_type,
                body.schedule_value.strip(),
                json.dumps(body.symbols, ensure_ascii=False),
                1 if body.enabled else 0,
            ),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return _row_to_dict(row)


@router.patch("/{task_id}")
def patch_automation(
    task_id: int, body: AutomationPatch, user: dict = Depends(get_current_user)
):
    """部分更新（仅本人）。只更新请求里显式给出的字段。"""
    updates = body.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="未提供任何更新字段")

    set_sql, values = [], []
    for key, val in updates.items():
        set_sql.append(f"{key} = ?")
        if key == "symbols":
            val = json.dumps(val, ensure_ascii=False)
        elif key == "enabled":
            val = 1 if val else 0
        elif isinstance(val, str):
            val = val.strip()
        values.append(val)

    with get_conn() as conn:
        _get_task_or_404(conn, task_id, user["id"])
        conn.execute(
            f"UPDATE automation_task SET {', '.join(set_sql)} WHERE id = ? AND user_id = ?",
            (*values, task_id, user["id"]),
        )
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
    return _row_to_dict(row)


@router.delete("/{task_id}", status_code=204)
def delete_automation(task_id: int, user: dict = Depends(get_current_user)):
    """删除（仅本人）。不存在/非本人返回 404。"""
    with get_conn() as conn:
        _get_task_or_404(conn, task_id, user["id"])
        conn.execute("DELETE FROM automation_task WHERE id = ?", (task_id,))
    return None
