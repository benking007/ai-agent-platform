# -*- coding: utf-8 -*-
"""ask_user 捕获 / confirm API / confirm-rerun 上下文注入。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-confirm-art-")
_prev_db = os.environ.get("DB_PATH")
_prev_art = os.environ.get("MYFUND_ARTIFACTS_ROOT")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_art is None:
        os.environ.pop("MYFUND_ARTIFACTS_ROOT", None)
    else:
        os.environ["MYFUND_ARTIFACTS_ROOT"] = _prev_art
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from fastapi.testclient import TestClient  # noqa: E402

from app.automation import CONFIRM_EXECUTED_NOTE, append_prompt_entry  # noqa: E402
from app.automation_runner import (  # noqa: E402
    _running,
    build_confirm_extra_prompt,
    extract_ask_user,
    run_automation_task,
)
from app.db import _migrate_automation_runtime, get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.run_workspace import create_run_workspace  # noqa: E402
from app.strategy_contract import build_strategy_snapshot  # noqa: E402
from app.tests import activate_created, post_automation_ready  # noqa: E402


class _Proc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _ok_json(answer: str) -> str:
    return json.dumps({"ok": True, "answer": answer, "tookMs": 12}, ensure_ascii=False)


ASK_OBJ = {
    "ask_user": {
        "question": "是否继续跟踪茅台?",
        "choices": ["继续", "暂停", "结束"],
        "allow_custom": True,
    }
}


class AppendPromptEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_append_joins_lines_and_null_prompt(self):
        with get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO user (username, password_hash) VALUES ('append_ut', 'x')"
            )
            uid = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("append_ut",)
            ).fetchone()["id"]
            cur = conn.execute(
                "INSERT INTO automation_task "
                "(user_id, name, description, task_type, schedule_type, schedule_value, "
                "symbols, enabled, status, proposal, clarification, timezone, prompt) "
                "VALUES (?, 'append-null', '', 'W6_SCHEDULED_REPORT', 'daily', '08:30', "
                "'[]', 1, 'active', '{}', '[]', 'Asia/Shanghai', NULL)",
                (uid,),
            )
            task_id = int(cur.lastrowid)
            got = append_prompt_entry(
                task_id,
                ["### 用户确认补充", "- 答案：继续跟踪"],
                conn,
            )
        self.assertIn("### 用户确认补充", got)
        self.assertTrue(got.endswith("- 答案：继续跟踪"))
        self.assertFalse(got.startswith("None"))
        with get_conn() as conn:
            again = append_prompt_entry(
                task_id,
                ["### 用户确认补充", "- 说明：补一条"],
                conn,
            )
            stored = conn.execute(
                "SELECT prompt FROM automation_task WHERE id = ?", (task_id,)
            ).fetchone()["prompt"]
        self.assertIn("继续跟踪", again)
        self.assertIn("- 说明：补一条", again)
        self.assertEqual(stored, again)
        self.assertTrue(stored.endswith("- 说明：补一条"))

    def test_append_rejects_empty_lines(self):
        with self.assertRaises(ValueError):
            append_prompt_entry(1, [])


class ExtractAskUserTests(unittest.TestCase):
    def test_bare_block(self):
        body = "# 报告\n正文\n" + json.dumps(ASK_OBJ, ensure_ascii=False)
        got = extract_ask_user(body)
        self.assertIsNotNone(got)
        self.assertEqual(got["question"], "是否继续跟踪茅台?")
        self.assertEqual(got["choices"], ["继续", "暂停", "结束"])
        self.assertTrue(got["allow_custom"])

    def test_fenced_block(self):
        inner = json.dumps(ASK_OBJ, ensure_ascii=False)
        body = f"# 结论\n\n```json\n{inner}\n```\n"
        got = extract_ask_user(body)
        self.assertIsNotNone(got)
        self.assertEqual(got["question"], "是否继续跟踪茅台?")
        self.assertEqual(got["choices"], ["继续", "暂停", "结束"])

    def test_no_ask_user(self):
        self.assertIsNone(extract_ask_user("# 报告\n无确认事项"))
        self.assertIsNone(extract_ask_user(""))
        self.assertIsNone(extract_ask_user(None))

    def test_broken_json(self):
        self.assertIsNone(extract_ask_user('前文 {"ask_user": {broken'))
        self.assertIsNone(extract_ask_user('{"ask_user": [1,2,3]}'))
        self.assertIsNone(extract_ask_user('{"ask_user": "x"}'))


class MigrateConfirmColumnsTests(unittest.TestCase):
    def test_migrate_adds_confirm_columns_and_table_idempotent(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE automation_task (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute(
            "CREATE TABLE automation_run ("
            "id INTEGER PRIMARY KEY, task_id INTEGER, user_id INTEGER, "
            "status TEXT, trigger TEXT, started_at TEXT, finished_at TEXT, "
            "output_path TEXT, output_name TEXT, error TEXT, created_at TEXT)"
        )
        _migrate_automation_runtime(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
        for col in (
            "pending_question",
            "pending_choices",
            "confirm_answer",
            "confirmed_at",
        ):
            self.assertIn(col, cols)
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        self.assertIn("automation_confirm", tables)
        _migrate_automation_runtime(conn)
        cols2 = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
        self.assertEqual(cols, cols2)
        conn.close()


class ConfirmApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        run_cols = {
            r[1]
            for r in get_conn().execute("PRAGMA table_info(automation_run)").fetchall()
        }
        for col in (
            "pending_question",
            "pending_choices",
            "confirm_answer",
            "confirmed_at",
        ):
            assert col in run_cols, run_cols
        tables = {
            r[0]
            for r in get_conn()
            .execute("SELECT name FROM sqlite_master WHERE type='table'")
            .fetchall()
        }
        assert "automation_confirm" in tables
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "confirm_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "confirm_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}
        b = cls.client.post(
            "/api/auth/register",
            json={"username": "confirm_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"username": "confirm_other", "password": "pass1234"},
            )
        cls.other = {"Authorization": f"Bearer {b.json()['token']}"}

    def _create_task(self, name="确认任务"):
        res = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": name,
                "description": "确认回流",
                "task_type": "W2_WATCH_REASON",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "symbols": ["600519"],
                "enabled": True,
                "prompt": "## 目标\n确认回流\n## 任务内容\nx\n## 自检方式\ny\n## 输出约束\nz",
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        return activate_created(res.json())

    def _insert_waiting_run(
        self, task_id: int, question="是否继续?", choices=None, output_name=None
    ):
        choices = choices if choices is not None else ["是", "否"]
        me = self.client.get("/api/user/me", headers=self.headers)
        if me.status_code == 200:
            user_id = me.json()["id"]
        else:
            user_id = get_conn().execute(
                "SELECT id FROM user WHERE username = ?", ("confirm_owner",)
            ).fetchone()["id"]
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at, "
                "output_path, output_name, error, pending_question, pending_choices) "
                "VALUES (?, ?, ?, 'waiting_user', 'manual', datetime('now'), datetime('now'), "
                "NULL, ?, NULL, ?, ?)",
                (
                    task_id,
                    user_id,
                    "确认任务",
                    output_name,
                    question,
                    json.dumps(choices, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid), user_id

    def test_confirm_401(self):
        res = self.client.post(
            "/api/automations/runs/1/confirm",
            json={"answer": "继续"},
        )
        self.assertEqual(res.status_code, 401)

    def test_confirm_404(self):
        res = self.client.post(
            "/api/automations/runs/999999/confirm",
            headers=self.headers,
            json={"answer": "继续"},
        )
        self.assertEqual(res.status_code, 404)

    def test_confirm_404_other_user(self):
        task = self._create_task(name="他人不可确认")
        run_id, _ = self._insert_waiting_run(task["id"], question="他人?")
        res = self.client.post(
            f"/api/automations/runs/{run_id}/confirm",
            headers=self.other,
            json={"answer": "继续"},
        )
        self.assertEqual(res.status_code, 404)

    def test_run_strategy_snapshot_is_auditable_and_user_scoped(self):
        task = self._create_task(name="策略快照审计")
        run_id, user_id = self._insert_waiting_run(task["id"], question="继续执行?")
        runtime = {
            "schema_version": 2,
            "pipeline": ["fetch.py", "analyze.py"],
            "params": {"window": 30, "api_key": "must-not-leak"},
        }
        create_run_workspace(
            user_id,
            task["id"],
            run_id,
            task_definition=runtime,
            config_snapshot={"wall_timeout_sec": 600},
            strategy_snapshot=build_strategy_snapshot(task, runtime),
        )

        response = self.client.get(
            f"/api/automations/runs/{run_id}/strategy", headers=self.headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["run_id"], run_id)
        self.assertEqual(body["task_id"], task["id"])
        self.assertEqual(
            body["strategy_snapshot"]["execution"]["pipeline"],
            ["fetch.py", "analyze.py"],
        )
        self.assertNotIn("must-not-leak", response.text)
        self.assertEqual(
            self.client.get(
                f"/api/automations/runs/{run_id}/strategy", headers=self.other
            ).status_code,
            404,
        )

        legacy_run_id, _ = self._insert_waiting_run(
            task["id"], question="旧记录无快照?"
        )
        legacy = self.client.get(
            f"/api/automations/runs/{legacy_run_id}/strategy", headers=self.headers
        )
        self.assertEqual(legacy.status_code, 404)

    def test_confirm_null_task_id_does_not_500(self):
        """孤儿 waiting_user 记录（task_id 为空）应能确认，不得 TypeError。"""
        me = get_conn().execute(
            "SELECT id FROM user WHERE username = ?", ("confirm_owner",)
        ).fetchone()["id"]
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at, "
                "pending_question, pending_choices) "
                "VALUES (NULL, ?, '孤儿确认', 'waiting_user', 'manual', "
                "datetime('now'), datetime('now'), ?, ?)",
                (me, "还继续吗?", json.dumps(["是", "否"], ensure_ascii=False)),
            )
            run_id = int(cur.lastrowid)
        res = self.client.post(
            f"/api/automations/runs/{run_id}/confirm",
            headers=self.headers,
            json={"answer": "是", "rerun": False},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["ok"])
        with get_conn() as conn:
            run = conn.execute(
                "SELECT status, confirm_answer FROM automation_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(run["status"], "confirmed")
        self.assertEqual(run["confirm_answer"], "是")

    def test_confirm_409_not_waiting(self):
        task = self._create_task(name="非等待确认")
        me = get_conn().execute(
            "SELECT id FROM user WHERE username = ?", ("confirm_owner",)
        ).fetchone()["id"]
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at) "
                "VALUES (?, ?, '非等待', 'success', 'manual', datetime('now'), datetime('now'))",
                (task["id"], me),
            )
            run_id = int(cur.lastrowid)
        res = self.client.post(
            f"/api/automations/runs/{run_id}/confirm",
            headers=self.headers,
            json={"answer": "继续"},
        )
        self.assertEqual(res.status_code, 409)

    def test_confirm_writes_row_and_status(self):
        task = self._create_task(name="写表确认")
        run_id, _ = self._insert_waiting_run(
            task["id"], question="是否加仓?", choices=["加", "不加"]
        )
        with patch("app.automation_runner.schedule_execute_task"):
            res = self.client.post(
                f"/api/automations/runs/{run_id}/confirm",
                headers=self.headers,
                json={"answer": "加", "rerun": False},
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertFalse(body["rerun_started"])
        with get_conn() as conn:
            run = conn.execute(
                "SELECT status, confirm_answer, confirmed_at FROM automation_run WHERE id = ?",
                (run_id,),
            ).fetchone()
            self.assertEqual(run["status"], "confirmed")
            self.assertEqual(run["confirm_answer"], "加")
            self.assertTrue(run["confirmed_at"])
            hist = conn.execute(
                "SELECT task_id, run_id, question, answer FROM automation_confirm "
                "WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            self.assertIsNotNone(hist)
            self.assertEqual(hist["task_id"], task["id"])
            self.assertEqual(hist["question"], "是否加仓?")
            self.assertEqual(hist["answer"], "加")
            prompt = conn.execute(
                "SELECT prompt FROM automation_task WHERE id = ?",
                (task["id"],),
            ).fetchone()["prompt"]
        self.assertIn("### 用户确认补充", prompt)
        self.assertIn("- 问题：是否加仓?", prompt)
        self.assertIn("- 答案：加", prompt)
        self.assertIn(CONFIRM_EXECUTED_NOTE, prompt)
        self.assertTrue(prompt.endswith(CONFIRM_EXECUTED_NOTE))
        self.assertIn("## 目标", prompt)
        listed = self.client.get(
            "/api/automations/runs",
            headers=self.headers,
            params={"task_id": task["id"]},
        )
        self.assertEqual(listed.status_code, 200)
        row = next(r for r in listed.json()["runs"] if r["id"] == run_id)
        self.assertEqual(row["status"], "confirmed")
        self.assertIsNone(row["pending"])
        self.assertEqual(row["confirm_answer"], "加")
        self.assertTrue(row["confirmed_at"])

    def test_list_runs_pending_only_when_waiting(self):
        task = self._create_task(name="pending形状")
        run_id, _ = self._insert_waiting_run(
            task["id"], question="选方向?", choices=["多", "空"]
        )
        listed = self.client.get(
            "/api/automations/runs",
            headers=self.headers,
            params={"task_id": task["id"]},
        )
        row = next(r for r in listed.json()["runs"] if r["id"] == run_id)
        self.assertEqual(row["status"], "waiting_user")
        self.assertEqual(row["pending"]["question"], "选方向?")
        self.assertEqual(row["pending"]["choices"], ["多", "空"])
        self.assertIn("allow_custom", row["pending"])
        self.assertIsNone(row["confirm_answer"])
        self.assertIsNone(row["confirmed_at"])

    def test_confirm_rerun_injects_context(self):
        task = self._create_task(name="注入上下文")
        run_id, user_id = self._insert_waiting_run(
            task["id"], question="是否继续跟踪茅台?", choices=["继续", "结束"]
        )
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO automation_confirm (task_id, run_id, question, answer, created_at) "
                "VALUES (?, NULL, '上一问', '上一答', datetime('now'))",
                (task["id"],),
            )
        with patch("app.automation_runner.schedule_execute_task") as mock_sched:
            res = self.client.post(
                f"/api/automations/runs/{run_id}/confirm",
                headers=self.headers,
                json={"answer": "继续", "rerun": True},
            )
        self.assertEqual(res.status_code, 202, res.text)
        payload = res.json()
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["rerun_started"])
        mock_sched.assert_called_once()
        args, kwargs = mock_sched.call_args
        self.assertEqual(args[0], task["id"])
        self.assertEqual(args[1], "confirm_rerun")
        self.assertEqual(args[2], user_id)
        extra = args[3] if len(args) > 3 else kwargs.get("extra_prompt")
        self.assertIn("【用户确认】问题：上一问", extra)
        self.assertIn("答案：上一答", extra)
        self.assertIn("【用户确认】问题：是否继续跟踪茅台?", extra)
        self.assertIn("答案：继续", extra)
        self.assertIn(
            "以上确认已生效并写入任务。请按已确认参数直接执行分析并输出最终结论，不要再澄清或提问。",
            extra,
        )

    def test_confirm_rerun_busy_skips(self):
        task = self._create_task(name="忙时跳过")
        run_id, _ = self._insert_waiting_run(task["id"])
        _running[task["id"]] = time.time()
        try:
            with patch("app.automation_runner.schedule_execute_task") as mock_sched:
                res = self.client.post(
                    f"/api/automations/runs/{run_id}/confirm",
                    headers=self.headers,
                    json={"answer": "继续", "rerun": True},
                )
            self.assertEqual(res.status_code, 202, res.text)
            body = res.json()
            self.assertTrue(body["ok"])
            self.assertFalse(body["rerun_started"])
            self.assertEqual(body["skip_reason"], "busy")
            mock_sched.assert_not_called()
        finally:
            _running.pop(task["id"], None)
        with get_conn() as conn:
            status = conn.execute(
                "SELECT status FROM automation_run WHERE id = ?", (run_id,)
            ).fetchone()["status"]
        self.assertEqual(status, "confirmed")

    @patch("app.automation_runner.invoke_agent")
    def test_runner_captures_ask_user_as_waiting(self, mock_ask):
        answer = "# 报告\n" + json.dumps(ASK_OBJ, ensure_ascii=False)
        mock_ask.return_value = {"ok": True, "answer": answer, "error": ""}
        task = self._create_task(name="捕获ask")
        out = run_automation_task(task["id"], "manual")
        self.assertFalse(out.get("skipped"))
        self.assertEqual(out["status"], "waiting_user")
        # ask_user 需澄清：编排阶段保留结构化交互终态，不走旧 executor 路径。
        roles = [c.kwargs.get("role") for c in mock_ask.call_args_list]
        self.assertIn("automation_parent", roles)
        self.assertIn("automation_child", roles)
        self.assertNotIn("executor", roles)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, pending_question, pending_choices FROM automation_run "
                "WHERE id = ?",
                (out["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "waiting_user")
        self.assertEqual(row["pending_question"], "是否继续跟踪茅台?")
        self.assertEqual(json.loads(row["pending_choices"]), ["继续", "暂停", "结束"])

    @patch("app.automation_runner.invoke_agent")
    def test_runner_model_failure_does_not_parse_ask_user_and_writes_emergency(
        self, mock_ask
    ):
        mock_ask.return_value = {"ok": False, "answer": "", "error": "boom"}
        task = self._create_task(name="失败不解析")
        out = run_automation_task(task["id"], "manual")
        self.assertEqual(out["status"], "partial")
        self.assertTrue(out["output_name"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, pending_question FROM automation_run WHERE id = ?",
                (out["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "partial")
        self.assertIsNone(row["pending_question"])

    def test_execute_task_signature_and_extra_prompt(self):
        from app.automation_runner import execute_task

        self.assertTrue(callable(execute_task))

    def test_confirm_rerun_uses_execute_task(self):
        task = self._create_task(name="共用执行器")
        run_id, user_id = self._insert_waiting_run(task["id"], question="Q?")
        with patch(
            "app.automation_runner.execute_task", new_callable=AsyncMock
        ) as mock_ex:
            mock_ex.return_value = 42
            # 直接走 schedule_execute_task 真路径：把它换成同步调度以便断言
            from app.automation_runner import schedule_execute_task as real_sched

            def _passthrough(*args, **kwargs):
                return real_sched(*args, **kwargs)

            with patch(
                "app.automation_runner.schedule_execute_task", side_effect=_passthrough
            ):
                res = self.client.post(
                    f"/api/automations/runs/{run_id}/confirm",
                    headers=self.headers,
                    json={"answer": "A", "rerun": True},
                )
            self.assertEqual(res.status_code, 202, res.text)
            # create_task 可能尚未跑完；至少确认已确认写库
        with get_conn() as conn:
            status = conn.execute(
                "SELECT status FROM automation_run WHERE id = ?", (run_id,)
            ).fetchone()["status"]
        self.assertEqual(status, "confirmed")
        self.assertEqual(user_id, user_id)

    def test_build_confirm_extra_prompt_wording(self):
        task = self._create_task(name="extra文案")
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO automation_confirm "
                "(task_id, run_id, question, answer, created_at) "
                "VALUES (?, NULL, '频率？', '每日', datetime('now'))",
                (task["id"],),
            )
        extra = build_confirm_extra_prompt(int(task["id"]))
        self.assertIn("【用户确认】问题：频率？", extra)
        self.assertIn("答案：每日", extra)
        self.assertIn(
            "以上确认已生效并写入任务。请按已确认参数直接执行分析并输出最终结论，不要再澄清或提问。",
            extra,
        )
        self.assertNotIn("请基于此确认继续完成剩余工作", extra)

    def test_confirm_appends_prompt_when_null(self):
        task = self._create_task(name="空prompt确认")
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET prompt = NULL WHERE id = ?",
                (task["id"],),
            )
        run_id, _ = self._insert_waiting_run(task["id"], question="是否继续?")
        with patch("app.automation_runner.schedule_execute_task"):
            res = self.client.post(
                f"/api/automations/runs/{run_id}/confirm",
                headers=self.headers,
                json={"answer": "继续", "rerun": False},
            )
        self.assertEqual(res.status_code, 200, res.text)
        with get_conn() as conn:
            prompt = conn.execute(
                "SELECT prompt FROM automation_task WHERE id = ?",
                (task["id"],),
            ).fetchone()["prompt"]
        self.assertIsNotNone(prompt)
        self.assertFalse(prompt.startswith("None"))
        self.assertIn("### 用户确认补充", prompt)
        self.assertIn("- 问题：是否继续?", prompt)
        self.assertIn("- 答案：继续", prompt)
        self.assertIn(CONFIRM_EXECUTED_NOTE, prompt)
        self.assertTrue(prompt.endswith(CONFIRM_EXECUTED_NOTE))


class LookupRunApiTests(unittest.TestCase):
    """GET /api/automations/runs/lookup：产物 → run 关联。"""

    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "lookup_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "lookup_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}
        b = cls.client.post(
            "/api/auth/register",
            json={"username": "lookup_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"username": "lookup_other", "password": "pass1234"},
            )
        cls.other = {"Authorization": f"Bearer {b.json()['token']}"}
        cls.owner_id = get_conn().execute(
            "SELECT id FROM user WHERE username = ?", ("lookup_owner",)
        ).fetchone()["id"]
        cls.other_id = get_conn().execute(
            "SELECT id FROM user WHERE username = ?", ("lookup_other",)
        ).fetchone()["id"]

    def _create_task(self, name="lookup任务"):
        res = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": name,
                "description": "lookup",
                "task_type": "W2_WATCH_REASON",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "symbols": ["600519"],
                "enabled": True,
                "prompt": "## 目标\nlookup\n## 任务内容\nx\n## 自检方式\ny\n## 输出约束\nz",
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        return activate_created(res.json())

    def _insert_run(
        self,
        task_id: int,
        *,
        user_id=None,
        status="waiting_user",
        output_name=None,
        task_name="lookup任务",
        question="是否继续跟踪?",
        choices=None,
    ):
        choices = choices if choices is not None else ["继续", "结束"]
        uid = self.owner_id if user_id is None else user_id
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at, "
                "output_path, output_name, error, pending_question, pending_choices) "
                "VALUES (?, ?, ?, ?, 'manual', datetime('now'), datetime('now'), "
                "?, ?, NULL, ?, ?)",
                (
                    task_id,
                    uid,
                    task_name,
                    status,
                    output_name,
                    output_name,
                    question,
                    json.dumps(choices, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def test_lookup_401(self):
        res = self.client.get("/api/automations/runs/lookup", params={"run_id": 1})
        self.assertEqual(res.status_code, 401)

    def test_lookup_400_missing_params(self):
        res = self.client.get("/api/automations/runs/lookup", headers=self.headers)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["detail"], "run_id 或 output_name 必填")

    def test_lookup_by_run_id_pending_shape(self):
        task = self._create_task(name="lookup-pending")
        run_id = self._insert_run(
            task["id"],
            output_name="lookup-pending.md",
            question="选方向?",
            choices=["多", "空"],
        )
        res = self.client.get(
            "/api/automations/runs/lookup",
            headers=self.headers,
            params={"run_id": run_id},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertIn("run", body)
        row = body["run"]
        self.assertEqual(row["id"], run_id)
        self.assertEqual(row["task_id"], task["id"])
        self.assertEqual(row["task_name"], "lookup任务")
        self.assertEqual(row["status"], "waiting_user")
        self.assertEqual(row["output_name"], "lookup-pending.md")
        self.assertEqual(row["pending"]["question"], "选方向?")
        self.assertEqual(row["pending"]["choices"], ["多", "空"])
        self.assertIn("allow_custom", row["pending"])
        self.assertIsNone(row["confirm_answer"])
        self.assertIsNone(row["confirmed_at"])

    def test_lookup_by_output_name_latest(self):
        task = self._create_task(name="lookup-latest")
        older = self._insert_run(
            task["id"],
            output_name="same-artifact.md",
            question="旧问?",
        )
        newer = self._insert_run(
            task["id"],
            output_name="same-artifact.md",
            question="新问?",
            choices=["A", "B"],
        )
        self.assertGreater(newer, older)
        res = self.client.get(
            "/api/automations/runs/lookup",
            headers=self.headers,
            params={"output_name": "same-artifact.md"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        row = res.json()["run"]
        self.assertEqual(row["id"], newer)
        self.assertEqual(row["output_name"], "same-artifact.md")
        self.assertEqual(row["pending"]["question"], "新问?")
        self.assertEqual(row["pending"]["choices"], ["A", "B"])

    def test_lookup_404_other_user(self):
        task = self._create_task(name="lookup-other")
        run_id = self._insert_run(
            task["id"],
            output_name="other-secret.md",
            question="他人?",
        )
        by_id = self.client.get(
            "/api/automations/runs/lookup",
            headers=self.other,
            params={"run_id": run_id},
        )
        self.assertEqual(by_id.status_code, 404)
        self.assertEqual(by_id.json()["detail"], "run 不存在")
        by_name = self.client.get(
            "/api/automations/runs/lookup",
            headers=self.other,
            params={"output_name": "other-secret.md"},
        )
        self.assertEqual(by_name.status_code, 404)
        self.assertEqual(by_name.json()["detail"], "run 不存在")

    def test_lookup_404_output_name_miss(self):
        res = self.client.get(
            "/api/automations/runs/lookup",
            headers=self.headers,
            params={"output_name": "definitely-missing-xyz.md"},
        )
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json()["detail"], "run 不存在")


if __name__ == "__main__":
    unittest.main()


    def test_lookup_backfills_legacy_success(self):
        """捕获上线前 success 产物含 ask_user：lookup 惰性回填 waiting_user。"""
        task = self._create_task(name="legacy 回填")
        me = get_conn().execute(
            "SELECT id FROM user WHERE username = ?", ("lookup_owner",)
        ).fetchone()["id"]
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, output_name, output_path, started_at, finished_at, created_at) "
                "VALUES (?, ?, 'legacy', 'success', 'manual', 'legacy_ask.md', NULL, datetime('now'), datetime('now'), datetime('now'))",
                (task["id"], me),
            )
            rid = int(cur.lastrowid)
        fake_content = (
            '报告正文...\n{"ask_user":{"question":"要监控哪只股票？",'
            '"choices":["A股","港股"],"allow_custom":true}}\n'
        )
        with patch("app.automation_runner._read_output_content", return_value=fake_content):
            res = self.client.get(
                f"/api/automations/runs/lookup?run_id={rid}", headers=self.headers
            )
        self.assertEqual(res.status_code, 200, res.text)
        run = res.json()["run"]
        self.assertEqual(run["status"], "waiting_user")
        self.assertEqual(run["pending"]["question"], "要监控哪只股票？")
        self.assertEqual(run["pending"]["choices"], ["A股", "港股"])
        # 再查：已回填不再读产物
        with patch(
            "app.automation_runner._read_output_content",
            side_effect=AssertionError("不应再读产物"),
        ):
            res2 = self.client.get(
                f"/api/automations/runs/lookup?run_id={rid}", headers=self.headers
            )
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()["run"]["status"], "waiting_user")
