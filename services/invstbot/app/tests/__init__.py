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


def patch_mybot_local_billing():
    """单测直调 ``execute_local_turn(..., run_id=…)`` 时跳过真实积分闸门。"""
    return patch.multiple(
        "app.mybot_billing",
        gate_local_turn=lambda *_args, **_kwargs: None,
        charge_local_turn=lambda *_args, **_kwargs: False,
    )


def set_points_balance(user_id: int, balance: int) -> None:
    """把测试账户账面余额设成绝对值，并清掉预留。

    #75 跑前预检读 ``user_point_account``（available = balance - reserved），
    不走 ``get_balance``。只 mock ``get_balance`` 挡不住 ``ensure_points_for_run``。
    """
    from app import points as points_mod

    user_id = int(user_id)
    balance = int(balance)
    with points_mod._RESERVATIONS_LOCK:
        stale = [
            ref
            for ref, item in points_mod._RESERVATIONS.items()
            if item[0] == user_id
        ]
        for ref in stale:
            points_mod._RESERVATIONS.pop(ref, None)
    with points_mod.get_conn() as conn:
        points_mod._ensure_account(conn, user_id)
        if points_mod._has_reserved_column(conn):
            conn.execute(
                "UPDATE user_point_account SET balance = ?, reserved = 0, "
                "updated_at = datetime('now') WHERE user_id = ?",
                (balance, user_id),
            )
        else:
            conn.execute(
                "UPDATE user_point_account SET balance = ?, "
                "updated_at = datetime('now') WHERE user_id = ?",
                (balance, user_id),
            )
