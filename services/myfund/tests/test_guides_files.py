"""分析框架指南管理 API 契约测试。"""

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

from app.asset_registry import configured_guides
from app.db import get_conn, init_db
from app.guides_files import GUIDES_DIR, resolve_guide_path
from app.main import app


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


class GuidesFilesApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import guides_files

        init_db()
        cls.guides_dir = Path(tempfile.mkdtemp(prefix="myfund-guides-test-"))
        cls.initial = {}
        for name, filename in configured_guides().items():
            content = f"# {name}\n\n核心结论：{name} 指南\n"
            cls.initial[name] = content
            dest = cls.guides_dir / filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
        cls.dir_patch = patch.object(guides_files, "GUIDES_DIR", cls.guides_dir)
        cls.dir_patch.start()
        cls.client = TestClient(app)

        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "guides_admin", "password": "pass1234"},
        )
        if admin.status_code >= 400:
            admin = cls.client.post(
                "/api/auth/login",
                json={"username": "guides_admin", "password": "pass1234"},
            )
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        user = cls.client.post(
            "/api/auth/register",
            json={"username": "guides_user", "password": "pass1234"},
        )
        if user.status_code >= 400:
            user = cls.client.post(
                "/api/auth/login",
                json={"username": "guides_user", "password": "pass1234"},
            )
        cls.user_headers = {"Authorization": f"Bearer {user.json()['token']}"}
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE username = ?",
                ("guides_admin",),
            )

    @classmethod
    def tearDownClass(cls):
        cls.dir_patch.stop()

    def test_list_and_get_are_fixed_whitelist(self):
        listed = self.client.get("/api/admin/guides-files", headers=self.admin_headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        items = listed.json()["items"]
        self.assertEqual([item["name"] for item in items], list(configured_guides()))
        self.assertTrue(all(set(item) == {"name", "file", "bytes"} for item in items))
        self.assertTrue(all(item["bytes"] > 0 for item in items))

        fetched = self.client.get(
            "/api/admin/guides-files/fund", headers=self.admin_headers
        )
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertEqual(fetched.json()["file"], "FUND_ANALYSIS_GUIDE.md")
        self.assertEqual(fetched.json()["content"], self.initial["fund"])

        invalid = self.client.get(
            "/api/admin/guides-files/../AGENTS.invest.md", headers=self.admin_headers
        )
        self.assertEqual(invalid.status_code, 404)

        nested = next(item for item in items if item["name"] == "gold_silver_analysis")
        self.assertEqual(nested["file"], "skills/gold-silver-analysis/SKILL.md")
        fetched_nested = self.client.get(
            "/api/admin/guides-files/gold_silver_analysis",
            headers=self.admin_headers,
        )
        self.assertEqual(fetched_nested.status_code, 200, fetched_nested.text)
        self.assertEqual(
            fetched_nested.json()["file"], "skills/gold-silver-analysis/SKILL.md"
        )
        self.assertEqual(
            fetched_nested.json()["content"], self.initial["gold_silver_analysis"]
        )

    def test_put_is_atomic_utf8_and_can_restore(self):
        updated = "# 更新后的基金框架\n\n核心结论：只测试原子写。\n"
        saved = self.client.put(
            "/api/admin/guides-files/fund",
            headers=self.admin_headers,
            json={"content": updated},
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["content"], updated)
        self.assertEqual(
            (self.guides_dir / "FUND_ANALYSIS_GUIDE.md").read_text(encoding="utf-8"),
            updated,
        )

        restored = self.client.put(
            "/api/admin/guides-files/fund",
            headers=self.admin_headers,
            json={"content": self.initial["fund"]},
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()["content"], self.initial["fund"])

    def test_admin_guard_and_name_validation(self):
        denied = self.client.get("/api/admin/guides-files", headers=self.user_headers)
        self.assertEqual(denied.status_code, 403)
        invalid = self.client.get(
            "/api/admin/guides-files/not-a-guide", headers=self.admin_headers
        )
        self.assertEqual(invalid.status_code, 404)
        self.assertIn("指南", invalid.json()["detail"])


class GuideBoundaryWordingTests(unittest.TestCase):
    def test_fund_and_stock_guides_require_conditional_instructions(self):
        fund = (ROOT / "FUND_ANALYSIS_GUIDE.md").read_text(encoding="utf-8")
        stock = (ROOT / "STOCK_ANALYSIS_GUIDE.md").read_text(encoding="utf-8")
        for text in (fund, stock):
            self.assertIn("条件化的方向、触发条件与失效边界", text)
            self.assertIn("不得只给框架", text)
            self.assertNotIn("不给个性化申购、赎回或仓位指令", text)
        self.assertNotIn("不直接给出个性化买卖或仓位指令", stock)

    def test_analysis_guides_require_plain_language_headings(self):
        for filename in (
            "FUND_ANALYSIS_GUIDE.md",
            "STOCK_ANALYSIS_GUIDE.md",
            "GOLD_ANALYSIS_GUIDE.md",
            "BOND_ANALYSIS_GUIDE.md",
            "MACRO_ANALYSIS_GUIDE.md",
        ):
            text = (ROOT / filename).read_text(encoding="utf-8")
            with self.subTest(filename=filename):
                self.assertIn("面向用户的小标题与清单先说人话", text)
                self.assertIn("术语首次出现时用一句白话解释", text)


class GuidePathWhitelistTests(unittest.TestCase):
    def test_root_file_and_nested_skills_file_are_allowed(self):
        root = resolve_guide_path("GOLD_ANALYSIS_GUIDE.md")
        self.assertIsNotNone(root)
        self.assertEqual(root, (GUIDES_DIR / "GOLD_ANALYSIS_GUIDE.md").resolve())
        self.assertTrue(root.is_file())

        nested = resolve_guide_path("skills/gold-silver-analysis/SKILL.md")
        self.assertIsNotNone(nested)
        self.assertEqual(
            nested,
            (GUIDES_DIR / "skills" / "gold-silver-analysis" / "SKILL.md").resolve(),
        )
        self.assertTrue(nested.is_file())
        self.assertTrue(nested.is_relative_to((GUIDES_DIR / "skills").resolve()))

    def test_nested_path_rejects_escape_and_unknown_shapes(self):
        for filename in (
            "skills/../GOLD_ANALYSIS_GUIDE.md",
            "skills/foo/../../GOLD_ANALYSIS_GUIDE.md",
            "skills/gold-silver-analysis/../../../etc/passwd",
            "../GOLD_ANALYSIS_GUIDE.md",
            "/etc/passwd",
            "docs/gold-silver-analysis.md",
            "skills/gold-silver-analysis/extra/SKILL.md",
            "skills/does-not-exist/SKILL.md",
            "skills/gold-silver-analysis",
        ):
            with self.subTest(filename=filename):
                self.assertIsNone(resolve_guide_path(filename), filename)


if __name__ == "__main__":
    unittest.main()
