# -*- coding: utf-8 -*-
"""任务脚本包只读浏览：tree / file + 归属 / 穿越 / 白名单 / 超限。"""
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
_tasks = tempfile.mkdtemp(prefix="myfund-pkg-")
_prev_db = os.environ.get("DB_PATH")
_prev_tasks = os.environ.get("MYFUND_TASKS_ROOT")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_TASKS_ROOT"] = _tasks
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_TASKS_ROOT"] = _tasks
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_tasks is None:
        os.environ.pop("MYFUND_TASKS_ROOT", None)
    else:
        os.environ["MYFUND_TASKS_ROOT"] = _prev_tasks
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from fastapi.testclient import TestClient  # noqa: E402

from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.tests import activate_created, post_automation_ready  # noqa: E402


def _payload(name="包浏览"):
    return {
        "name": name,
        "description": "package view",
        "task_type": "W6_SCHEDULED_REPORT",
        "schedule_type": "daily",
        "schedule_value": "08:30",
        "symbols": ["600519"],
        "enabled": True,
    }


class PackageViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "pkg_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "pkg_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}
        b = cls.client.post(
            "/api/auth/register",
            json={"username": "pkg_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"username": "pkg_other", "password": "pass1234"},
            )
        cls.other = {"Authorization": f"Bearer {b.json()['token']}"}
        cls.tasks_root = Path(_tasks)

    def _create_task(self, name="包浏览", activate=True):
        res = post_automation_ready(self.client, self.headers, _payload(name))
        self.assertIn(res.status_code, (200, 201), res.text)
        data = res.json()
        if activate:
            activate_created(data)
        return data["id"]

    def _write(self, task_id: int, rel: str, content, binary=False):
        dest = self.tasks_root / str(task_id) / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if binary or isinstance(content, (bytes, bytearray)):
            dest.write_bytes(bytes(content))
        else:
            dest.write_text(content, encoding="utf-8")
        return dest

    def test_tree_normal_sorted_skips_pycache(self):
        tid = self._create_task("tree-ok")
        self._write(tid, "README.md", "# hi\n")
        self._write(tid, "scripts/fetch_quote.py", "print(1)\n")
        self._write(tid, "task.json", '{"id": 1}\n')
        self._write(tid, "scripts/__pycache__/x.pyc", b"\x00pyc")
        self._write(tid, "scripts/foo.pyc", b"\x00pyc")
        self._write(tid, "__pycache__/mod.pyc", b"\x00")

        res = self.client.get(
            f"/api/automations/{tid}/package/tree", headers=self.headers
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["exists"])
        paths = [f["path"] for f in body["files"]]
        self.assertEqual(paths, sorted(paths))
        self.assertEqual(
            paths, ["README.md", "scripts/fetch_quote.py", "task.json"]
        )
        for item in body["files"]:
            self.assertEqual(item["type"], "file")
            self.assertIn("size", item)
            self.assertGreater(item["size"], 0)
        self.assertFalse(any("__pycache__" in p for p in paths))
        self.assertFalse(any(p.endswith(".pyc") for p in paths))

    def test_tree_skips_symlinks_to_files_and_directories(self):
        tid = self._create_task("tree-symlink")
        root = self.tasks_root / str(tid)
        root.mkdir(parents=True, exist_ok=True)
        outside = self.tasks_root / "outside-secret"
        outside.mkdir(parents=True, exist_ok=True)
        (outside / "secret.txt").write_text("secret", encoding="utf-8")
        try:
            (root / "linked-file.txt").symlink_to(outside / "secret.txt")
            (root / "linked-dir").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")

        response = self.client.get(
            f"/api/automations/{tid}/package/tree", headers=self.headers
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["files"], [])

    def test_tree_missing_package(self):
        tid = self._create_task("tree-none")
        res = self.client.get(
            f"/api/automations/{tid}/package/tree", headers=self.headers
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json(), {"exists": False, "files": []})

    def test_tree_building_not_409(self):
        tid = self._create_task("tree-building", activate=False)
        self._write(tid, "task.json", "{}\n")
        res = self.client.get(
            f"/api/automations/{tid}/package/tree", headers=self.headers
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["exists"])

    def test_file_normal_content(self):
        tid = self._create_task("file-ok")
        text = "def fetch():\n    return 1\n"
        self._write(tid, "scripts/fetch_quote.py", text)
        res = self.client.get(
            f"/api/automations/{tid}/package/file",
            headers=self.headers,
            params={"path": "scripts/fetch_quote.py"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["content"], text)
        self.assertEqual(body["size"], len(text.encode("utf-8")))
        self.assertFalse(body["binary"])

    def test_file_traversal_dotdot(self):
        tid = self._create_task("file-trav")
        self._write(tid, "scripts/ok.py", "x=1\n")
        leak = self.tasks_root.parent / "secret_leak.txt"
        leak.write_text("LEAK", encoding="utf-8")
        for bad in (
            "../secret_leak.txt",
            "scripts/../../secret_leak.txt",
            "scripts/../../../secret_leak.txt",
        ):
            res = self.client.get(
                f"/api/automations/{tid}/package/file",
                headers=self.headers,
                params={"path": bad},
            )
            self.assertEqual(res.status_code, 400, f"{bad} -> {res.text}")
            self.assertIn("detail", res.json())

    def test_file_absolute_path(self):
        tid = self._create_task("file-abs")
        self._write(tid, "task.json", "{}\n")
        res = self.client.get(
            f"/api/automations/{tid}/package/file",
            headers=self.headers,
            params={"path": "/etc/passwd"},
        )
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("detail", res.json())

    def test_other_user_task_404(self):
        tid = self._create_task("file-other")
        self._write(tid, "README.md", "secret\n")
        tree = self.client.get(
            f"/api/automations/{tid}/package/tree", headers=self.other
        )
        self.assertEqual(tree.status_code, 404, tree.text)
        got = self.client.get(
            f"/api/automations/{tid}/package/file",
            headers=self.other,
            params={"path": "README.md"},
        )
        self.assertEqual(got.status_code, 404, got.text)

    def test_file_binary_415(self):
        tid = self._create_task("file-bin")
        self._write(tid, "scripts/blob.py", b"ok\x00nope", binary=True)
        res = self.client.get(
            f"/api/automations/{tid}/package/file",
            headers=self.headers,
            params={"path": "scripts/blob.py"},
        )
        self.assertEqual(res.status_code, 415, res.text)
        self.assertIn("detail", res.json())

    def test_file_oversize_400(self):
        tid = self._create_task("file-big")
        self._write(tid, "notes.txt", "x" * (256 * 1024 + 1))
        res = self.client.get(
            f"/api/automations/{tid}/package/file",
            headers=self.headers,
            params={"path": "notes.txt"},
        )
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("detail", res.json())

    def test_file_unknown_ext_415(self):
        tid = self._create_task("file-ext")
        self._write(tid, "scripts/run.sh", "echo hi\n")
        res = self.client.get(
            f"/api/automations/{tid}/package/file",
            headers=self.headers,
            params={"path": "scripts/run.sh"},
        )
        self.assertEqual(res.status_code, 415, res.text)
        self.assertIn("detail", res.json())

    def test_file_missing_package_404(self):
        tid = self._create_task("file-nopkg")
        res = self.client.get(
            f"/api/automations/{tid}/package/file",
            headers=self.headers,
            params={"path": "task.json"},
        )
        self.assertEqual(res.status_code, 404, res.text)

    def test_file_empty_path_404(self):
        tid = self._create_task("file-empty")
        self._write(tid, "task.json", "{}\n")
        res = self.client.get(
            f"/api/automations/{tid}/package/file",
            headers=self.headers,
            params={"path": ""},
        )
        self.assertEqual(res.status_code, 404, res.text)

    def test_file_not_found_404(self):
        tid = self._create_task("file-miss")
        self._write(tid, "task.json", "{}\n")
        res = self.client.get(
            f"/api/automations/{tid}/package/file",
            headers=self.headers,
            params={"path": "scripts/missing.py"},
        )
        self.assertEqual(res.status_code, 404, res.text)
