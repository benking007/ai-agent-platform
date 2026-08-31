# -*- coding: utf-8 -*-
"""管理员用户列表分页 total 与用户大盘统计 API。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev = {
    key: os.environ.get(key)
    for key in (
        "DB_PATH",
        "MYFUND_AGIM_ENABLED",
        "MYFUND_SCHEDULER_ENABLED",
        "MYFUND_SIGNUP_BONUS_POINTS",
    )
}
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_SIGNUP_BONUS_POINTS"] = "10000"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402


def tearDownModule():
    for key, value in _prev.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class AdminUsersListAndStatsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "stats_admin", "password": "pass1234"},
        )
        cls.assert_status(admin, 201)
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        cls.admin_id = admin.json()["id"]
        regular = cls.client.post(
            "/api/auth/register",
            json={"username": "stats_regular", "password": "pass1234"},
        )
        cls.assert_status(regular, 201)
        cls.user_headers = {"Authorization": f"Bearer {regular.json()['token']}"}
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE id = ?",
                (cls.admin_id,),
            )
        cls._seed_dashboard_users()

    @staticmethod
    def assert_status(response, expected):
        if response.status_code != expected:
            raise AssertionError(
                f"expected {expected}, got {response.status_code}: {response.text}"
            )

    @classmethod
    def _register(cls, username: str) -> int:
        response = cls.client.post(
            "/api/auth/register",
            json={"username": username, "password": "pass1234"},
        )
        cls.assert_status(response, 201)
        return int(response.json()["id"])

    @classmethod
    def _seed_dashboard_users(cls):
        """构造可断言的大盘样本：邮箱/启用/角色/创建时间交叉覆盖。"""
        with get_conn() as conn:
            today = conn.execute("SELECT date('now')").fetchone()[0]
            eight_days = conn.execute("SELECT date('now', '-8 days')").fetchone()[0]
            three_days = conn.execute("SELECT date('now', '-3 days')").fetchone()[0]
            conn.execute(
                "UPDATE user SET email = ?, enabled = 1, created_at = ? WHERE id = ?",
                ("stats_admin@example.com", f"{today} 01:00:00", cls.admin_id),
            )

        alpha = cls._register("alice_stats")
        bravo = cls._register("bob_stats")
        charlie = cls._register("carol_disabled")
        delta = cls._register("dave_old")
        echo = cls._register("erin_mid")
        with get_conn() as conn:
            today = conn.execute("SELECT date('now')").fetchone()[0]
            eight_days = conn.execute("SELECT date('now', '-8 days')").fetchone()[0]
            three_days = conn.execute("SELECT date('now', '-3 days')").fetchone()[0]
            conn.executemany(
                "UPDATE user SET email = ?, role = ?, enabled = ?, created_at = ? WHERE id = ?",
                [
                    ("alice@example.com", "user", 1, f"{today} 08:00:00", alpha),
                    (None, "user", 1, f"{today} 09:00:00", bravo),
                    ("carol@example.com", "user", 0, f"{today} 10:00:00", charlie),
                    ("", "user", 1, f"{eight_days} 12:00:00", delta),
                    ("erin@example.com", "admin", 0, f"{three_days} 12:00:00", echo),
                ],
            )

    def test_list_requires_admin(self):
        denied = self.client.get("/api/admin/users", headers=self.user_headers)
        self.assert_status(denied, 403)

    def test_list_total_is_unpaged_count_and_items_shape_unchanged(self):
        listed = self.client.get(
            "/api/admin/users?limit=2&offset=0",
            headers=self.admin_headers,
        )
        self.assert_status(listed, 200)
        body = listed.json()
        self.assertIn("items", body)
        self.assertIn("total", body)
        self.assertEqual(len(body["items"]), 2)
        with get_conn() as conn:
            expected = conn.execute("SELECT COUNT(*) FROM user").fetchone()[0]
        self.assertEqual(body["total"], expected)
        self.assertGreater(expected, 2)
        item = body["items"][0]
        for key in (
            "id",
            "username",
            "email",
            "role",
            "enabled",
            "created_at",
            "balance",
        ):
            self.assertIn(key, item)

    def test_list_q_filter_total_matches_filtered_rows(self):
        listed = self.client.get(
            "/api/admin/users?q=alice_stats&limit=1&offset=0",
            headers=self.admin_headers,
        )
        self.assert_status(listed, 200)
        body = listed.json()
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(body["items"][0]["username"], "alice_stats")
        self.assertEqual(body["total"], 1)

        by_email = self.client.get(
            "/api/admin/users?q=carol@example.com&limit=10",
            headers=self.admin_headers,
        )
        self.assert_status(by_email, 200)
        self.assertEqual(by_email.json()["total"], 1)
        self.assertEqual(by_email.json()["items"][0]["username"], "carol_disabled")

        paged = self.client.get(
            "/api/admin/users?q=stats&limit=1&offset=0",
            headers=self.admin_headers,
        )
        self.assert_status(paged, 200)
        with get_conn() as conn:
            expected = conn.execute(
                "SELECT COUNT(*) FROM user "
                "WHERE lower(username) LIKE ? "
                "OR lower(COALESCE(email, '')) LIKE ?",
                ("%stats%", "%stats%"),
            ).fetchone()[0]
        self.assertEqual(paged.json()["total"], expected)
        self.assertEqual(len(paged.json()["items"]), 1)
        self.assertGreater(expected, 1)

    def test_stats_requires_admin(self):
        denied = self.client.get("/api/admin/users/stats", headers=self.user_headers)
        self.assert_status(denied, 403)
        anon = self.client.get("/api/admin/users/stats")
        self.assertEqual(anon.status_code, 401)

    def test_stats_dashboard_metrics(self):
        response = self.client.get("/api/admin/users/stats", headers=self.admin_headers)
        self.assert_status(response, 200)
        stats = response.json()
        required = {
            "total_users",
            "today_new",
            "active_users",
            "disabled_users",
            "admin_count",
            "with_email",
            "no_email",
            "last_7d_new",
        }
        self.assertTrue(required.issubset(stats.keys()), stats)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT "
                "COUNT(*) AS total_users, "
                "SUM(CASE WHEN created_at >= date('now') THEN 1 ELSE 0 END) AS today_new, "
                "SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS active_users, "
                "SUM(CASE WHEN enabled = 0 THEN 1 ELSE 0 END) AS disabled_users, "
                "SUM(CASE WHEN role = 'admin' THEN 1 ELSE 0 END) AS admin_count, "
                "SUM(CASE WHEN email IS NOT NULL AND TRIM(email) != '' THEN 1 ELSE 0 END) "
                "AS with_email, "
                "SUM(CASE WHEN email IS NULL OR TRIM(email) = '' THEN 1 ELSE 0 END) "
                "AS no_email, "
                "SUM(CASE WHEN created_at >= date('now', '-6 days') THEN 1 ELSE 0 END) "
                "AS last_7d_new "
                "FROM user"
            ).fetchone()
        self.assertEqual(stats["total_users"], int(row["total_users"]))
        self.assertEqual(stats["today_new"], int(row["today_new"]))
        self.assertEqual(stats["active_users"], int(row["active_users"]))
        self.assertEqual(stats["disabled_users"], int(row["disabled_users"]))
        self.assertEqual(stats["admin_count"], int(row["admin_count"]))
        self.assertEqual(stats["with_email"], int(row["with_email"]))
        self.assertEqual(stats["no_email"], int(row["no_email"]))
        self.assertEqual(stats["last_7d_new"], int(row["last_7d_new"]))
        self.assertEqual(
            stats["active_users"] + stats["disabled_users"], stats["total_users"]
        )
        self.assertEqual(
            stats["with_email"] + stats["no_email"], stats["total_users"]
        )
        self.assertGreaterEqual(stats["last_7d_new"], stats["today_new"])
        self.assertLess(stats["last_7d_new"], stats["total_users"])
        self.assertGreaterEqual(stats["today_new"], 4)
        self.assertGreaterEqual(stats["admin_count"], 2)
        self.assertGreaterEqual(stats["disabled_users"], 2)


if __name__ == "__main__":
    unittest.main()
