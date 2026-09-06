"""用户时区：注册、偏好、积分日期边界、自动化默认值与调度回归。"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
_MEMORY_URI = "file:myfund_tz_user?mode=memory&cache=shared"

_previous = {
    key: os.environ.get(key)
    for key in (
        "DB_ENGINE",
        "DB_PATH",
        "MYFUND_ALLOW_LEGACY_REGISTER",
        "MYFUND_SCHEDULER_ENABLED",
    )
}
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _MEMORY_URI
os.environ["MYFUND_ALLOW_LEGACY_REGISTER"] = "1"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from fastapi.testclient import TestClient

from app import config

_original_sqlite_connect = sqlite3.connect
_memory_anchor = _original_sqlite_connect(_MEMORY_URI, uri=True)


def _connect_shared_memory(database, *args, **kwargs):
    if database == _MEMORY_URI:
        kwargs["uri"] = True
    return _original_sqlite_connect(database, *args, **kwargs)


sqlite3.connect = _connect_shared_memory
config.DB_PATH = _MEMORY_URI

from app.db import get_conn, init_db
from app.main import app
from app.scheduler import next_run_for

_SERVER_TIMEZONE = ZoneInfo("Asia/Shanghai")


def _server_time(year, month, day, hour, minute):
    return datetime(year, month, day, hour, minute, tzinfo=_SERVER_TIMEZONE).replace(
        tzinfo=None
    )


def tearDownModule():
    sqlite3.connect = _original_sqlite_connect
    _memory_anchor.close()
    for key, value in _previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class UserTimezoneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)

    def setUp(self):
        username = f"tz_{self._testMethodName}"[:60]
        response = self.client.post(
            "/api/auth/register",
            json={"username": username, "password": "pass1234"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.user_id = response.json()["id"]
        self.headers = {"Authorization": f"Bearer {response.json()['token']}"}

    def _patch_timezone(self, value):
        response = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={"preferences": {"timezone": value}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _insert_transaction(self, ref_id, created_at):
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user_point_transaction "
                "(user_id, delta, type, points, ref_id, note, created_at) "
                "VALUES (?, ?, 'grant', ?, ?, ?, ?)",
                (self.user_id, 1, 1, ref_id, ref_id, created_at),
            )

    def test_preferences_timezone_accepts_valid_rejects_invalid_and_clears(self):
        updated = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={"preferences": {"theme": "dark", "timezone": "America/New_York"}},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        updated = updated.json()
        self.assertEqual(updated["preferences"]["timezone"], "America/New_York")
        self.assertEqual(updated["preferences"]["theme"], "dark")

        invalid = self.client.patch(
            "/api/user/profile",
            headers=self.headers,
            json={"preferences": {"timezone": "Bad/Zone"}},
        )
        self.assertEqual(invalid.status_code, 422, invalid.text)

        cleared = self._patch_timezone("")
        self.assertEqual(cleared["preferences"]["timezone"], "")

    def test_legacy_registration_timezone_round_trips(self):
        response = self.client.post(
            "/api/auth/register",
            json={
                "username": "tz_registration_roundtrip",
                "password": "pass1234",
                "timezone": "Asia/Tokyo",
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        headers = {"Authorization": f"Bearer {response.json()['token']}"}

        me = self.client.get("/api/user/me", headers=headers)
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()["preferences"]["timezone"], "Asia/Tokyo")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT preferences FROM user WHERE id = ?", (response.json()["id"],)
            ).fetchone()
        self.assertEqual(json.loads(row["preferences"])["timezone"], "Asia/Tokyo")

    def test_point_transaction_date_boundaries_follow_user_timezone(self):
        cases = (
            ("Asia/Shanghai", "2026-08-31 16:00:00"),
            # ZoneInfo observes US daylight saving time: 2026-09-01 is UTC-4.
            ("America/New_York", "2026-09-01 04:00:00"),
            ("Asia/Tokyo", "2026-08-31 15:00:00"),
        )
        for timezone_name, boundary in cases:
            with self.subTest(timezone=timezone_name):
                self._patch_timezone(timezone_name)
                before = datetime.strptime(boundary, "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
                before -= timedelta(seconds=1)
                before_text = before.strftime("%Y-%m-%d %H:%M:%S")
                after = before + timedelta(days=1, seconds=1)
                after_text = after.strftime("%Y-%m-%d %H:%M:%S")
                self._insert_transaction(f"before-{timezone_name}", before_text)
                self._insert_transaction(f"at-{timezone_name}", boundary)
                self._insert_transaction(f"after-{timezone_name}", after_text)

                response = self.client.get(
                    "/api/user/points/transactions",
                    headers=self.headers,
                    params={"date_from": "2026-09-01", "date_to": "2026-09-01"},
                )
                self.assertEqual(response.status_code, 200, response.text)
                refs = {item["ref_id"] for item in response.json()["items"]}
                self.assertIn(f"at-{timezone_name}", refs)
                self.assertNotIn(f"before-{timezone_name}", refs)
                self.assertNotIn(f"after-{timezone_name}", refs)

    def test_automation_uses_user_timezone_when_timezone_is_omitted(self):
        self._patch_timezone("America/New_York")
        payload = {
            "name": "默认用户时区任务",
            "description": "timezone default",
            "task_type": "W6_SCHEDULED_REPORT",
            "schedule_type": "daily",
            "schedule_value": "09:00",
        }
        with patch("app.build_service.submit_build"):
            response = self.client.post(
                "/api/automations", headers=self.headers, json=payload
            )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["timezone"], "America/New_York")

        payload["name"] = "显式用户时区任务"
        payload["timezone"] = "Asia/Tokyo"
        with patch("app.build_service.submit_build"):
            explicit = self.client.post(
                "/api/automations", headers=self.headers, json=payload
            )
        self.assertEqual(explicit.status_code, 201, explicit.text)
        self.assertEqual(explicit.json()["timezone"], "Asia/Tokyo")

    def test_next_run_for_uses_daily_task_timezone_and_preserves_default(self):
        task = {
            "schedule_type": "daily",
            "schedule_value": "09:00",
            "timezone": "America/New_York",
        }
        due_now = _server_time(2026, 9, 1, 22, 30)
        due = next_run_for(task, None, now=due_now)
        self.assertLessEqual(due, due_now)

        before_now = _server_time(2026, 9, 1, 20, 30)
        before = next_run_for(task, None, now=before_now)
        self.assertGreater(before, before_now)

        legacy = {"schedule_type": "daily", "schedule_value": "09:00"}
        self.assertEqual(
            next_run_for(legacy, None, now=_server_time(2026, 9, 1, 10, 30)),
            _server_time(2026, 9, 1, 9, 0),
        )


if __name__ == "__main__":
    unittest.main()
