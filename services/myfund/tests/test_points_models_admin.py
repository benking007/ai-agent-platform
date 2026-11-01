# -*- coding: utf-8 -*-
"""模型管理、点数账户/计费与管理员用户 API 验收测试。"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-points-art-")
_prev = {
    key: os.environ.get(key)
    for key in (
        "DB_PATH",
        "MYFUND_ARTIFACTS_ROOT",
        "MYFUND_AGIM_ENABLED",
        "MYFUND_SCHEDULER_ENABLED",
        "MYFUND_SIGNUP_BONUS_POINTS",
    )
}
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_SIGNUP_BONUS_POINTS"] = "2000"

from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402


def tearDownModule():
    for key, value in _prev.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class PointsModelsAdminApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "feature_admin", "password": "pass1234"},
        )
        cls.assert_status(admin, 201)
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        user = cls.client.post(
            "/api/auth/register",
            json={"username": "feature_user", "password": "pass1234"},
        )
        cls.assert_status(user, 201)
        cls.user_headers = {"Authorization": f"Bearer {user.json()['token']}"}
        cls.user_id = user.json()["id"]
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE username = ?",
                ("feature_admin",),
            )

    @staticmethod
    def assert_status(response, expected):
        if response.status_code != expected:
            raise AssertionError(
                f"expected {expected}, got {response.status_code}: {response.text}"
            )

    def test_01_register_grants_signup_bonus_and_me_balance(self):
        response = self.client.post(
            "/api/auth/register",
            json={"username": "bonus_user", "password": "pass1234"},
        )
        self.assert_status(response, 201)
        self.assertEqual(response.json()["balance"], 2000)
        me = self.client.get(
            "/api/user/me",
            headers={"Authorization": f"Bearer {response.json()['token']}"},
        )
        self.assert_status(me, 200)
        self.assertEqual(me.json()["balance"], 2000)
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT delta, type FROM user_point_transaction "
                "WHERE user_id = ? ORDER BY id",
                (response.json()["id"],),
            ).fetchall()
        self.assertEqual(
            [(row["delta"], row["type"]) for row in rows], [(2000, "grant")]
        )

    def test_02_models_fallback_has_contract_fields(self):
        response = self.client.get("/api/models", headers=self.user_headers)
        self.assert_status(response, 200)
        items = response.json()["items"]
        self.assertEqual([item["key"] for item in items], ["flash", "pro", "vision"])
        self.assertEqual(
            [item["backend"] for item in items],
            [
                "deepseek-v4-flash",
                "deepseek-v4-pro",
                "deepseek-v4-flash-vision-exp",
            ],
        )
        required = {
            "id",
            "key",
            "name",
            "backend",
            "provider",
            "base_url",
            "api_key_masked",
            "timeout_sec",
            "max_tokens",
            "temperature",
            "extra_config",
            "price_per_1k_input",
            "price_per_1k_output",
            "thinking_level",
            "step_reflect",
            "enabled",
            "sort_order",
            "is_default",
        }
        self.assertTrue(all(required.issubset(item) for item in items))
        self.assertTrue(all(item["thinking_level"] == "high" for item in items))
        self.assertTrue(all(item["base_url"] == "https://api.deepseek.com/v1" for item in items))
        self.assertTrue(all(item["timeout_sec"] == 60 for item in items))
        self.assertTrue(all(item["api_key_masked"] == "" for item in items))

    def test_03_model_crud_and_admin_guard(self):
        body = {
            "key": "custom-flash",
            "name": "自定义 Flash",
            "backend": "deepseek-v4-flash",
            "provider": "deepseek",
            "price_per_1k_input": 3,
            "price_per_1k_output": 4,
            "thinking_level": "medium",
            "step_reflect": False,
            "enabled": True,
            "sort_order": 8,
            "is_default": False,
        }
        denied = self.client.post("/api/models", headers=self.user_headers, json=body)
        self.assert_status(denied, 403)
        created = self.client.post("/api/models", headers=self.admin_headers, json=body)
        self.assert_status(created, 201)
        item = created.json()
        self.assertEqual(item["key"], "custom-flash")
        self.assertEqual(item["price_per_1k_output"], 4)
        updated = self.client.put(
            f"/api/models/{item['id']}",
            headers=self.admin_headers,
            json={"name": "自定义 Flash 2", "enabled": False},
        )
        self.assert_status(updated, 200)
        self.assertEqual(updated.json()["name"], "自定义 Flash 2")
        self.assertFalse(updated.json()["enabled"])
        deleted = self.client.delete(
            f"/api/models/{item['id']}", headers=self.admin_headers
        )
        self.assert_status(deleted, 204)

    def test_04_model_connection_config_masks_key_and_preserves_it(self):
        body = {
            "key": "configured-model",
            "name": "已配置模型",
            "backend": "configured-backend",
            "provider": "custom",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-live-secret-123456789",
            "timeout_sec": 45.5,
            "max_tokens": 4096,
            "temperature": 0.7,
            "extra_config": '{"top_p": 0.9}',
        }
        created = self.client.post(
            "/api/models", headers=self.admin_headers, json=body
        )
        self.assert_status(created, 201)
        item = created.json()
        self.assertEqual(item["base_url"], body["base_url"])
        self.assertEqual(item["timeout_sec"], body["timeout_sec"])
        self.assertEqual(item["max_tokens"], body["max_tokens"])
        self.assertEqual(item["temperature"], body["temperature"])
        self.assertEqual(item["extra_config"], body["extra_config"])
        self.assertEqual(item["api_key_masked"], "sk-l***6789")
        self.assertNotIn("api_key", item)
        self.assertNotIn(body["api_key"], json.dumps(item))

        updated = self.client.put(
            f"/api/models/{item['id']}",
            headers=self.admin_headers,
            json={"timeout_sec": 120},
        )
        self.assert_status(updated, 200)
        self.assertEqual(updated.json()["timeout_sec"], 120)
        self.assertEqual(updated.json()["api_key_masked"], item["api_key_masked"])

        cleared_optional = self.client.put(
            f"/api/models/{item['id']}",
            headers=self.admin_headers,
            json={"max_tokens": None, "temperature": None},
        )
        self.assert_status(cleared_optional, 200)
        self.assertIsNone(cleared_optional.json()["max_tokens"])
        self.assertIsNone(cleared_optional.json()["temperature"])

        masked_update = self.client.put(
            f"/api/models/{item['id']}",
            headers=self.admin_headers,
            json={"api_key": item["api_key_masked"]},
        )
        self.assert_status(masked_update, 200)
        self.assertEqual(masked_update.json()["api_key_masked"], item["api_key_masked"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT api_key, timeout_sec FROM model WHERE id = ?", (item["id"],)
            ).fetchone()
        self.assertEqual(row["api_key"], body["api_key"])
        self.assertEqual(row["timeout_sec"], 120)

        invalid = self.client.post(
            "/api/models",
            headers=self.admin_headers,
            json={"key": "invalid-config", "extra_config": "{not-json"},
        )
        self.assert_status(invalid, 422)

    def test_05_legacy_model_table_gets_connection_columns(self):
        legacy = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        legacy.close()
        previous_path = config.DB_PATH
        previous_engine = config.DB_ENGINE
        try:
            with sqlite3.connect(legacy.name) as conn:
                conn.execute(
                    "CREATE TABLE model ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "key TEXT NOT NULL UNIQUE, name TEXT NOT NULL, backend TEXT NOT NULL, "
                    "provider TEXT NOT NULL, price_per_1k_input REAL NOT NULL DEFAULT 1, "
                    "price_per_1k_output REAL NOT NULL DEFAULT 2, "
                    "thinking_level TEXT NOT NULL DEFAULT 'high', "
                    "step_reflect INTEGER NOT NULL DEFAULT 1, "
                    "enabled INTEGER NOT NULL DEFAULT 1, sort_order INTEGER NOT NULL DEFAULT 0, "
                    "is_default INTEGER NOT NULL DEFAULT 0, "
                    "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
                    "updated_at TEXT NOT NULL DEFAULT (datetime('now'))"
                    ")"
                )
                conn.execute(
                    "INSERT INTO model (key, name, backend, provider) "
                    "VALUES ('legacy', '老模型', 'legacy-backend', 'legacy')"
                )
            config.DB_ENGINE = "sqlite"
            os.environ["DB_ENGINE"] = "sqlite"
            config.DB_PATH = legacy.name
            init_db()
            init_db()
            with get_conn() as conn:
                columns = {
                    row[1] for row in conn.execute("PRAGMA table_info(model)").fetchall()
                }
                row = conn.execute(
                    "SELECT base_url, api_key, timeout_sec, max_tokens, temperature, "
                    "extra_config FROM model WHERE key = 'legacy'"
                ).fetchone()
            self.assertTrue(
                {
                    "base_url",
                    "api_key",
                    "timeout_sec",
                    "max_tokens",
                    "temperature",
                    "extra_config",
                }.issubset(columns)
            )
            self.assertEqual(
                tuple(row), ("", "", 60, None, None, "{}")
            )
        finally:
            config.DB_ENGINE = previous_engine
            os.environ["DB_ENGINE"] = previous_engine
            config.DB_PATH = previous_path
            os.unlink(legacy.name)

    def test_04_admin_users_filter_patch_and_points(self):
        denied = self.client.get("/api/admin/users", headers=self.user_headers)
        self.assert_status(denied, 403)
        listed = self.client.get(
            "/api/admin/users?q=feature_user&limit=1&offset=0",
            headers=self.admin_headers,
        )
        self.assert_status(listed, 200)
        self.assertEqual(len(listed.json()["items"]), 1)
        self.assertEqual(listed.json()["total"], 1)
        item = listed.json()["items"][0]
        self.assertEqual(item["username"], "feature_user")
        self.assertEqual(item["balance"], 2000)
        self.assertEqual(item["total_granted"], 2000)
        adjusted = self.client.post(
            f"/api/admin/users/{self.user_id}/points",
            headers=self.admin_headers,
            json={"delta": 250, "note": "测试充值"},
        )
        self.assert_status(adjusted, 200)
        self.assertEqual(adjusted.json(), {"ok": True, "balance": 2250})
        patched = self.client.patch(
            f"/api/admin/users/{self.user_id}",
            headers=self.admin_headers,
            json={"role": "admin", "enabled": 1},
        )
        self.assert_status(patched, 200)
        self.assertEqual(patched.json()["role"], "admin")
        self.assertEqual(patched.json()["enabled"], True)

    def test_05_consume_points_uses_model_price_and_is_idempotent(self):
        from app.points import consume_points, get_balance

        created = self.client.post(
            "/api/models",
            headers=self.admin_headers,
            json={
                "key": "priced",
                "name": "计费模型",
                "backend": "priced-backend",
                "provider": "test",
                "price_per_1k_input": 3,
                "price_per_1k_output": 4,
                "thinking_level": "high",
                "step_reflect": True,
                "enabled": True,
                "sort_order": 9,
                "is_default": False,
            },
        )
        self.assert_status(created, 201)
        before = get_balance(self.user_id)
        first = consume_points(self.user_id, "priced", 1000, 2000, "same-ref")
        second = consume_points(self.user_id, "priced", 1000, 2000, "same-ref")
        # round(1000/2000*3)+round(2000/2000*4)=round(1.5)+4=6
        self.assertEqual(first, before - 6)
        self.assertEqual(second, first)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT delta, points, type, model_key, tokens_input, tokens_output "
                "FROM user_point_transaction WHERE user_id = ? AND ref_id = ?",
                (self.user_id, "same-ref"),
            ).fetchone()
        self.assertEqual(
            tuple(row),
            (-6, 6, "consume", "priced", 1000, 2000),
        )
        with self.assertRaises(ValueError):
            consume_points(self.user_id, "priced", 1000, 2000, None)
        with self.assertRaises(ValueError):
            consume_points(self.user_id, "priced", 1000, 2000, "  ")

    def test_05_cached_input_discount_uses_default_and_boundary_rates(self):
        from app.points import consume_points

        # 缺省入价 0.31，2000 输入且全部 cached。
        # 50% → 计费输入 1000，round(1000/2000*0.31)=0。
        # 0% → round(2000/2000*0.31)=0。100% → round(1000/2000*0.31)=0。
        cases = (
            ("cache-default-50", None, 0),
            ("cache-zero", 0, 0),
            ("cache-full", 100, 0),
        )
        for ref_id, discount, expected in cases:
            kwargs = {"cached_input_tokens": 2000}
            if discount is not None:
                kwargs["cache_discount_percent"] = discount
            consume_points(
                self.user_id,
                "missing-price-model",
                2000,
                0,
                ref_id,
                **kwargs,
            )
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT points, tokens_input, tokens_output "
                    "FROM user_point_transaction WHERE user_id = ? AND ref_id = ?",
                    (self.user_id, ref_id),
                ).fetchone()
            self.assertEqual(tuple(row), (expected, 2000, 0))

    def test_06_chat_rejects_empty_balance_before_job_creation(self):
        target = self.client.post(
            "/api/auth/register",
            json={"username": "no_points_chat", "password": "pass1234"},
        )
        self.assert_status(target, 201)
        target_id = target.json()["id"]
        self.assert_status(
            self.client.post(
                f"/api/admin/users/{target_id}/points",
                headers=self.admin_headers,
                json={"delta": -2000},
            ),
            200,
        )
        target_headers = {"Authorization": f"Bearer {target.json()['token']}"}
        with patch("app.chat.start_chat_job") as run:
            response = self.client.post(
                "/api/chat",
                headers=target_headers,
                json={"message": "分析下 600519"},
            )
        self.assert_status(response, 402)
        detail = response.json()["detail"]
        self.assertIn("预估消耗", detail)
        self.assertIn("当前余额 0 点", detail)
        self.assertEqual(response.json().get("code"), "insufficient_points")
        run.assert_not_called()

    def test_06_admin_adjustment_rejects_negative_balance(self):
        target = self.client.post(
            "/api/auth/register",
            json={"username": "no_overdraft_user", "password": "pass1234"},
        )
        self.assert_status(target, 201)
        target_id = target.json()["id"]
        response = self.client.post(
            f"/api/admin/users/{target_id}/points",
            headers=self.admin_headers,
            json={"delta": -2001, "note": "不允许透支"},
        )
        self.assert_status(response, 400)
        self.assertEqual(response.json()["detail"], "点数调整后余额不能小于 0")
        with get_conn() as conn:
            balance = conn.execute(
                "SELECT balance FROM user_point_account WHERE user_id = ?",
                (target_id,),
            ).fetchone()["balance"]
            adjustments = conn.execute(
                "SELECT COUNT(*) FROM user_point_transaction "
                "WHERE user_id = ? AND type = 'admin_adjust'",
                (target_id,),
            ).fetchone()[0]
        self.assertEqual(balance, 2000)
        self.assertEqual(adjustments, 0)

    def test_06_concurrent_consumption_keeps_ledger_and_balance_consistent(self):
        from app.points import InsufficientPointsError, adjust_points, consume_points

        target = self.client.post(
            "/api/auth/register",
            json={"username": "concurrent_points", "password": "pass1234"},
        )
        self.assert_status(target, 201)
        target_id = target.json()["id"]
        # 余额 5，恰为一次 round(5000/2000*2)=5，另一笔应不足。
        adjust_points(target_id, -1995, "并发用例准备")
        barrier = threading.Barrier(2)

        def consume_or_reject(ref_id: str) -> str:
            barrier.wait(timeout=5)
            try:
                consume_points(
                    target_id,
                    "missing-price-model",
                    0,
                    5000,
                    ref_id,
                )
                return "ok"
            except InsufficientPointsError:
                return "insufficient"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(consume_or_reject, ("concurrent-a", "concurrent-b")))

        with get_conn() as conn:
            account = conn.execute(
                "SELECT balance FROM user_point_account WHERE user_id = ?",
                (target_id,),
            ).fetchone()["balance"]
            consumed = conn.execute(
                "SELECT COALESCE(SUM(ABS(delta)), 0) FROM user_point_transaction "
                "WHERE user_id = ? AND type = 'consume'",
                (target_id,),
            ).fetchone()[0]
            rows = conn.execute(
                "SELECT ref_id FROM user_point_transaction "
                "WHERE user_id = ? AND type = 'consume' ORDER BY id",
                (target_id,),
            ).fetchall()
        self.assertEqual(account, 0)
        self.assertEqual(consumed, 5)
        self.assertEqual(sorted(outcomes), ["insufficient", "ok"])
        self.assertEqual(len(rows), 1)

    def test_06_insufficient_consume_can_replay_after_top_up(self):
        from app.points import InsufficientPointsError, adjust_points, consume_points

        target = self.client.post(
            "/api/auth/register",
            json={"username": "replay_points", "password": "pass1234"},
        )
        self.assert_status(target, 201)
        target_id = target.json()["id"]
        adjust_points(target_id, -2000, "清空余额")
        with self.assertRaises(InsufficientPointsError):
            consume_points(target_id, "missing-price-model", 0, 5000, "run-replay")
        with get_conn() as conn:
            pending = conn.execute(
                "SELECT COUNT(*) FROM user_point_transaction "
                "WHERE user_id = ? AND ref_id = ?",
                (target_id, "run-replay"),
            ).fetchone()[0]
        self.assertEqual(pending, 0)
        adjust_points(target_id, 20, "充值后补扣")
        after = consume_points(target_id, "missing-price-model", 0, 5000, "run-replay")
        # 充值 20 − round(5000/2000*2)=15
        self.assertEqual(after, 15)
        self.assertEqual(
            consume_points(target_id, "missing-price-model", 0, 5000, "run-replay"),
            15,
        )

    def test_07_chat_done_charges_usage_once(self):
        target = self.client.post(
            "/api/auth/register",
            json={"username": "chat_charge_user", "password": "pass1234"},
        )
        self.assert_status(target, 201)
        headers = {"Authorization": f"Bearer {target.json()['token']}"}
        job_id = "20260828-chat-usage"
        job_root = Path(tempfile.mkdtemp(prefix="myfund-chat-jobs-"))
        job_dir = job_root / job_id
        job_dir.mkdir(parents=True)
        log_path = job_dir / "log.txt"
        log_path.write_text(
            "[myfund] model: flash\n"
            + json.dumps(
                {
                    "ok": True,
                    "answer": "完成分析",
                    "model": "flash",
                    "usage": {"input_tokens": 1000, "output_tokens": 2000},
                    "events": [],
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        (job_dir / "status.json").write_text(
            json.dumps(
                {
                    "status": "done",
                    "exit_code": 0,
                    "log_path": str(log_path),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        def fake_start(message, symbols=None, session_key=None, model="auto", **_kw):
            return {"job_id": job_id, "log_path": str(log_path), "model": model}

        with (
            patch("app.chat.start_chat_job", side_effect=fake_start),
            patch("app.config.MYFUND_JOB_DATA_DIR", job_root),
            patch("app.jobs.config.MYFUND_JOB_DATA_DIR", job_root),
        ):
            created = self.client.post(
                "/api/chat", headers=headers, json={"message": "分析下 600519"}
            )
            self.assert_status(created, 202)
            first = self.client.get(f"/api/chat/jobs/{job_id}", headers=headers)
            self.assert_status(first, 200)
            second = self.client.get(f"/api/chat/jobs/{job_id}", headers=headers)
            self.assert_status(second, 200)
        me = self.client.get("/api/user/me", headers=headers)
        self.assert_status(me, 200)
        # flash 1/2：round(1000/2000*1)+round(2000/2000*2)=2
        self.assertEqual(me.json()["balance"], 1998)

    def test_08_automation_success_charges_actual_usage(self):
        from app.automation_runner import run_automation_task

        registered = self.client.post(
            "/api/auth/register",
            json={"username": "automation_user", "password": "pass1234"},
        )
        self.assert_status(registered, 201)
        automation_user_id = registered.json()["id"]
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO automation_task "
                "(user_id, name, description, task_type, schedule_type, schedule_value, "
                "symbols, enabled, status, proposal, clarification, timezone) "
                "VALUES (?, ?, '验证自动化计费', 'W6_SCHEDULED_REPORT', 'daily', "
                "'08:30', '[]', 1, "
                "'active', '{}', '[]', 'Asia/Shanghai')",
                (automation_user_id, "自动化计费测试"),
            )
            task_id = int(cur.lastrowid)
        answer = "# 结论\n" + ("这是一段足够长的自动化分析结论。" * 30)
        with patch(
            "app.automation_runner.invoke_agent",
            return_value={
                "ok": True,
                "answer": answer,
                "model": "flash",
                "usage": {"input_tokens": 1000, "output_tokens": 2000},
            },
        ) as invoke:
            result = run_automation_task(task_id, "manual")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(invoke.call_count, 5)
        self.assertEqual(
            self.client.get("/api/user/me", headers=self.admin_headers).status_code, 200
        )
        from app.points import get_balance

        # 无进展轮次提前终局后共 5 次调用，聚合 5000/10000 token 扣 12 点
        # （round(2.5)+round(10)，半数向偶数）；无 notify 摘要加扣。
        self.assertEqual(get_balance(automation_user_id), 9988)

    def test_09_usage_normalizer_exports_contract_shape(self):
        from app.points import normalize_usage

        self.assertEqual(
            normalize_usage({"tokensInput": 12, "tokensOutput": 34}),
            {"input_tokens": 12, "output_tokens": 34, "cached_input_tokens": 0},
        )
        self.assertEqual(
            normalize_usage(
                {
                    "prompt_tokens": 120,
                    "completion_tokens": 8,
                    "prompt_tokens_details": {"cached_tokens": 90},
                }
            ),
            {"input_tokens": 120, "output_tokens": 8, "cached_input_tokens": 90},
        )

    def _ledger(self, user_id: int) -> tuple[list[tuple], int]:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT type, delta, ref_id FROM user_point_transaction "
                "WHERE user_id = ? ORDER BY id",
                (user_id,),
            ).fetchall()
            balance = conn.execute(
                "SELECT balance FROM user_point_account WHERE user_id = ?",
                (user_id,),
            ).fetchone()["balance"]
        return [(r["type"], r["delta"], r["ref_id"]) for r in rows], int(balance)

    def test_10_startup_dedup_keeps_admin_adjust_rows_without_ref_id(self):
        """启动期按 (user_id, type, ref_id) 去重，不能删无 ref_id 的调账流水。"""
        from app.db import _ensure_point_tx_unique
        from app.points import adjust_points

        target = self.client.post(
            "/api/auth/register",
            json={"username": "ledger_keep_user", "password": "pass1234"},
        )
        self.assert_status(target, 201)
        target_id = target.json()["id"]
        adjust_points(target_id, 100, "补偿 A")
        adjust_points(target_id, -30, "扣罚 B")
        adjust_points(target_id, 5, "补偿 C")

        before_rows, before_balance = self._ledger(target_id)
        self.assertEqual(
            [row[:2] for row in before_rows],
            [
                ("grant", 2000),
                ("admin_adjust", 100),
                ("admin_adjust", -30),
                ("admin_adjust", 5),
            ],
        )
        self.assertTrue(all(row[2] is None for row in before_rows[1:]))
        self.assertEqual(before_balance, 2075)

        # 两次调用 == 两次服务重启；流水与余额都不能变。
        for _ in range(2):
            with get_conn() as conn:
                _ensure_point_tx_unique(conn)
        self.assertEqual(self._ledger(target_id), (before_rows, before_balance))

    def test_11_startup_dedup_still_collapses_duplicate_ref_ids(self):
        """去重仍对带 ref_id 的历史重复生效，且只保留最早一条。"""
        from app.db import _ensure_point_tx_unique, is_mysql

        if is_mysql():
            self.skipTest("MySQL 的 UNIQUE KEY 在 DDL 内，构造不出重复 ref_id")
        target = self.client.post(
            "/api/auth/register",
            json={"username": "ledger_dedup_user", "password": "pass1234"},
        )
        self.assert_status(target, 201)
        target_id = target.json()["id"]
        with get_conn() as conn:
            conn.execute("DROP INDEX IF EXISTS idx_user_point_tx_unique")
            for delta in (-7, -7, -9):
                conn.execute(
                    "INSERT INTO user_point_transaction "
                    "(user_id, delta, type, points, ref_id) "
                    "VALUES (?, ?, 'consume', ?, 'legacy-dup')",
                    (target_id, delta, -delta),
                )
            for delta in (3, 4):
                conn.execute(
                    "INSERT INTO user_point_transaction (user_id, delta, type, note) "
                    "VALUES (?, ?, 'admin_adjust', '无 ref_id')",
                    (target_id, delta),
                )
        with get_conn() as conn:
            _ensure_point_tx_unique(conn)
        rows, _balance = self._ledger(target_id)
        self.assertEqual(
            rows,
            [
                ("grant", 2000, f"signup:{target_id}"),
                ("consume", -7, "legacy-dup"),
                ("admin_adjust", 3, None),
                ("admin_adjust", 4, None),
            ],
        )
        with get_conn() as conn:
            indexes = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA index_list(user_point_transaction)"
                ).fetchall()
            }
        self.assertIn("idx_user_point_tx_unique", indexes)


if __name__ == "__main__":
    unittest.main()
