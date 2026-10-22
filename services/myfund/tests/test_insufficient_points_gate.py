# -*- coding: utf-8 -*-
"""定时任务积分闸门：余额不足拒绝；有渠道才通知，无渠道只在任务卡片标出。"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app import config
from app.automation import get_automation, list_automations
from app.automation_runner import (
    INSUFFICIENT_POINTS_NOTIFY_KIND,
    INSUFFICIENT_POINTS_STATUS,
    format_insufficient_points_notice,
    insufficient_points_idempotency_key,
    run_automation_task,
)
from app.db import get_conn, init_db
from app.notify import ADAPTER_REGISTRY, EmailAdapter, SendResult
from app.points import (
    ESTIMATE_SAFETY_DEFAULT,
    SURFACE_POINT_FLOOR,
    get_balance,
    get_reserved,
)
from app.tests import set_points_balance

EMAIL_CONFIG = {
    "smtpHost": "smtp.example.com",
    "smtpPort": 465,
    "useSSL": True,
    "fromAddr": "noreply@example.com",
    "authCode": "test-only",
    "recipients": ["customer@example.com"],
}


class _CaptureEmail:
    def __init__(self) -> None:
        self.messages: list = []

    def send(self, channel, binding, message):  # noqa: ANN001
        self.messages.append(message)
        return SendResult(ok=True, detail={"recipient": "customer@example.com"})


def _insert_user(name: str) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash, email) VALUES (?, ?, ?)",
            (name, "unused", f"{name}@example.test"),
        )
        return int(cur.lastrowid)


def _insert_task(
    user_id: int,
    name: str,
    *,
    task_type: str = "W3_CONDITION",
    notify_channel: str | None = "email",
    notify_enabled: bool = False,
) -> int:
    definition = {
        "schema_version": 1,
        "notify": {"enabled": notify_enabled},
        "plan_type": "repeat",
    }
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO automation_task "
            "(user_id, name, description, task_type, schedule_type, schedule_value, "
            "symbols, enabled, status, proposal, clarification, timezone, prompt, "
            "notify_channel, definition) "
            "VALUES (?, ?, ?, ?, 'daily', '17:30', '[]', 1, 'active', "
            "'{}', '[]', 'Asia/Shanghai', ?, ?, ?)",
            (
                user_id,
                name,
                "定时任务",
                task_type,
                "给出一份简短结论。",
                notify_channel,
                json.dumps(definition, ensure_ascii=False),
            ),
        )
        return int(cur.lastrowid)


def _insert_email_channel(user_id: int) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO notification_channel "
            "(user_id, platform, enabled, is_default, config) "
            "VALUES (?, 'email', 1, 1, ?)",
            (user_id, json.dumps(EMAIL_CONFIG)),
        )


def _runs(task_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, status, error, output_path FROM automation_run "
            "WHERE task_id = ? ORDER BY id",
            (task_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _outbox(user_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, kind, payload, status FROM notification_outbox "
            "WHERE user_id = ? ORDER BY id",
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _consume_count(user_id: int) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM user_point_transaction "
            "WHERE user_id = ? AND type = 'consume'",
            (user_id,),
        ).fetchone()
    return int(row["n"] or 0)


def _estimated_points(error: str) -> int:
    match = re.search(r"预估消耗 (\d+) 点", error or "")
    if match is None:
        raise AssertionError(f"运行记录没有预估点数: {error}")
    return int(match.group(1))


class PointsNoticeTests(unittest.TestCase):
    def test_estimate_formula_stays_p75_safety_and_floor(self):
        self.assertEqual(ESTIMATE_SAFETY_DEFAULT, 1.3)
        self.assertEqual(SURFACE_POINT_FLOOR["automation"], 400)
        self.assertEqual(SURFACE_POINT_FLOOR["workflow"], 400)

    def test_same_task_same_local_day_shares_one_key(self):
        task = {"id": 7, "timezone": "Asia/Shanghai"}
        same_morning = datetime(2026, 10, 21, 1, 0, tzinfo=timezone.utc)
        same_evening = datetime(2026, 10, 21, 15, 30, tzinfo=timezone.utc)
        next_day = datetime(2026, 10, 21, 16, 30, tzinfo=timezone.utc)
        other = {"id": 8, "timezone": "Asia/Shanghai"}
        self.assertEqual(
            insufficient_points_idempotency_key(task, same_morning),
            insufficient_points_idempotency_key(task, same_evening),
        )
        self.assertNotEqual(
            insufficient_points_idempotency_key(task, same_evening),
            insufficient_points_idempotency_key(task, next_day),
        )
        self.assertNotEqual(
            insufficient_points_idempotency_key(task, same_evening),
            insufficient_points_idempotency_key(other, same_evening),
        )
        title, body = format_insufficient_points_notice(
            "每日扫描", estimated=690, balance=731, available=731
        )
        self.assertIn("积分不足", title)
        self.assertIn("没有执行", body)
        self.assertIn("没有扣费", body)
        self.assertIn("当前余额 731 点", body)
        self.assertIn("本次所需预估 690 点", body)
        self.assertIn("充值", body)


class ScheduledGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="points-gate-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for name, value in (
            ("ARTIFACTS_ROOT", root / "artifacts"),
            ("OBSERVABILITY_DIR", root / "obs"),
        ):
            patcher = patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        tasks = root / "tasks"
        tasks.mkdir()
        previous = os.environ.get("MYFUND_TASKS_ROOT")
        os.environ["MYFUND_TASKS_ROOT"] = str(tasks)
        self.addCleanup(self._restore_env, "MYFUND_TASKS_ROOT", previous)
        self.email = _CaptureEmail()
        previous_adapter = ADAPTER_REGISTRY.get("email")
        ADAPTER_REGISTRY.set("email", self.email)
        self.addCleanup(ADAPTER_REGISTRY.set, "email", previous_adapter or EmailAdapter())
        self.blocked = patch(
            "app.automation_orchestrator.run_orchestrated_agent_phase",
            side_effect=AssertionError("余额不足时不应进入执行"),
        )
        self.blocked.start()
        self.addCleanup(self.blocked.stop)
        self.workflow_agent = patch(
            "app.workflow.harness.run_agent_sync",
            side_effect=AssertionError("余额不足时不应进入工作流"),
        )
        self.workflow_agent.start()
        self.addCleanup(self.workflow_agent.stop)

    @staticmethod
    def _restore_env(key: str, value: str | None) -> None:
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    def test_low_balance_refuses_without_charge_and_notifies(self):
        user_id = _insert_user("gate_low")
        set_points_balance(user_id, 100)
        task_id = _insert_task(user_id, "每日大资金扫描", notify_enabled=False)
        _insert_email_channel(user_id)

        result = run_automation_task(task_id, "schedule")

        self.assertFalse(result.get("skipped"), result)
        self.assertEqual(result["status"], INSUFFICIENT_POINTS_STATUS, result)
        self.assertIsNone(result.get("output_path"))
        runs = _runs(task_id)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["status"], INSUFFICIENT_POINTS_STATUS)
        self.assertNotEqual(runs[0]["status"], "failed")
        error = runs[0]["error"] or ""
        estimated = _estimated_points(error)
        self.assertGreaterEqual(estimated, SURFACE_POINT_FLOOR["automation"])
        self.assertIn("当前余额 100", error)
        self.assertGreater(estimated, 100)
        self.assertEqual(get_balance(user_id), 100)
        self.assertEqual(get_reserved(user_id), 0)
        self.assertEqual(_consume_count(user_id), 0)
        self.assertEqual(len(self.email.messages), 1)
        message = self.email.messages[0]
        self.assertIn("积分不足", message.title)
        self.assertIn("每日大资金扫描", message.body)
        self.assertIn("没有执行", message.body)
        self.assertIn("没有扣费", message.body)
        self.assertIn("当前余额 100 点", message.body)
        self.assertIn(f"本次所需预估 {estimated} 点", message.body)
        self.assertIn("充值", message.body)
        rows = _outbox(user_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], INSUFFICIENT_POINTS_NOTIFY_KIND)
        payload = json.loads(rows[0]["payload"])
        self.assertEqual(payload["balance"], 100)
        self.assertEqual(payload["estimated_points"], estimated)
        self.assertEqual(payload["status"], INSUFFICIENT_POINTS_STATUS)
        listed = {
            item["id"]: item for item in list_automations({"id": user_id})
        }
        self.assertEqual(
            listed[task_id]["latest_run_status"], INSUFFICIENT_POINTS_STATUS
        )
        self.assertIn("当前余额 100", listed[task_id]["latest_run_error"] or "")
        detail = get_automation(task_id, {"id": user_id})
        self.assertEqual(detail["latest_run_status"], INSUFFICIENT_POINTS_STATUS)
        self.assertEqual(detail["latest_run_id"], runs[0]["id"])

    def test_no_channel_skips_notify_and_surfaces_status_on_task_card(self):
        user_id = _insert_user("gate_no_channel")
        set_points_balance(user_id, 100)
        task_id = _insert_task(
            user_id, "无渠道定时", notify_channel="email", notify_enabled=False
        )

        with patch("app.notify.send_notification") as send:
            result = run_automation_task(task_id, "schedule")

        send.assert_not_called()
        self.assertFalse(result.get("skipped"), result)
        self.assertEqual(result["status"], INSUFFICIENT_POINTS_STATUS, result)
        runs = _runs(task_id)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["status"], INSUFFICIENT_POINTS_STATUS)
        self.assertNotEqual(runs[0]["status"], "failed")
        self.assertIn("当前余额 100", runs[0]["error"] or "")
        self.assertEqual(self.email.messages, [])
        self.assertEqual(_outbox(user_id), [])
        self.assertEqual(get_balance(user_id), 100)
        self.assertEqual(_consume_count(user_id), 0)
        listed = {
            item["id"]: item for item in list_automations({"id": user_id})
        }
        card = listed[task_id]
        self.assertEqual(card["latest_run_status"], INSUFFICIENT_POINTS_STATUS)
        self.assertEqual(card["latest_run_id"], runs[0]["id"])
        self.assertIn("当前余额 100", card["latest_run_error"] or "")
        self.assertIn("预估消耗", card["latest_run_error"] or "")
        detail = get_automation(task_id, {"id": user_id})
        self.assertEqual(detail["latest_run_status"], card["latest_run_status"])
        self.assertEqual(detail["latest_run_error"], card["latest_run_error"])

    def test_task_card_uses_latest_run_not_an_older_points_failure(self):
        user_id = _insert_user("gate_card_latest")
        blocked_id = _insert_task(user_id, "仍不足", notify_channel=None)
        recovered_id = _insert_task(user_id, "已恢复", notify_channel=None)
        points_error = "预估消耗 690 点，当前余额 100 点，请充值后再试"
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO automation_run (task_id, user_id, status, trigger) "
                "VALUES (?, ?, 'success', 'schedule')",
                (blocked_id, user_id),
            )
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, status, trigger, error) "
                "VALUES (?, ?, 'insufficient_points', 'schedule', ?)",
                (blocked_id, user_id, points_error),
            )
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, status, trigger, error) "
                "VALUES (?, ?, 'insufficient_points', 'schedule', ?)",
                (recovered_id, user_id, "更早的积分不足"),
            )
            conn.execute(
                "INSERT INTO automation_run (task_id, user_id, status, trigger) "
                "VALUES (?, ?, 'success', 'schedule')",
                (recovered_id, user_id),
            )

        listed = {item["id"]: item for item in list_automations({"id": user_id})}
        self.assertEqual(
            listed[blocked_id]["latest_run_status"], INSUFFICIENT_POINTS_STATUS
        )
        self.assertEqual(listed[blocked_id]["latest_run_error"], points_error)
        self.assertEqual(listed[recovered_id]["latest_run_status"], "success")
        self.assertIsNone(listed[recovered_id]["latest_run_error"])
        detail = get_automation(blocked_id, {"id": user_id})
        self.assertEqual(detail["latest_run_status"], INSUFFICIENT_POINTS_STATUS)
        self.assertEqual(detail["latest_run_error"], points_error)

    def test_same_task_same_day_notifies_once_other_task_still_notifies(self):
        user_id = _insert_user("gate_dedup")
        set_points_balance(user_id, 100)
        script_id = _insert_task(user_id, "脚本定时", notify_enabled=False)
        workflow_id = _insert_task(
            user_id,
            "工作流定时",
            task_type="workflow",
            notify_enabled=False,
        )
        _insert_email_channel(user_id)

        first = run_automation_task(script_id, "schedule")
        second = run_automation_task(script_id, "schedule")
        third = run_automation_task(workflow_id, "schedule")

        self.assertEqual(first["status"], INSUFFICIENT_POINTS_STATUS)
        self.assertEqual(second["status"], INSUFFICIENT_POINTS_STATUS)
        self.assertEqual(third["status"], INSUFFICIENT_POINTS_STATUS)
        self.assertEqual(len(_runs(script_id)), 2)
        self.assertEqual(len(_runs(workflow_id)), 1)
        self.assertTrue(all(row["status"] == INSUFFICIENT_POINTS_STATUS for row in _runs(script_id)))
        self.assertEqual(get_balance(user_id), 100)
        self.assertEqual(_consume_count(user_id), 0)
        self.assertEqual(len(self.email.messages), 2)
        bodies = [message.body for message in self.email.messages]
        self.assertEqual(sum("脚本定时" in body for body in bodies), 1)
        self.assertEqual(sum("工作流定时" in body for body in bodies), 1)
        self.assertEqual(len(_outbox(user_id)), 2)
        self.assertTrue(
            all(row["kind"] == INSUFFICIENT_POINTS_NOTIFY_KIND for row in _outbox(user_id))
        )

    def test_sufficient_balance_runs_and_does_not_send_points_notice(self):
        user_id = _insert_user("gate_ok")
        set_points_balance(user_id, 100_000)
        task_id = _insert_task(
            user_id, "余额充足任务", notify_channel=None, notify_enabled=False
        )
        answer = (
            "# 条件报告\n\n"
            "结论：余额充足，定时任务已正常执行。\n\n"
            "依据：账户可用点数高于本次预估，执行链路已进入成稿。\n"
        )

        def _phase(*_args, **_kwargs):
            return {
                "ok": True,
                "answer": answer,
                "error": "",
                "model": "flash",
                "usage": {"input_tokens": 10, "output_tokens": 20},
                "final_action": "accept",
                "orchestration": {"state": "test_double"},
            }

        with (
            patch(
                "app.automation_orchestrator.run_orchestrated_agent_phase",
                side_effect=_phase,
            ) as phase,
            patch(
                "app.automation_runner.charge_automation_run", return_value=100_000
            ) as charge,
        ):
            result = run_automation_task(task_id, "schedule")

        self.assertFalse(result.get("skipped"), result)
        self.assertIn(result["status"], {"success", "partial"}, result)
        self.assertNotEqual(result["status"], INSUFFICIENT_POINTS_STATUS)
        self.assertNotEqual(result["status"], "failed", result)
        phase.assert_called()
        charge.assert_called()
        self.assertEqual(self.email.messages, [])
        self.assertEqual(_outbox(user_id), [])
        self.assertEqual(_runs(task_id)[0]["status"], result["status"])
