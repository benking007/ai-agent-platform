# -*- coding: utf-8 -*-
"""GET /api/automations 的 executing 状态来自用户自己的 running runs。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from app.automation import insert_automation, list_automations  # noqa: E402
from app.automation_runner import _now_text  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402


class AutomationListExecutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("automation_list_executing_owner", "unused"),
            )
            cls.user_id = cur.lastrowid

    def test_running_run_marks_only_matching_task_executing(self):
        running_task = insert_automation(
            self.user_id,
            name="运行中任务",
            description="",
            task_type="W6_SCHEDULED_REPORT",
            schedule_type="daily",
            schedule_value="08:30",
        )
        finished_task = insert_automation(
            self.user_id,
            name="已完成任务",
            description="",
            task_type="W6_SCHEDULED_REPORT",
            schedule_type="daily",
            schedule_value="09:00",
        )
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, status, trigger, started_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    running_task["id"],
                    self.user_id,
                    "running",
                    "schedule",
                    _now_text(),
                ),
            )
            conn.execute(
                "INSERT INTO automation_run (task_id, user_id, status, trigger) "
                "VALUES (?, ?, ?, ?)",
                (finished_task["id"], self.user_id, "success", "schedule"),
            )

        listed = list_automations({"id": self.user_id})
        executing = {item["id"]: item["executing"] for item in listed}
        self.assertTrue(executing[running_task["id"]])
        self.assertFalse(executing[finished_task["id"]])


if __name__ == "__main__":
    unittest.main()
