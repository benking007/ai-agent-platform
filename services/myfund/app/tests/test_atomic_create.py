# -*- coding: utf-8 -*-
"""原子化创建收口：chat 批准 / 模板 prompt / 状态机 / rebuild / 构建超时。"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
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


from fastapi.testclient import TestClient  # noqa: E402

from app.build_service import expire_stale_builds, run_build, submit_build  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402


FOUR = (
    "## 目标\n后台生成\n"
    "## 标的\n600519\n"
    "## 参数\nx\n"
    "## 完成判据\ny"
)


class AtomicCreateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls._cm = TestClient(app)
        cls.client = cls._cm.__enter__()
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "atomic_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "atomic_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    def setUp(self):
        import app.build_service as bs

        with bs._lock:
            bs._started.clear()

    def _payload(self, **extra):
        body = {
            "name": extra.pop("name", "原子创建"),
            "description": extra.pop("description", "收口"),
            "task_type": extra.pop("task_type", "W6_SCHEDULED_REPORT"),
            "schedule_type": extra.pop("schedule_type", "daily"),
            "schedule_value": extra.pop("schedule_value", "08:30"),
            "symbols": extra.pop("symbols", ["600519"]),
            "enabled": extra.pop("enabled", True),
        }
        body.update(extra)
        return body

    def _create_pending(self, **extra):
        extra.setdefault("status", "pending_approval")
        extra.setdefault("enabled", False)
        extra.setdefault("name", extra.get("name", "待批提案"))
        res = self.client.post(
            "/api/automations",
            headers=self.headers,
            json=self._payload(**extra),
        )
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(res.json()["status"], "pending_approval")
        return res.json()

    def _create_building(self, **extra):
        with patch("app.build_service.submit_build"):
            res = self.client.post(
                "/api/automations",
                headers=self.headers,
                json=self._payload(**extra),
            )
        self.assertEqual(res.status_code, 201, res.text)
        return res.json()

    def _listed(self, task_id):
        listed = self.client.get("/api/automations", headers=self.headers)
        self.assertEqual(listed.status_code, 200)
        return next(r for r in listed.json() if r["id"] == task_id)

    def test_approve_goes_building_and_submit_build_not_sync_prompt(self):
        created = self._create_pending(name="批准走构建")
        tid = created["id"]

        with patch("app.automation_creator.generate_task_prompt") as mock_gen, patch(
            "app.build_service.submit_build"
        ) as mock_submit:
            res = self.client.post(
                f"/api/automations/{tid}/approve", headers=self.headers
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["status"], "building")
        self.assertTrue(body["approved_at"])
        mock_gen.assert_not_called()
        mock_submit.assert_called_once_with(tid)

        def fake_gen(task_row, template_prompt=None):
            return FOUR

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, lambda row: {"planned": True}),
        ):
            run_build(tid)

        found = self._listed(tid)
        self.assertEqual(found["status"], "active")
        self.assertIn("后台生成", found["prompt"])

    def test_template_id_uses_prewritten_prompt_skips_llm(self):
        with patch("app.build_service.submit_build"):
            res = self.client.post(
                "/api/automations",
                headers=self.headers,
                json=self._payload(
                    name="模板创建",
                    task_type="W6_SCHEDULED_REPORT",
                    template_id="W6_SCHEDULED_REPORT",
                    required_dimensions=["600519 的价格与风险发生了哪些变化？"],
                ),
            )
        self.assertEqual(res.status_code, 201, res.text)
        tid = res.json()["id"]
        self.assertEqual(res.json()["status"], "building")

        from app.build_planner import generate_prompt as real_gen

        with patch(
            "app.build_service._load_planner",
            return_value=(real_gen, lambda row: {"planned": True}),
        ), patch("app.automation_runner.invoke_agent") as mock_ask:
            run_build(tid)
        mock_ask.assert_not_called()

        found = self._listed(tid)
        self.assertEqual(found["status"], "active")
        self.assertIn("## 目标", found["prompt"])
        self.assertIn("## 标的", found["prompt"])
        self.assertIn("模板创建", found["prompt"])

    def test_same_task_type_uses_exact_template_id(self):
        key = "W6-ALT-R1"
        prompt = "ALT-R1 专属模板：{name}；标的 {symbols}"
        with get_conn() as conn:
            conn.execute('DELETE FROM task_template WHERE "key" = ?', (key,))
            conn.execute(
                "INSERT INTO task_template "
                '("key", task_type, category, title, "desc", prompt, var_defaults, '
                "schedule, enabled, sort_order, created_by, card_config) "
                "VALUES (?, ?, ?, ?, ?, ?, '{}', '{}', 1, 999, NULL, '{}')",
                (
                    key,
                    "W6_SCHEDULED_REPORT",
                    "watch",
                    "同类型替代模板",
                    "验证精确模板身份",
                    prompt,
                ),
            )
        try:
            created = self._create_building(
                name="精确模板",
                task_type="W6_SCHEDULED_REPORT",
                template_id=key,
                required_dimensions=["600519 的价格与风险发生了哪些变化？"],
            )
            # 异步构建读取创建时快照，而不是依赖模板稍后仍存在或仍未被修改。
            with get_conn() as conn:
                conn.execute('DELETE FROM task_template WHERE "key" = ?', (key,))
            from app.build_planner import generate_prompt as real_gen

            with patch(
                "app.build_service._load_planner",
                return_value=(real_gen, lambda row: {"planned": True}),
            ), patch("app.automation_runner.invoke_agent") as mock_ask:
                run_build(created["id"])
            mock_ask.assert_not_called()
            found = self._listed(created["id"])
            self.assertIn("ALT-R1 专属模板", found["prompt"])
            self.assertEqual(found["template_id"], key)
        finally:
            with get_conn() as conn:
                conn.execute('DELETE FROM task_template WHERE "key" = ?', (key,))

    def test_task_draft_fields_are_persisted_and_returned(self):
        with patch("app.build_service.submit_build"):
            res = self.client.post(
                "/api/automations",
                headers=self.headers,
                json=self._payload(
                    name="统一草案",
                    task_type="W3_CONDITION",
                    template_id="W3",
                    source="watchlist",
                    plan_type="once",
                    params={"threshold": 10, "period": 14},
                    conditions={"logic": "AND", "preset": ["rsi30"]},
                    universe={
                        "mode": "snapshot",
                        "asset_type": "stock",
                        "symbols": ["600519"],
                    },
                    required_dimensions=["price", "signal"],
                    optional_dimensions=["news"],
                    metrics=[{"key": "rsi", "period": 14}],
                    output_contract={"format": "brief", "citations": True},
                    data_plan={"news": True},
                    plugin="market-data",
                ),
            )
        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertEqual(body["source"], "watchlist")
        self.assertEqual(body["template_id"], "W3")
        self.assertEqual(body["plan_type"], "once")
        self.assertEqual(body["params"]["threshold"], 10)
        self.assertEqual(body["conditions"]["preset"], ["rsi30"])
        self.assertEqual(body["universe"]["mode"], "snapshot")
        self.assertEqual(body["required_dimensions"], ["price", "signal"])
        self.assertEqual(body["metrics"][0]["key"], "rsi")
        self.assertEqual(body["output_contract"]["format"], "brief")
        self.assertEqual(body["plugin"], "market-data")
        self.assertEqual(body["definition"]["schema_version"], 1)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT definition, source, template_id, plugin "
                "FROM automation_task WHERE id = ?",
                (body["id"],),
            ).fetchone()
        self.assertEqual(row["source"], "watchlist")
        self.assertEqual(row["template_id"], "W3")
        self.assertEqual(row["plugin"], "market-data")

    def test_invalid_schedule_is_rejected_before_insert(self):
        before = len(self.client.get("/api/automations", headers=self.headers).json())
        for schedule_type, schedule_value in (
            ("daily", "25:00"),
            ("interval", "0m"),
            ("cron", "0 8 32 * *"),
        ):
            res = self.client.post(
                "/api/automations",
                headers=self.headers,
                json=self._payload(
                    schedule_type=schedule_type,
                    schedule_value=schedule_value,
                ),
            )
            self.assertEqual(res.status_code, 422, res.text)
        after = len(self.client.get("/api/automations", headers=self.headers).json())
        self.assertEqual(after, before)

    def test_unknown_create_field_is_not_silently_ignored(self):
        res = self.client.post(
            "/api/automations",
            headers=self.headers,
            json=self._payload(unknown_semantic={"lost": True}),
        )
        self.assertEqual(res.status_code, 422, res.text)

    def test_illegal_transitions_conflict(self):
        created = self._create_building(name="非法迁移")
        tid = created["id"]

        patched = self.client.patch(
            f"/api/automations/{tid}",
            headers=self.headers,
            json={"name": "改名"},
        )
        self.assertIn(patched.status_code, (409, 422), patched.text)

        def fake_gen(task_row, template_prompt=None):
            return FOUR

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, lambda row: {"planned": True}),
        ):
            run_build(tid)
        self.assertEqual(self._listed(tid)["status"], "active")

        rebuilt = self.client.post(
            f"/api/automations/{tid}/rebuild", headers=self.headers
        )
        self.assertIn(rebuilt.status_code, (409, 422), rebuilt.text)

        status_patch = self.client.patch(
            f"/api/automations/{tid}",
            headers=self.headers,
            json={"status": "building"},
        )
        self.assertIn(status_patch.status_code, (409, 422), status_patch.text)

    def test_rebuild_failed_then_active_rejects_active(self):
        created = self._create_building(name="失败可重建")
        tid = created["id"]

        def boom(task_row, template_prompt=None):
            raise RuntimeError("planner boom")

        with patch(
            "app.build_service._load_planner",
            return_value=(boom, lambda row: None),
        ):
            run_build(tid)
        self.assertEqual(self._listed(tid)["status"], "failed")

        with patch("app.build_service.submit_build") as mock_submit:
            res = self.client.post(
                f"/api/automations/{tid}/rebuild", headers=self.headers
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["status"], "building")
        mock_submit.assert_called_once_with(tid)

        def fake_gen(task_row, template_prompt=None):
            return FOUR

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_gen, lambda row: {"planned": True}),
        ):
            run_build(tid)
        self.assertEqual(self._listed(tid)["status"], "active")

        again = self.client.post(
            f"/api/automations/{tid}/rebuild", headers=self.headers
        )
        self.assertIn(again.status_code, (409, 422), again.text)

    def test_building_timeout_marks_failed(self):
        created = self._create_building(name="构建超时")
        tid = created["id"]
        now = datetime(2026, 8, 27, 12, 0, 0)
        started = now - timedelta(minutes=11)
        with get_conn() as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)")}
            if "build_started_at" in cols:
                conn.execute(
                    "UPDATE automation_task SET build_started_at = ? WHERE id = ?",
                    (started.strftime("%Y-%m-%d %H:%M:%S"), tid),
                )
            else:
                conn.execute(
                    "UPDATE automation_task SET created_at = ? WHERE id = ?",
                    (started.strftime("%Y-%m-%d %H:%M:%S"), tid),
                )
        n = expire_stale_builds(now=now)
        self.assertGreaterEqual(n, 1)
        found = self._listed(tid)
        self.assertEqual(found["status"], "failed")
        self.assertIn("构建超时", found.get("rejected_reason") or "")

    def test_submit_build_records_start_and_is_idempotent(self):
        created = self._create_building(name="记录开始时间")
        tid = created["id"]
        gate = threading.Event()

        def blocker(task_id):
            gate.wait(timeout=2)

        with patch("app.build_service.run_build", side_effect=blocker):
            self.assertTrue(submit_build(tid))
            self.assertFalse(submit_build(tid))
            import app.build_service as bs

            with bs._lock:
                self.assertIn(tid, bs._started)
            gate.set()


if __name__ == "__main__":
    unittest.main()
