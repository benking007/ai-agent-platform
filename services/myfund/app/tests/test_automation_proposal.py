# -*- coding: utf-8 -*-
"""proposal 捕获 / lookup 回填 / proposal API。"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-proposal-art-")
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

from app.automation_runner import extract_ask_user, extract_proposal, run_automation_task  # noqa: E402
from app.db import _migrate_automation_runtime, get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.tests import activate_created, post_automation_ready  # noqa: E402


class _Proc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _ok_json(answer: str) -> str:
    return json.dumps({"ok": True, "answer": answer, "tookMs": 12}, ensure_ascii=False)


PROP_OBJ = {
    "proposal": {
        "name": "盯住AAPL至苹果新品发布会",
        "task_type": "W1_WATCH_TIME",
        "schedule_type": "daily",
        "schedule_value": "04:30",
        "description": "盯住 Apple 至新品发布会",
        "symbols": ["AAPL"],
        "timezone": "Asia/Shanghai",
    }
}

ASK_OBJ = {
    "ask_user": {
        "question": "是否继续跟踪?",
        "choices": ["继续", "结束"],
        "allow_custom": True,
    }
}


class ExtractProposalTests(unittest.TestCase):
    def test_bare_block(self):
        body = "# 报告\n正文\n" + json.dumps(PROP_OBJ, ensure_ascii=False)
        got = extract_proposal(body)
        self.assertIsNotNone(got)
        self.assertEqual(got["name"], "盯住AAPL至苹果新品发布会")
        self.assertEqual(got["task_type"], "W1_WATCH_TIME")
        self.assertEqual(got["symbols"], ["AAPL"])

    def test_fenced_block(self):
        inner = json.dumps(PROP_OBJ, ensure_ascii=False)
        body = f"# 结论\n\n```json\n{inner}\n```\n"
        got = extract_proposal(body)
        self.assertIsNotNone(got)
        self.assertEqual(got["schedule_value"], "04:30")

    def test_no_proposal(self):
        self.assertIsNone(extract_proposal("# 报告\n无提案"))
        self.assertIsNone(extract_proposal(""))
        self.assertIsNone(extract_proposal(None))

    def test_broken_json(self):
        self.assertIsNone(extract_proposal('前文 {"proposal": {broken'))
        self.assertIsNone(extract_proposal('{"proposal": [1,2,3]}'))
        self.assertIsNone(extract_proposal('{"proposal": "x"}'))


class MigrateProposalColumnsTests(unittest.TestCase):
    def test_migrate_adds_proposal_columns_and_waiting_proposal(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE automation_task (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute(
            "CREATE TABLE automation_run ("
            "id INTEGER PRIMARY KEY, task_id INTEGER, user_id INTEGER, "
            "status TEXT NOT NULL CHECK (status IN "
            "('success', 'failed', 'running', 'waiting_user', 'confirmed')), "
            "trigger TEXT, started_at TEXT, finished_at TEXT, "
            "output_path TEXT, output_name TEXT, error TEXT, created_at TEXT)"
        )
        _migrate_automation_runtime(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
        self.assertIn("pending_proposal", cols)
        self.assertIn("proposal_status", cols)
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='automation_run'"
        ).fetchone()[0]
        self.assertIn("waiting_proposal", sql)
        conn.execute(
            "INSERT INTO automation_run (status, trigger) VALUES ('waiting_proposal', 'manual')"
        )
        conn.execute(
            "INSERT INTO automation_run (status, trigger) VALUES ('partial', 'manual')"
        )
        _migrate_automation_runtime(conn)
        cols2 = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
        self.assertEqual(cols, cols2)
        conn.close()


class ProposalApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "prop_run_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "prop_run_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}
        b = cls.client.post(
            "/api/auth/register",
            json={"username": "prop_run_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"username": "prop_run_other", "password": "pass1234"},
            )
        cls.other = {"Authorization": f"Bearer {b.json()['token']}"}
        cls.owner_id = get_conn().execute(
            "SELECT id FROM user WHERE username = ?", ("prop_run_owner",)
        ).fetchone()["id"]

    def _create_task(self, name="提案任务", **extra):
        payload = {
            "name": name,
            "description": "旧描述",
            "task_type": "W2_WATCH_REASON",
            "schedule_type": "daily",
            "schedule_value": "08:30",
            "symbols": ["600519"],
            "enabled": True,
            "prompt": "## 目标\n提案回流\n## 任务内容\nx\n## 自检方式\ny\n## 输出约束\nz",
        }
        payload.update(extra)
        res = post_automation_ready(self.client, self.headers, payload)
        self.assertEqual(res.status_code, 201, res.text)
        return activate_created(res.json())

    def _insert_waiting_proposal(self, task_id, *, proposal=None, status="waiting_proposal"):
        prop = proposal if proposal is not None else PROP_OBJ["proposal"]
        raw = prop if isinstance(prop, str) else json.dumps(prop, ensure_ascii=False)
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, started_at, finished_at, "
                "output_path, output_name, error, pending_proposal) "
                "VALUES (?, ?, ?, ?, 'manual', datetime('now'), datetime('now'), "
                "NULL, NULL, NULL, ?)",
                (task_id, self.owner_id, "提案任务", status, raw),
            )
            return int(cur.lastrowid)

    def test_proposal_401(self):
        res = self.client.post(
            "/api/automations/runs/1/proposal",
            json={"action": "apply"},
        )
        self.assertEqual(res.status_code, 401)

    def test_proposal_404(self):
        res = self.client.post(
            "/api/automations/runs/999999/proposal",
            headers=self.headers,
            json={"action": "apply"},
        )
        self.assertEqual(res.status_code, 404)

    def test_proposal_404_other_user(self):
        task = self._create_task(name="他人不可批")
        run_id = self._insert_waiting_proposal(task["id"])
        res = self.client.post(
            f"/api/automations/runs/{run_id}/proposal",
            headers=self.other,
            json={"action": "apply"},
        )
        self.assertEqual(res.status_code, 404)

    def test_proposal_409_not_waiting(self):
        task = self._create_task(name="非等待提案")
        run_id = self._insert_waiting_proposal(task["id"], status="success")
        res = self.client.post(
            f"/api/automations/runs/{run_id}/proposal",
            headers=self.headers,
            json={"action": "apply"},
        )
        self.assertEqual(res.status_code, 409)

    def test_proposal_422_invalid_json(self):
        task = self._create_task(name="坏JSON提案")
        run_id = self._insert_waiting_proposal(task["id"], proposal="not-json")
        res = self.client.post(
            f"/api/automations/runs/{run_id}/proposal",
            headers=self.headers,
            json={"action": "apply"},
        )
        self.assertEqual(res.status_code, 422)

    def test_proposal_422_invalid_fields(self):
        task = self._create_task(name="坏字段提案")
        run_id = self._insert_waiting_proposal(task["id"], proposal={"foo": 1})
        res = self.client.post(
            f"/api/automations/runs/{run_id}/proposal",
            headers=self.headers,
            json={"action": "apply"},
        )
        self.assertEqual(res.status_code, 422)

    def test_apply_updates_existing_task(self):
        task = self._create_task(name="待更新任务")
        old_prompt = task["prompt"]
        run_id = self._insert_waiting_proposal(task["id"])
        res = self.client.post(
            f"/api/automations/runs/{run_id}/proposal",
            headers=self.headers,
            json={"action": "apply"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["applied"], "updated")
        self.assertEqual(body["task_id"], task["id"])
        got = self.client.get(f"/api/automations/{task['id']}", headers=self.headers)
        self.assertEqual(got.status_code, 200)
        row = got.json()
        self.assertEqual(row["name"], "盯住AAPL至苹果新品发布会")
        self.assertEqual(row["task_type"], "W1_WATCH_TIME")
        self.assertEqual(row["schedule_type"], "daily")
        self.assertEqual(row["schedule_value"], "04:30")
        self.assertEqual(row["symbols"], ["AAPL"])
        self.assertEqual(row["prompt"], old_prompt)
        with get_conn() as conn:
            run = conn.execute(
                "SELECT status, proposal_status FROM automation_run WHERE id = ?",
                (run_id,),
            ).fetchone()
            confirms = conn.execute(
                "SELECT id FROM automation_confirm WHERE run_id = ?", (run_id,)
            ).fetchall()
        self.assertEqual(run["status"], "confirmed")
        self.assertEqual(run["proposal_status"], "applied")
        self.assertEqual(len(confirms), 0)

    def test_apply_creates_when_task_missing(self):
        task = self._create_task(name="将被删除")
        run_id = self._insert_waiting_proposal(task["id"])
        deleted = self.client.delete(f"/api/automations/{task['id']}", headers=self.headers)
        self.assertEqual(deleted.status_code, 204)
        with patch("app.build_service.submit_build") as mock_submit:
            res = self.client.post(
                f"/api/automations/runs/{run_id}/proposal",
                headers=self.headers,
                json={"action": "apply"},
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["applied"], "created")
        self.assertNotEqual(body["task_id"], task["id"])
        mock_submit.assert_called_once_with(int(body["task_id"]))
        listed = self.client.get("/api/automations", headers=self.headers)
        self.assertEqual(listed.status_code, 200)
        created = next(r for r in listed.json() if r["id"] == body["task_id"])
        self.assertEqual(created["name"], "盯住AAPL至苹果新品发布会")
        self.assertEqual(created["status"], "building")
        detail = self.client.get(
            f"/api/automations/{body['task_id']}", headers=self.headers
        )
        self.assertEqual(detail.status_code, 409)

    def test_ignore_marks_status(self):
        task = self._create_task(name="忽略提案")
        before = self.client.get("/api/automations", headers=self.headers).json()
        run_id = self._insert_waiting_proposal(task["id"])
        res = self.client.post(
            f"/api/automations/runs/{run_id}/proposal",
            headers=self.headers,
            json={"action": "ignore"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json(), {"ok": True})
        after = self.client.get("/api/automations", headers=self.headers).json()
        self.assertEqual(len(after), len(before))
        listed = self.client.get(
            "/api/automations/runs",
            headers=self.headers,
            params={"task_id": task["id"]},
        )
        row = next(r for r in listed.json()["runs"] if r["id"] == run_id)
        self.assertEqual(row["status"], "confirmed")
        self.assertEqual(row["proposal_status"], "ignored")
        self.assertEqual(row["proposal"]["name"], "盯住AAPL至苹果新品发布会")
        with get_conn() as conn:
            confirms = conn.execute(
                "SELECT id FROM automation_confirm WHERE run_id = ?", (run_id,)
            ).fetchall()
        self.assertEqual(len(confirms), 0)

    def test_list_runs_returns_proposal_fields(self):
        task = self._create_task(name="列表提案字段")
        run_id = self._insert_waiting_proposal(task["id"])
        listed = self.client.get(
            "/api/automations/runs",
            headers=self.headers,
            params={"task_id": task["id"]},
        )
        row = next(r for r in listed.json()["runs"] if r["id"] == run_id)
        self.assertEqual(row["status"], "waiting_proposal")
        self.assertEqual(row["proposal"]["task_type"], "W1_WATCH_TIME")
        self.assertIsNone(row["proposal_status"])
        self.assertIn("proposal", row)
        self.assertIn("proposal_status", row)

    @patch("app.automation_runner.invoke_agent")
    def test_runner_captures_proposal_as_waiting(self, mock_ask):
        answer = "# 报告\n" + json.dumps(PROP_OBJ, ensure_ascii=False)
        mock_ask.return_value = {"ok": True, "answer": answer, "error": ""}
        task = self._create_task(name="捕获proposal")
        out = run_automation_task(task["id"], "manual")
        self.assertFalse(out.get("skipped"))
        self.assertEqual(out["status"], "waiting_proposal")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, pending_proposal, pending_question FROM automation_run "
                "WHERE id = ?",
                (out["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "waiting_proposal")
        self.assertIsNone(row["pending_question"])
        self.assertEqual(json.loads(row["pending_proposal"])["name"], "盯住AAPL至苹果新品发布会")

    @patch("app.automation_runner.invoke_agent")
    def test_runner_ask_user_wins_over_proposal(self, mock_ask):
        answer = (
            "# 报告\n"
            + json.dumps(ASK_OBJ, ensure_ascii=False)
            + "\n"
            + json.dumps(PROP_OBJ, ensure_ascii=False)
        )
        mock_ask.return_value = {"ok": True, "answer": answer, "error": ""}
        task = self._create_task(name="ask优先")
        out = run_automation_task(task["id"], "manual")
        self.assertEqual(out["status"], "waiting_user")
        self.assertIsNotNone(extract_ask_user(answer))
        self.assertIsNotNone(extract_proposal(answer))
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, pending_question, pending_proposal FROM automation_run "
                "WHERE id = ?",
                (out["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "waiting_user")
        self.assertEqual(row["pending_question"], "是否继续跟踪?")
        self.assertIsNone(row["pending_proposal"])

    def test_lookup_backfills_legacy_success_proposal(self):
        task = self._create_task(name="legacy proposal 回填")
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, task_name, status, trigger, output_name, output_path, "
                "started_at, finished_at, created_at) "
                "VALUES (?, ?, 'legacy', 'success', 'manual', 'legacy_prop.md', NULL, "
                "datetime('now'), datetime('now'), datetime('now'))",
                (task["id"], self.owner_id),
            )
            rid = int(cur.lastrowid)
        fake_content = "# 报告\n" + json.dumps(PROP_OBJ, ensure_ascii=False)
        with patch("app.automation_runner._read_output_content", return_value=fake_content):
            res = self.client.get(
                f"/api/automations/runs/lookup?run_id={rid}", headers=self.headers
            )
        self.assertEqual(res.status_code, 200, res.text)
        run = res.json()["run"]
        self.assertEqual(run["status"], "waiting_proposal")
        self.assertEqual(run["proposal"]["name"], "盯住AAPL至苹果新品发布会")
        with patch(
            "app.automation_runner._read_output_content",
            side_effect=AssertionError("不应再读产物"),
        ):
            res2 = self.client.get(
                f"/api/automations/runs/lookup?run_id={rid}", headers=self.headers
            )
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()["run"]["status"], "waiting_proposal")


if __name__ == "__main__":
    unittest.main()
