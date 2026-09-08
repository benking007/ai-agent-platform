# -*- coding: utf-8 -*-
"""策略预设模板持久化、CRUD 与角色权限 API。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


class TemplateApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "template_admin", "password": "pass1234"},
        )
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        user = cls.client.post(
            "/api/auth/register",
            json={"username": "template_user", "password": "pass1234"},
        )
        cls.user_headers = {"Authorization": f"Bearer {user.json()['token']}"}
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE username = ?",
                ("template_admin",),
            )

    def test_me_exposes_role_for_user_and_admin(self):
        user = self.client.get("/api/user/me", headers=self.user_headers)
        admin = self.client.get("/api/user/me", headers=self.admin_headers)
        self.assertEqual(user.status_code, 200, user.text)
        self.assertEqual(admin.status_code, 200, admin.text)
        self.assertEqual(user.json()["role"], "user")
        self.assertEqual(admin.json()["role"], "admin")

    def test_get_templates_and_category_filter(self):
        response = self.client.get("/api/templates", headers=self.user_headers)
        self.assertEqual(response.status_code, 200, response.text)
        items = response.json()["items"]
        keys = [item["key"] for item in items]
        self.assertGreaterEqual(len(items), 11)
        for expect in (
            "W1", "W2", "W3", "W3-CHG", "W4", "W5", "W6",
            "F1-EPS", "F1", "F2", "F3",
        ):
            self.assertIn(expect, keys)
        self.assertTrue(
            {"watch", "selfstock", "fund", "fundamental"}.issubset(
                {item["category"] for item in items}
            )
        )
        self.assertTrue(all(isinstance(item["var_defaults"], dict) for item in items))
        self.assertTrue(all(isinstance(item["schedule"], dict) for item in items))
        self.assertTrue(all(isinstance(item.get("card_config"), dict) for item in items))
        self.assertIn(
            "<标的>", next(item for item in items if item["key"] == "W1")["prompt"]
        )
        w3 = next(item for item in items if item["key"] == "W3")
        self.assertEqual(
            [c["key"] for c in w3["card_config"].get("conditions") or []],
            ["ema21", "rsi30", "vol2x", "custom"],
        )
        self.assertEqual(w3["card_config"].get("freq"), "30m")
        w6 = next(item for item in items if item["key"] == "W6")
        self.assertEqual(w6["card_config"].get("freq"), "daily")
        self.assertEqual(w6["card_config"].get("time"), "08:30")
        f1 = next(item for item in items if item["key"] == "F1")
        self.assertEqual(f1["category"], "fund")
        self.assertEqual(f1["card_config"].get("time"), "08:40")

        created = self.client.post(
            "/api/templates",
            headers=self.admin_headers,
            json=self._body(key="FILTER_ONLY", category="custom"),
        )
        self.assertEqual(created.status_code, 201, created.text)
        filtered = self.client.get(
            "/api/templates?category=custom", headers=self.user_headers
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(
            [item["key"] for item in filtered.json()["items"]], ["FILTER_ONLY"]
        )

    def test_admin_crud(self):
        created = self.client.post(
            "/api/templates",
            headers=self.admin_headers,
            json=self._body(key="CRUD_TEMPLATE"),
        )
        self.assertEqual(created.status_code, 201, created.text)
        item = created.json()
        self.assertIsInstance(item["id"], int)
        self.assertEqual(item["key"], "CRUD_TEMPLATE")
        self.assertEqual(item["var_defaults"], {"标的": "Apple"})
        self.assertEqual(
            item["schedule"], {"planType": "repeat", "freq": "daily", "time": "10:00"}
        )
        self.assertEqual(item.get("card_config"), {})

        updated = self.client.put(
            f"/api/templates/{item['id']}",
            headers=self.admin_headers,
            json={"title": "已更新模板", "enabled": False, "sort_order": 99},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["title"], "已更新模板")
        self.assertFalse(updated.json()["enabled"])
        self.assertEqual(updated.json()["sort_order"], 99)
        self.assertEqual(updated.json()["prompt"], item["prompt"])

        deleted = self.client.delete(
            f"/api/templates/{item['id']}", headers=self.admin_headers
        )
        self.assertEqual(deleted.status_code, 204, deleted.text)
        self.assertNotIn(
            item["id"],
            [
                row["id"]
                for row in self.client.get(
                    "/api/templates", headers=self.user_headers
                ).json()["items"]
            ],
        )

    def test_card_config_execution_kind_validation_and_legacy_compatibility(self):
        valid = self._body(key="VALID_EXECUTION_PROFILE")
        valid["card_config"] = {
            "execution_kind": "screen_only",
            "subject_type": "asset",
            "subject_scope": "universe",
            "pipeline": "screen_list",
            "requires_advice_safety": False,
        }
        created = self.client.post(
            "/api/templates", headers=self.admin_headers, json=valid
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(
            created.json()["card_config"]["execution_kind"], "screen_only"
        )
        instantiated = self.client.post(
            "/api/automations",
            headers=self.user_headers,
            json={
                "name": "由 profile 模板创建",
                "task_type": "W1_WATCH_TIME",
                "schedule_type": "daily",
                "schedule_value": "09:00",
                "template_id": "VALID_EXECUTION_PROFILE",
                "status": "draft",
            },
        )
        self.assertEqual(instantiated.status_code, 201, instantiated.text)
        self.assertEqual(
            instantiated.json()["definition"]["execution_profile"],
            {
                "execution_kind": "screen_only",
                "subject_type": "asset",
                "subject_scope": "universe",
                "pipeline": "screen_list",
                "requires_advice_safety": False,
                "analysis_topk": 10,
                "schema_version": 1,
            },
        )

        invalid = self._body(key="INVALID_EXECUTION_PROFILE")
        invalid["card_config"] = {"execution_kind": "screen_sometimes"}
        rejected = self.client.post(
            "/api/templates", headers=self.admin_headers, json=invalid
        )
        self.assertEqual(rejected.status_code, 422, rejected.text)

        legacy = self.client.post(
            "/api/templates",
            headers=self.admin_headers,
            json=self._body(key="LEGACY_DIRTY_PROFILE"),
        )
        self.assertEqual(legacy.status_code, 201, legacy.text)
        legacy_id = legacy.json()["id"]
        with get_conn() as conn:
            conn.execute(
                "UPDATE task_template SET card_config = ? WHERE id = ?",
                ('{"execution_kind":"legacy_unknown"}', legacy_id),
            )
        readable = self.client.get("/api/templates", headers=self.user_headers)
        self.assertEqual(readable.status_code, 200, readable.text)
        dirty = next(
            item
            for item in readable.json()["items"]
            if item["id"] == legacy_id
        )
        self.assertEqual(dirty["card_config"]["execution_kind"], "legacy_unknown")
        edited = self.client.put(
            f"/api/templates/{legacy_id}",
            headers=self.admin_headers,
            json={"title": "旧模板仍可编辑"},
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["title"], "旧模板仍可编辑")

    def test_non_admin_cannot_mutate(self):
        body = self._body(key="FORBIDDEN_TEMPLATE")
        created = self.client.post(
            "/api/templates", headers=self.admin_headers, json=body
        )
        self.assertEqual(created.status_code, 201, created.text)
        template_id = created.json()["id"]

        post = self.client.post("/api/templates", headers=self.user_headers, json=body)
        put = self.client.put(
            f"/api/templates/{template_id}",
            headers=self.user_headers,
            json={"title": "越权"},
        )
        delete = self.client.delete(
            f"/api/templates/{template_id}", headers=self.user_headers
        )
        self.assertEqual(post.status_code, 403, post.text)
        self.assertEqual(put.status_code, 403, put.text)
        self.assertEqual(delete.status_code, 403, delete.text)

    def test_seed_is_idempotent(self):
        init_db()
        init_db()
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT key, COUNT(*) AS n FROM task_template "
                "WHERE key IN ('W1', 'W2', 'W3', 'W4', 'W5', 'W6') "
                "GROUP BY key ORDER BY key"
            ).fetchall()
        self.assertEqual(
            [row["key"] for row in rows], ["W1", "W2", "W3", "W4", "W5", "W6"]
        )
        self.assertTrue(all(row["n"] == 1 for row in rows))

    @staticmethod
    def _body(*, key: str, category: str = "watch") -> dict:
        return {
            "key": key,
            "task_type": "W1_WATCH_TIME",
            "category": category,
            "title": "测试模板",
            "desc": "测试描述",
            "prompt": "盯住 <标的>",
            "var_defaults": {"标的": "Apple"},
            "schedule": {"planType": "repeat", "freq": "daily", "time": "10:00"},
            "enabled": True,
            "sort_order": 10,
        }


class F1EpsCheckTests(unittest.TestCase):
    def test_insert_f1_eps_passes_db_check(self):
        init_db()
        with get_conn() as conn:
            uid = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("f1eps_user", "x"),
            ).lastrowid
            conn.execute(
                "INSERT INTO automation_task "
                "(user_id, name, description, task_type, schedule_type, schedule_value, "
                "symbols, proposal, clarification) "
                "VALUES (?, ?, '', 'F1_EPS', 'daily', '09:00', '[]', '{}', '[]')",
                (uid, "F1 EPS 任务"),
            )
            row = conn.execute(
                "SELECT task_type FROM automation_task WHERE name = ?",
                ("F1 EPS 任务",),
            ).fetchone()
        self.assertEqual(row["task_type"], "F1_EPS")


if __name__ == "__main__":
    unittest.main()
