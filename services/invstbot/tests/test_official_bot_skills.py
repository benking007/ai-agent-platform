"""Official skills are default-open to every bot, including packages with scripts/."""

import io
import json
import os
import tempfile
import unittest
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config, skill_service as svc
from app.agent_tool_registry import invoke_tool
from app.agent_tools import invalidate_skill_cache, list_skill_catalog
from app.auth import create_token
from app.bot_skills import admin_router, runtime_read
from app.db import get_conn, init_db
from app.official_bot_skills import (
    DENYLIST_ENV,
    SKILLS_DIR_ENV,
    iter_official_skills,
    load_denylist,
    read_official_files,
    visible_official_rows,
)
from app.skill_packages import PackageError, content_hash, read_zip


def _skill_md(name, body="Use the helper, then report the result."):
    return (
        f"---\nname: {name}\ndescription: Official method {name}\n---\n# {name}\n{body}\n"
    )


def _zip_with_script():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("SKILL.md", _skill_md("uploaded"))
        archive.writestr("scripts/run.py", "print('no')\n")
    return buf.getvalue()


@contextmanager
def _official_env(root: Path, denylist: Path):
    previous = {
        SKILLS_DIR_ENV: os.environ.get(SKILLS_DIR_ENV),
        DENYLIST_ENV: os.environ.get(DENYLIST_ENV),
    }
    os.environ[SKILLS_DIR_ENV] = str(root)
    os.environ[DENYLIST_ENV] = str(denylist)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _write_tree(root: Path):
    plain = root / "plain-skill"
    plain.mkdir(parents=True)
    (plain / "SKILL.md").write_text(_skill_md("plain-skill"), encoding="utf-8")
    (plain / "config.txt").write_text("token=super-secret-value\n", encoding="utf-8")
    empty = root / "empty-scripts"
    (empty / "scripts").mkdir(parents=True)
    (empty / "SKILL.md").write_text(_skill_md("empty-scripts"), encoding="utf-8")
    scripted = root / "with-scripts"
    (scripted / "scripts").mkdir(parents=True)
    (scripted / "SKILL.md").write_text(
        _skill_md("with-scripts", "Run scripts/run.py for the calculation."),
        encoding="utf-8",
    )
    (scripted / "scripts" / "run.py").write_text(
        "def main():\n    print('script-helper')\n", encoding="utf-8"
    )
    (scripted / "notes.json").write_text('{"ok": true}\n', encoding="utf-8")


class OfficialSkillPolicy(unittest.TestCase):
    def test_real_tree_includes_script_skills_and_keeps_agent_catalog(self):
        rows, _suppressed = visible_official_rows()
        ids = {row["id"] for row in rows}
        self.assertIn("factor-reading", ids)
        self.assertIn("myfund-watch", ids)
        self.assertIn("myfund-stock-analysis", ids)
        self.assertIn("myfund-stock-pick", ids)
        scripted = next(row for row in rows if row["id"] == "myfund-watch")
        self.assertTrue(scripted["has_scripts"])
        self.assertEqual(scripted["scope"], "official")
        files = read_official_files("myfund-watch")
        self.assertIsNotNone(files)
        self.assertIn("SKILL.md", files)
        self.assertIn("scripts/myfund_watch.py", files)
        self.assertIn("def ", files["scripts/myfund_watch.py"])
        self.assertNotIn("config.txt", files)
        invalidate_skill_cache()
        agent_names = {item["name"] for item in list_skill_catalog()}
        self.assertNotIn("myfund-watch", agent_names)
        self.assertIn("factor-reading", agent_names)

    def test_scripts_do_not_exclude_and_denylist_withholds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            _write_tree(root)
            deny = Path(tmp) / "deny.txt"
            deny.write_text("# keep with-scripts\n\n", encoding="utf-8")
            rows, suppressed = visible_official_rows(skills_dir=root, denylist=deny)
            ids = {row["id"] for row in rows}
            self.assertEqual(ids, {"plain-skill", "empty-scripts", "with-scripts"})
            self.assertTrue(next(row for row in rows if row["id"] == "with-scripts")["has_scripts"])
            self.assertFalse(
                next(row for row in rows if row["id"] == "empty-scripts")["has_scripts"]
            )
            files = read_official_files("with-scripts", skills_dir=root, denylist=deny)
            self.assertEqual(
                set(files), {"SKILL.md", "scripts/run.py", "notes.json"}
            )
            self.assertIn("script-helper", files["scripts/run.py"])
            plain = read_official_files("plain-skill", skills_dir=root, denylist=deny)
            self.assertNotIn("config.txt", plain)
            self.assertIn("plain-skill", suppressed)
            deny.write_text("plain-skill\n# comment\n", encoding="utf-8")
            rows, suppressed = visible_official_rows(skills_dir=root, denylist=deny)
            self.assertEqual({row["id"] for row in rows}, {"empty-scripts", "with-scripts"})
            self.assertIsNone(
                read_official_files("plain-skill", skills_dir=root, denylist=deny)
            )
            self.assertIn("plain-skill", suppressed)
            self.assertIn("with-scripts", suppressed)

    def test_unreadable_denylist_withholds_official_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            _write_tree(root)
            deny = Path(tmp) / "deny.txt"
            deny.write_text("unused\n", encoding="utf-8")
            with patch(
                "app.official_bot_skills.load_denylist", return_value=(frozenset(), True)
            ):
                records, suppressed, unreadable = iter_official_skills(
                    skills_dir=root, denylist=deny
                )
                rows, _ = visible_official_rows(skills_dir=root, denylist=deny)
            self.assertTrue(unreadable)
            self.assertEqual(rows, [])
            self.assertTrue(all(row["bot_blocked"] for row in records))
            self.assertIn("with-scripts", suppressed)

    def test_missing_denylist_file_denies_nothing(self):
        names, unreadable = load_denylist(Path("/tmp/does-not-exist-bot-skill-deny.txt"))
        self.assertEqual(names, frozenset())
        self.assertFalse(unreadable)

    def test_upload_zip_still_rejects_scripts(self):
        with self.assertRaises(PackageError):
            read_zip(_zip_with_script())


