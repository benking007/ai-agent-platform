# -*- coding: utf-8 -*-
"""overseas-earnings-transcripts 官方技能包：只落在 skills/，供管理端与站内目录读取。"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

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

SKILL_NAME = "overseas-earnings-transcripts"
SKILL_DIR = ROOT / "skills" / SKILL_NAME


def _load_script():
    path = SKILL_DIR / "scripts" / "fetch_transcripts.py"
    spec = importlib.util.spec_from_file_location(
        "overseas_earnings_transcripts_skill_script", path
    )
    if spec is None or spec.loader is None:
        raise AssertionError("无法加载 scripts/fetch_transcripts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OverseasEarningsTranscriptsSkillTests(unittest.TestCase):
    def test_package_name_matches_frontmatter(self) -> None:
        skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        meta = at.parse_skill_frontmatter(skill_md)
        self.assertEqual(SKILL_DIR.name, SKILL_NAME)
        self.assertEqual(meta.get("name"), SKILL_NAME)
        self.assertTrue((meta.get("description") or "").strip())
        req = SKILL_DIR / "requirements.txt"
        self.assertTrue(req.is_file())
        pins = [
            line.strip()
            for line in req.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertEqual(pins, [])
        self.assertTrue((SKILL_DIR / "scripts" / "fetch_transcripts.py").is_file())

    def test_catalog_lists_it_without_product_registry(self) -> None:
        self.assertFalse(is_product_skill(SKILL_NAME))
        self.assertIsNone(skill_by_id(SKILL_NAME))
        self.assertNotIn(SKILL_NAME, product_skill_ids())

        at.invalidate_skill_cache()
        catalog = at.list_skill_catalog()
        match = next((item for item in catalog if item["name"] == SKILL_NAME), None)
        self.assertIsNotNone(match)
        self.assertTrue(str(match["description"]).strip())

        listed = list_skills_files({})
        row = next((item for item in listed["items"] if item["name"] == SKILL_NAME), None)
        self.assertIsNotNone(row)
        files = {entry["file"] for entry in row["files"]}
        self.assertEqual(
            files,
            {"SKILL.md", "requirements.txt", "scripts/fetch_transcripts.py"},
        )

    def test_script_imports_without_network(self) -> None:
        def _blocked(*_args, **_kwargs):
            raise AssertionError("加载脚本不得访问网络")

        original = urllib.request.urlopen
        urllib.request.urlopen = _blocked
        try:
            module = _load_script()
            self.assertTrue(callable(module.fetch))
            self.assertEqual(module.sa_route("AAPL"), ("AAPL", "/stocks/aapl"))
            self.assertEqual(
                module.sa_route("0700.HK"), ("0700.HK", "/quote/hkg/0700")
            )
            ticker, quarter = module.fool_ticker_quarter(
                "https://www.fool.com/earnings/call-transcripts/2026/08/07/"
                "apple-aapl-q3-2026-earnings-call-transcript/"
            )
            self.assertEqual((ticker, quarter), ("AAPL", "q3-2026"))
        finally:
            urllib.request.urlopen = original


if __name__ == "__main__":
    unittest.main()
