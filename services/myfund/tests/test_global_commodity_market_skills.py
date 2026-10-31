# -*- coding: utf-8 -*-
"""全球商品 / 全球行情官方技能包：只落在 skills/，供管理端与站内目录读取。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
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

SKILLS_ROOT = ROOT / "skills"
FORBIDDEN_PARTS = {"__pycache__", "downloads", ".DS_Store"}
FORBIDDEN_SUFFIXES = {".pyc", ".xlsx", ".xls"}

SKILLS = (
    {
        "name": "global-commodity-data",
        "script": "scripts/gcd.py",
        "keys": ("EIA_API_KEY", "USDA_NASS_API_KEY", "GIE_API_KEY"),
        "files": {
            "README.md",
            "SKILL.md",
            "config.txt",
            "references/api_key_guide.md",
            "references/calendar.md",
            "references/eia_v2_routes.json",
            "references/series.md",
            "references/sources.md",
            "requirements.txt",
            "scripts/gcd.py",
            "scripts/providers/__init__.py",
            "scripts/providers/bakerhughes.py",
            "scripts/providers/bgs.py",
            "scripts/providers/cftc.py",
            "scripts/providers/common.py",
            "scripts/providers/eia.py",
            "scripts/providers/faostat.py",
            "scripts/providers/gie.py",
            "scripts/providers/gold.py",
            "scripts/providers/imf.py",
            "scripts/providers/jodi.py",
            "scripts/providers/lme.py",
            "scripts/providers/opec.py",
            "scripts/providers/pinksheet.py",
            "scripts/providers/usda.py",
        },
    },
    {
        "name": "global-market-data",
        "script": "scripts/gmd.py",
        "keys": (
            "TWELVEDATA_API_KEY",
            "FMP_API_KEY",
            "FRED_API_KEY",
            "FINNHUB_API_KEY",
        ),
        "files": {
            "SKILL.md",
            "config.txt",
            "references/api_key_guide.md",
            "references/data_sources.md",
            "requirements.txt",
            "scripts/gmd.py",
            "scripts/providers/__init__.py",
            "scripts/providers/commodity_catalog.py",
            "scripts/providers/common.py",
            "scripts/providers/dealcharts_provider.py",
            "scripts/providers/eurostat_provider.py",
            "scripts/providers/finnhub_provider.py",
            "scripts/providers/fmp_provider.py",
            "scripts/providers/fred_provider.py",
            "scripts/providers/imf_weo.py",
            "scripts/providers/naver_provider.py",
            "scripts/providers/oecd_provider.py",
            "scripts/providers/sec_provider.py",
            "scripts/providers/sina_provider.py",
            "scripts/providers/td_provider.py",
            "scripts/providers/treasury_provider.py",
            "scripts/providers/yf_provider.py",
        },
    },
)


def _config_assignments(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        found[key.strip()] = value.strip()
    return found


class GlobalCommodityMarketSkillTests(unittest.TestCase):
    def test_packages_match_frontmatter_and_keep_empty_keys(self) -> None:
        for spec in SKILLS:
            with self.subTest(skill=spec["name"]):
                skill_dir = SKILLS_ROOT / spec["name"]
                skill_md = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
                meta = at.parse_skill_frontmatter(skill_md)
                self.assertEqual(skill_dir.name, spec["name"])
                self.assertEqual(meta.get("name"), spec["name"])
                self.assertTrue((meta.get("description") or "").strip())
                self.assertTrue((skill_dir / "requirements.txt").is_file())
                self.assertTrue((skill_dir / "requirements.txt").read_text(encoding="utf-8").strip())
                script = skill_dir / spec["script"]
                self.assertTrue(script.is_file())
                self.assertIn('if __name__ == "__main__"', script.read_text(encoding="utf-8"))

                config_path = skill_dir / "config.txt"
                self.assertTrue(config_path.is_file())
                assignments = _config_assignments(config_path.read_text(encoding="utf-8"))
                self.assertEqual(tuple(assignments), spec["keys"])
                self.assertTrue(all(value == "" for value in assignments.values()))

    def test_trees_have_no_runtime_artifacts(self) -> None:
        for spec in SKILLS:
            with self.subTest(skill=spec["name"]):
                skill_dir = SKILLS_ROOT / spec["name"]
                rels = set()
                for path in skill_dir.rglob("*"):
                    rel = path.relative_to(skill_dir).as_posix()
                    parts = set(Path(rel).parts)
                    self.assertFalse(parts & FORBIDDEN_PARTS, rel)
                    self.assertNotIn(path.suffix.lower(), FORBIDDEN_SUFFIXES, rel)
                    if path.is_file():
                        rels.add(rel)
                self.assertEqual(rels, spec["files"])

    def test_catalog_lists_them_without_product_registry(self) -> None:
        at.invalidate_skill_cache()
        catalog = {item["name"]: item for item in at.list_skill_catalog()}
        listed = {item["name"]: item for item in list_skills_files({})["items"]}
        product_ids = product_skill_ids()

        for spec in SKILLS:
            name = spec["name"]
            with self.subTest(skill=name):
                self.assertFalse(is_product_skill(name))
                self.assertIsNone(skill_by_id(name))
                self.assertNotIn(name, product_ids)

                match = catalog.get(name)
                self.assertIsNotNone(match)
                self.assertTrue(str(match["description"]).strip())

                row = listed.get(name)
                self.assertIsNotNone(row)
                files = {entry["file"] for entry in row["files"]}
                self.assertEqual(files, spec["files"])


if __name__ == "__main__":
    unittest.main()
