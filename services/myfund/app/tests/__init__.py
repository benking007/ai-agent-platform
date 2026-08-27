# -*- coding: utf-8 -*-
"""测试辅助：异步创建落地后把任务标为 active，避免既有用例撞 409。"""
from unittest.mock import patch


def activate_created(data: dict) -> dict:
    from app.db import get_conn

    with get_conn() as conn:
        conn.execute(
            "UPDATE automation_task SET status = 'active' WHERE id = ?",
            (data["id"],),
        )
    data["status"] = "active"
    return data


def post_automation_ready(client, headers, payload):
    with patch("app.build_service.submit_build"):
        return client.post("/api/automations", headers=headers, json=payload)
