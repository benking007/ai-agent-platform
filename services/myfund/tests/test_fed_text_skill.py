# -*- coding: utf-8 -*-
"""fed-text 官方技能包：只落在 skills/，供管理端与站内目录读取。"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_NAME"] = "myfund_test"
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import agent_tools as at
from app.skillpay_registry import is_product_skill, product_skill_ids, skill_by_id
from app.skills_files import list_skills_files

SKILL_DIR = ROOT / "skills" / "fed-text"
ALLOWED_HOSTS = {"www.federalreserve.gov", "www.ecb.europa.eu"}


def _load_fed_text():
    path = SKILL_DIR / "scripts" / "fed_text.py"
    spec = importlib.util.spec_from_file_location("fed_text_skill_script", path)
    if spec is None or spec.loader is None:
        raise AssertionError("无法加载 scripts/fed_text.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FedTextSkillTests(unittest.TestCase):
    def test_package_name_matches_frontmatter(self) -> None:
        skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        meta = at.parse_skill_frontmatter(skill_md)
        self.assertEqual(SKILL_DIR.name, "fed-text")
        self.assertEqual(meta.get("name"), "fed-text")
        self.assertTrue((meta.get("description") or "").strip())
        self.assertTrue((SKILL_DIR / "requirements.txt").is_file())
        self.assertIn("certifi", (SKILL_DIR / "requirements.txt").read_text(encoding="utf-8"))
        self.assertTrue((SKILL_DIR / "scripts" / "fed_text.py").is_file())

    def test_script_only_allows_official_hosts(self) -> None:
        module = _load_fed_text()
        self.assertEqual(module.FED_HOSTS, ("www.federalreserve.gov", "federalreserve.gov"))
        self.assertEqual(module.ECB_HOSTS, ("www.ecb.europa.eu", "ecb.europa.eu"))
        self.assertEqual(urlparse(module.HOST).netloc, "www.federalreserve.gov")
        self.assertEqual(urlparse(module.ECB_HOST).netloc, "www.ecb.europa.eu")
        for url in (
            "https://example.com/fomc",
            "https://www.federalreserve.gov.evil.example/x",
            "https://fred.stlouisfed.org/series/FEDFUNDS",
        ):
            with self.assertRaises(SystemExit):
                module.fetch(url)

    def test_catalog_lists_it_without_product_registry(self) -> None:
        self.assertFalse(is_product_skill("fed-text"))
        self.assertIsNone(skill_by_id("fed-text"))
        self.assertNotIn("fed-text", product_skill_ids())

        at.invalidate_skill_cache()
        catalog = at.list_skill_catalog()
        match = next((item for item in catalog if item["name"] == "fed-text"), None)
        self.assertIsNotNone(match)
        self.assertTrue(str(match["description"]).strip())

        listed = list_skills_files({})
        row = next((item for item in listed["items"] if item["name"] == "fed-text"), None)
        self.assertIsNotNone(row)
        files = {entry["file"] for entry in row["files"]}
        self.assertEqual(
            files,
            {"SKILL.md", "requirements.txt", "scripts/fed_text.py"},
        )


if __name__ == "__main__":
    unittest.main()