class OfficialSkillsForBots(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        t = tempfile.TemporaryDirectory()
        cls.addClassCleanup(t.cleanup)
        p = patch.multiple(
            config,
            DB_ENGINE="sqlite",
            DB_PATH=str(Path(t.name) / "test.db"),
            JWT_SECRET="official-skills-test-secret-0123456789",
        )
        p.start()
        cls.addClassCleanup(p.stop)
        init_db()
        app = FastAPI()
        app.include_router(admin_router)
        cls.client = TestClient(app)
        cls.tree = Path(t.name) / "skills"
        _write_tree(cls.tree)
        cls.deny = Path(t.name) / "deny.txt"
        cls.deny.write_text("# none\n", encoding="utf-8")

    def setUp(self):
        n = uuid.uuid4().hex
        with get_conn() as conn:
            self.uid = int(
                conn.execute(
                    "INSERT INTO user(username,password_hash) VALUES (?,'unused')", (n,)
                ).lastrowid
            )
            self.aid = int(
                conn.execute(
                    "INSERT INTO user(username,password_hash,role) VALUES (?,'unused','admin')",
                    (n + "a",),
                ).lastrowid
            )
            self.bid = int(
                conn.execute(
                    "INSERT INTO mybot(user_id,name,enabled) VALUES (?,'Research',1)",
                    (self.uid,),
                ).lastrowid
            )
            self.bid2 = int(
                conn.execute(
                    "INSERT INTO mybot(user_id,name,enabled) VALUES (?,'Other',1)",
                    (self.uid,),
                ).lastrowid
            )
        self.admin = {"Authorization": "Bearer " + create_token(self.aid, n + "a")}
        self.ctx = {
            "user_id": self.uid,
            "bot_id": self.bid,
            "surface": "mybot_local",
            "turn_origin": "message",
        }
        self.deny.write_text("# none\n", encoding="utf-8")
        self._env = _official_env(self.tree, self.deny)
        self._env.__enter__()

    def tearDown(self):
        self._env.__exit__(None, None, None)

    def _ids(self, bid):
        return {row["id"] for row in svc.runtime_catalog(self.uid, bid)}

    def _legacy_registry_row(self):
        files = {
            "SKILL.md": _skill_md("plain-skill", "Legacy registry copy."),
        }
        digest = content_hash(files, [])
        sid = "legacy-plain-skill"
        vid = "legacy-plain-v1"
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO skill_package (id,scope,user_id,bot_id,name,description,source,active_version,enabled,targets_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    sid,
                    "shared",
                    0,
                    0,
                    "plain-skill",
                    "legacy",
                    "bundled",
                    vid,
                    1,
                    json.dumps({"mode": "include", "bot_ids": [self.bid]}),
                    svc.now(),
                ),
            )
            conn.execute(
                "INSERT INTO skill_version (id,skill_id,files_json,tools_json,content_hash,status,report_json,created_at,reviewed_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    vid,
                    sid,
                    json.dumps(files),
                    "[]",
                    digest,
                    "passed",
                    "{}",
                    svc.now(),
                    svc.now(),
                ),
            )
        return sid

    async def test_both_bots_see_script_skills_without_registration(self):
        self.assertIn("with-scripts", self._ids(self.bid))
        self.assertIn("with-scripts", self._ids(self.bid2))
        self.assertIn("plain-skill", self._ids(self.bid))
        self.assertIn("empty-scripts", self._ids(self.bid2))
        self.assertTrue(svc.creator_enabled(self.uid, self.bid))
        listed = json.loads(
            await invoke_tool(
                "list_skills", {"keyword": "with-scripts"}, context=self.ctx
            )
        )
        self.assertEqual([item["id"] for item in listed["skills"]], ["with-scripts"])
        read = json.loads(
            await invoke_tool("read_skill", {"id": "with-scripts"}, context=self.ctx)
        )
        self.assertIn("scripts/run.py", read["resources"])
        self.assertIn("Run scripts/run.py", read["instructions"])
        resource = json.loads(
            await runtime_read(
                {
                    "_surface": "mybot_local",
                    "_user_id": self.uid,
                    "_bot_id": self.bid2,
                    "id": "with-scripts",
                    "path": "scripts/run.py",
                },
                True,
            )
        )
        self.assertIn("script-helper", resource["content"])
        other = {**self.ctx, "bot_id": self.bid2}
        other_read = json.loads(
            await invoke_tool("read_skill", {"name": "with-scripts"}, context=other)
        )
        self.assertIn("scripts/run.py", other_read["resources"])

    async def test_legacy_include_list_does_not_gate_official_skills(self):
        sid = self._legacy_registry_row()
        self.assertIn("plain-skill", self._ids(self.bid))
        self.assertIn("plain-skill", self._ids(self.bid2))
        self.assertNotIn(sid, self._ids(self.bid))
        self.assertNotIn(sid, self._ids(self.bid2))
        self.deny.write_text("plain-skill\n", encoding="utf-8")
        self.assertNotIn("plain-skill", self._ids(self.bid))
        self.assertNotIn("plain-skill", self._ids(self.bid2))
        self.assertNotIn(sid, self._ids(self.bid))
        self.assertIn("with-scripts", self._ids(self.bid))
        with self.assertRaises(ValueError):
            await runtime_read(
                {
                    "_surface": "mybot_local",
                    "_user_id": self.uid,
                    "_bot_id": self.bid,
                    "id": "plain-skill",
                }
            )

    def test_import_preserves_scripts_and_does_not_register(self):
        listed = self.client.get(
            "/api/admin/skill-registry/bundled/catalog", headers=self.admin
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        rows = {item["name"]: item for item in listed.json()["items"]}
        self.assertTrue(rows["with-scripts"]["has_scripts"])
        self.assertFalse(rows["with-scripts"]["bot_blocked"])
        imported = self.client.post(
            "/api/admin/skill-registry/bundled/import",
            headers=self.admin,
            json={"name": "with-scripts"},
        )
        self.assertEqual(imported.status_code, 200, imported.text)
        body = imported.json()
        self.assertTrue(body["available_to_bots"])
        self.assertTrue(body["scripts_preserved"])
        self.assertFalse(body["registry_import"])
        self.assertIn("bot_skill_denylist.txt", body["message"])
        with get_conn() as conn:
            self.assertIsNone(
                conn.execute(
                    "SELECT id FROM skill_package WHERE name = ?", ("with-scripts",)
                ).fetchone()
            )
        self.deny.write_text("with-scripts\n", encoding="utf-8")
        blocked = self.client.post(
            "/api/admin/skill-registry/bundled/import",
            headers=self.admin,
            json={"name": "with-scripts"},
        )
        self.assertEqual(blocked.status_code, 409, blocked.text)
        missing = self.client.post(
            "/api/admin/skill-registry/bundled/import",
            headers=self.admin,
            json={"name": "not-a-skill"},
        )
        self.assertEqual(missing.status_code, 404, missing.text)
