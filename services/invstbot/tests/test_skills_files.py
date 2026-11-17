"""官方技能包管理 API 契约测试。"""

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


class SkillsFilesApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import skills_files

        from app import config
        cls.database_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.database_dir.cleanup)
        settings = patch.multiple(config, DB_ENGINE='sqlite', DB_PATH=str(Path(cls.database_dir.name) / 'skills.db'), JWT_SECRET='skill-files-fixture-secret-0123456789')
        settings.start()
        cls.addClassCleanup(settings.stop)
        init_db()
        cls.skills_dir = Path(tempfile.mkdtemp(prefix="myfund-skills-test-"))
        alpha = cls.skills_dir / "alpha-skill"
        beta = cls.skills_dir / "beta-skill"
        alpha.mkdir()
        beta.mkdir()
        cls.alpha_skill_md = (
            "---\nname: alpha-skill\ndescription: 测试技能甲\n---\n# Alpha\n初始正文\n"
        )
        cls.beta_skill_md = (
            "---\nname: beta-skill\ndescription: 测试技能乙\n---\n# Beta\n另一份\n"
        )
        (alpha / "SKILL.md").write_text(cls.alpha_skill_md, encoding="utf-8")
        (alpha / "notes.txt").write_text("备注文本\n", encoding="utf-8")
        (alpha / "secret.bin").write_bytes(b"\x00not-allowed")
        (alpha / "__pycache__").mkdir()
        (alpha / "__pycache__" / "cached.py").write_text("x = 1\n", encoding="utf-8")
        nested = alpha / "helpers"
        nested.mkdir()
        (nested / "util.py").write_text("VALUE = 1\n", encoding="utf-8")
        (beta / "SKILL.md").write_text(cls.beta_skill_md, encoding="utf-8")
        (cls.skills_dir / "orphan.txt").write_text("not a skill\n", encoding="utf-8")

        cls.dir_patch = patch.object(skills_files, "SKILLS_DIR", cls.skills_dir)
        cls.dir_patch.start()
        cls.client = TestClient(app)

        # This suite tests skill-file authorization, not captcha/login flows.
        from app.auth import create_token
        with get_conn() as conn:
            admin_id = conn.execute("INSERT INTO user (username,password_hash,role) VALUES ('skills_admin_fixture','unused','admin')").lastrowid
            user_id = conn.execute("INSERT INTO user (username,password_hash) VALUES ('skills_user_fixture','unused')").lastrowid
        cls.admin_headers = {"Authorization": "Bearer " + create_token(int(admin_id), "skills_admin_fixture")}
        cls.user_headers = {"Authorization": "Bearer " + create_token(int(user_id), "skills_user_fixture")}

    @classmethod
    def tearDownClass(cls):
        cls.dir_patch.stop()

    def test_list_sorted_skills_and_whitelist_files(self):
        listed = self.client.get("/api/admin/skills-files", headers=self.admin_headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        items = listed.json()["items"]
        self.assertEqual(
            [item["name"] for item in items], ["alpha-skill", "beta-skill"]
        )
        self.assertTrue(
            all(set(item) == {"name", "bytes_total", "files"} for item in items)
        )
        alpha = items[0]
        self.assertEqual(
            [entry["file"] for entry in alpha["files"]],
            ["SKILL.md", "helpers/util.py", "notes.txt"],
        )
        self.assertTrue(
            all(set(entry) == {"file", "bytes"} for entry in alpha["files"])
        )
        self.assertEqual(
            alpha["bytes_total"],
            sum(int(entry["bytes"]) for entry in alpha["files"]),
        )
        self.assertTrue(all(int(entry["bytes"]) > 0 for entry in alpha["files"]))
        self.assertEqual([entry["file"] for entry in items[1]["files"]], ["SKILL.md"])

        create = self.client.post(
            "/api/admin/skills-files",
            headers=self.admin_headers,
            json={"name": "new-skill"},
        )
        self.assertIn(create.status_code, {404, 405})
        delete = self.client.delete(
            "/api/admin/skills-files/alpha-skill/SKILL.md",
            headers=self.admin_headers,
        )
        self.assertIn(delete.status_code, {404, 405})

    def test_get_and_put_roundtrip(self):
        fetched = self.client.get(
            "/api/admin/skills-files/alpha-skill/SKILL.md",
            headers=self.admin_headers,
        )
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertEqual(fetched.json()["skill"], "alpha-skill")
        self.assertEqual(fetched.json()["file"], "SKILL.md")
        self.assertEqual(fetched.json()["content"], self.alpha_skill_md)
        self.assertEqual(set(fetched.json()), {"skill", "file", "content"})

        nested = self.client.get(
            "/api/admin/skills-files/alpha-skill/helpers/util.py",
            headers=self.admin_headers,
        )
        self.assertEqual(nested.status_code, 200, nested.text)
        self.assertEqual(nested.json()["file"], "helpers/util.py")
        self.assertEqual(nested.json()["content"], "VALUE = 1\n")

        updated = "---\nname: alpha-skill\ndescription: 已改\n---\n# Alpha\n新正文\n"
        saved = self.client.put(
            "/api/admin/skills-files/alpha-skill/SKILL.md",
            headers=self.admin_headers,
            json={"content": updated},
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["skill"], "alpha-skill")
        self.assertEqual(saved.json()["file"], "SKILL.md")
        self.assertEqual(saved.json()["content"], updated)
        self.assertEqual(saved.json()["bytes"], len(updated.encode("utf-8")))
        self.assertEqual(set(saved.json()), {"skill", "file", "content", "bytes"})
        self.assertEqual(
            (self.skills_dir / "alpha-skill" / "SKILL.md").read_text(encoding="utf-8"),
            updated,
        )

        reread = self.client.get(
            "/api/admin/skills-files/alpha-skill/SKILL.md",
            headers=self.admin_headers,
        )
        self.assertEqual(reread.status_code, 200, reread.text)
        self.assertEqual(reread.json()["content"], updated)

        restored = self.client.put(
            "/api/admin/skills-files/alpha-skill/SKILL.md",
            headers=self.admin_headers,
            json={"content": self.alpha_skill_md},
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()["content"], self.alpha_skill_md)

    def test_traversal_missing_and_extension_rejected(self):
        from fastapi import HTTPException

        from app import skills_files

        # TestClient/httpx 会先把未编码 ../ 归一成合法 URL；穿越必须在解码后的
        # path 参数上拒绝。编码形式与直接调用解析函数覆盖这一层。
        for url in (
            "/api/admin/skills-files/../beta-skill/SKILL.md",
            "/api/admin/skills-files/alpha-skill/..%2Fbeta-skill%2FSKILL.md",
            "/api/admin/skills-files/%2e%2e/beta-skill/SKILL.md",
            "/api/admin/skills-files/alpha-skill/%2e%2e/%2e%2e/secrets.txt",
        ):
            response = self.client.get(url, headers=self.admin_headers)
            self.assertIn(
                response.status_code,
                {400, 404},
                f"{url} -> {response.status_code} {response.text}",
            )

        with self.assertRaises(HTTPException) as raised:
            skills_files._path_for_skill_file("alpha-skill", "../beta-skill/SKILL.md")
        self.assertEqual(raised.exception.status_code, 404)

        with self.assertRaises(HTTPException) as raised:
            skills_files._skill_dir("..")
        self.assertEqual(raised.exception.status_code, 404)

        missing_skill = self.client.get(
            "/api/admin/skills-files/not-a-skill/SKILL.md",
            headers=self.admin_headers,
        )
        self.assertEqual(missing_skill.status_code, 404)

        missing_file = self.client.get(
            "/api/admin/skills-files/alpha-skill/missing.md",
            headers=self.admin_headers,
        )
        self.assertEqual(missing_file.status_code, 404)

        create_new = self.client.put(
            "/api/admin/skills-files/alpha-skill/brand-new.md",
            headers=self.admin_headers,
            json={"content": "不允许新建"},
        )
        self.assertEqual(create_new.status_code, 404)

        bad_ext = self.client.get(
            "/api/admin/skills-files/alpha-skill/secret.bin",
            headers=self.admin_headers,
        )
        self.assertEqual(bad_ext.status_code, 400)
        self.assertIn("扩展名", bad_ext.json()["detail"])

        bad_put = self.client.put(
            "/api/admin/skills-files/alpha-skill/secret.bin",
            headers=self.admin_headers,
            json={"content": "x"},
        )
        self.assertEqual(bad_put.status_code, 400)

    def test_admin_guard_rejects_member(self):
        denied = self.client.get("/api/admin/skills-files", headers=self.user_headers)
        self.assertEqual(denied.status_code, 403)
        denied_get = self.client.get(
            "/api/admin/skills-files/alpha-skill/SKILL.md",
            headers=self.user_headers,
        )
        self.assertEqual(denied_get.status_code, 403)
        denied_put = self.client.put(
            "/api/admin/skills-files/alpha-skill/SKILL.md",
            headers=self.user_headers,
            json={"content": "越权"},
        )
        self.assertEqual(denied_put.status_code, 403)

    def test_put_invalidates_skill_catalog_cache(self):
        from app import agent_tools as at

        at.invalidate_skill_cache()
        with patch.object(at, "SKILLS_DIR", self.skills_dir):
            first = at.list_skill_catalog()
            self.assertTrue(any(item["name"] == "alpha-skill" for item in first))
            updated = "---\nname: alpha-skill\ndescription: 热更新描述\n---\n# Alpha\n热更新\n"
            saved = self.client.put(
                "/api/admin/skills-files/alpha-skill/SKILL.md",
                headers=self.admin_headers,
                json={"content": updated},
            )
            self.assertEqual(saved.status_code, 200, saved.text)
            catalog = at.list_skill_catalog()
            alpha = next(item for item in catalog if item["name"] == "alpha-skill")
            self.assertEqual(alpha["description"], "热更新描述")
            restored = self.client.put(
                "/api/admin/skills-files/alpha-skill/SKILL.md",
                headers=self.admin_headers,
                json={"content": self.alpha_skill_md},
            )
            self.assertEqual(restored.status_code, 200, restored.text)


if __name__ == "__main__":
    unittest.main()
