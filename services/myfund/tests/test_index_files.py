"""数据索引管理员 API 契约测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
_prev_agim = os.environ.get("MYFUND_AGIM_ENABLED")
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_AGIM_ENABLED"] = "0"

from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from myfund_legacy.main import app


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched
    if _prev_agim is None:
        os.environ.pop("MYFUND_AGIM_ENABLED", None)
    else:
        os.environ["MYFUND_AGIM_ENABLED"] = _prev_agim


class IndexFilesApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from myfund_legacy import index_files

        init_db()
        cls.index_dir = Path(tempfile.mkdtemp(prefix="myfund-index-test-"))
        cls.index_path = cls.index_dir / index_files.INDEX_FILENAME
        cls.initial_content = "# 初始索引\n\nfin-data\n"
        cls.index_path.write_text(cls.initial_content, encoding="utf-8")
        cls.dir_patch = patch.object(index_files, "INDEX_FILES_DIR", cls.index_dir)
        cls.dir_patch.start()
        cls.client = TestClient(app)

        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "index_admin", "password": "pass1234"},
        )
        cls.assert_status(admin, 201)
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        user = cls.client.post(
            "/api/auth/register",
            json={"username": "index_user", "password": "pass1234"},
        )
        cls.assert_status(user, 201)
        cls.user_headers = {"Authorization": f"Bearer {user.json()['token']}"}
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE username = ?",
                ("index_admin",),
            )

    @classmethod
    def tearDownClass(cls):
        cls.dir_patch.stop()

    @staticmethod
    def assert_status(response, expected):
        if response.status_code != expected:
            raise AssertionError(
                f"expected {expected}, got {response.status_code}: {response.text}"
            )

    def test_01_get_returns_fixed_index_file(self):
        response = self.client.get("/api/admin/index-files", headers=self.admin_headers)
        self.assert_status(response, 200)
        self.assertEqual(
            response.json(),
            {
                "role": "index",
                "file": "FIN_DATA_INDEX.md",
                "exists": True,
                "content": self.initial_content,
            },
        )

    def test_02_put_writes_utf8_content(self):
        updated_content = "# 更新后的数据索引\n\n基金净值与行业映射\n"
        response = self.client.put(
            "/api/admin/index-files",
            headers=self.admin_headers,
            json={"content": updated_content},
        )
        self.assert_status(response, 200)
        self.assertEqual(response.json()["content"], updated_content)
        self.assertEqual(self.index_path.read_text(encoding="utf-8"), updated_content)

    def test_03_admin_guard_and_missing_file(self):
        denied = self.client.get("/api/admin/index-files", headers=self.user_headers)
        self.assert_status(denied, 403)

        self.index_path.unlink()
        missing = self.client.get("/api/admin/index-files", headers=self.admin_headers)
        self.assert_status(missing, 200)
        self.assertFalse(missing.json()["exists"])
        self.assertIsNone(missing.json()["content"])
