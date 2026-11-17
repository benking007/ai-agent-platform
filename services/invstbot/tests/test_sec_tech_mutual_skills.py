# -*- coding: utf-8 -*-
"""SEC / 科技产业 / 美国共同基金官方技能包：只落在 skills/，供管理端与站内目录读取。"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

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
FORBIDDEN_PARTS = {"__MACOSX", ".DS_Store", "edgar_out", "downloads", "__pycache__"}
FORBIDDEN_SUFFIXES = {".pyc", ".xlsx", ".xls"}

SKILLS = (
    {
        "name": "sec-edgar",
        "scripts": ("scripts/edgar_cli.py",),
        "keys": (),
        "files": {
            "SKILL.md",
            "scripts/edgar_cli.py",
        },
    },
    {
        "name": "tech-industry-data",
        "scripts": ("scripts/tech.py", "scripts/semi_dispatch.py"),
        "keys": ("FRED_API_KEY", "SA_API_KEY", "EIA_API_KEY"),
        "files": {
            "README.md",
            "SKILL.md",
            "config.txt",
            "references/api-keys.md",
            "references/calendar.md",
            "references/series.md",
            "references/sources.md",
            "requirements.txt",
            "scripts/providers/__init__.py",
            "scripts/providers/aidc_power.py",
            "scripts/providers/caict_phone.py",
            "scripts/providers/china.py",
            "scripts/providers/cn_operators.py",
            "scripts/providers/cn_power.py",
            "scripts/providers/common.py",
            "scripts/providers/counterpoint.py",
            "scripts/providers/csp_capex.py",
            "scripts/providers/delloro.py",
            "scripts/providers/eto.py",
            "scripts/providers/fred.py",
            "scripts/providers/gartner.py",
            "scripts/providers/gpu_jpr.py",
            "scripts/providers/gsma.py",
            "scripts/providers/idc_tech.py",
            "scripts/providers/ipc_btb.py",
            "scripts/providers/korea.py",
            "scripts/providers/lightcounting.py",
            "scripts/providers/macro.py",
            "scripts/providers/miit_cms.py",
            "scripts/providers/miit_elec.py",
            "scripts/providers/miit_software.py",
            "scripts/providers/miit_telecom.py",
            "scripts/providers/nbs_elec.py",
            "scripts/providers/nda_ai.py",
            "scripts/providers/omdia_tech.py",
            "scripts/providers/panel.py",
            "scripts/providers/pdf_md.py",
            "scripts/providers/seaj.py",
            "scripts/providers/sec.py",
            "scripts/providers/semi_org.py",
            "scripts/providers/sia.py",
            "scripts/providers/siliconanalysts.py",
            "scripts/providers/synergy.py",
            "scripts/providers/taiwan.py",
            "scripts/providers/tf_ai.py",
            "scripts/providers/trade.py",
            "scripts/providers/trendforce.py",
            "scripts/providers/tsmc.py",
            "scripts/providers/us_ai.py",
            "scripts/providers/wsts.py",
            "scripts/providers/yole.py",
            "scripts/semi_dispatch.py",
            "scripts/tech.py",
        },
    },
    {
        "name": "us-mutual-fund-stats",
        "scripts": ("scripts/ici.py",),
        "keys": (),
        "files": {
            "SKILL.md",
            "references/releases.md",
            "references/tables.md",
            "requirements.txt",
            "scripts/ici.py",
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


def _load_script(skill: str, rel: str, module_name: str):
    path = SKILLS_ROOT / skill / rel

    def _blocked(*_args, **_kwargs):
        raise AssertionError("加载脚本不得访问网络")

    original = urllib.request.urlopen
    urllib.request.urlopen = _blocked
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise AssertionError(f"无法加载 {skill}/{rel}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        urllib.request.urlopen = original
        cache = path.parent / "__pycache__"
        if cache.is_dir():
            shutil.rmtree(cache)


class SecTechMutualSkillTests(unittest.TestCase):
    def test_packages_match_frontmatter_and_keep_empty_keys(self) -> None:
        for spec in SKILLS:
            name = spec["name"]
            with self.subTest(skill=name):
                skill_dir = SKILLS_ROOT / name
                self.assertTrue(skill_dir.is_dir())
                skill_md = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
                meta = at.parse_skill_frontmatter(skill_md)
                self.assertEqual(skill_dir.name, name)
                self.assertEqual(meta.get("name"), name)
                self.assertTrue((meta.get("description") or "").strip())

                for rel in spec["scripts"]:
                    script = skill_dir / rel
                    self.assertTrue(script.is_file(), rel)
                    self.assertIn(
                        'if __name__ == "__main__"',
                        script.read_text(encoding="utf-8"),
                    )

                if "requirements.txt" in spec["files"]:
                    req = skill_dir / "requirements.txt"
                    self.assertTrue(req.is_file())
                    self.assertTrue(req.read_text(encoding="utf-8").strip())

                config_path = skill_dir / "config.txt"
                if spec["keys"]:
                    self.assertTrue(config_path.is_file())
                    assignments = _config_assignments(
                        config_path.read_text(encoding="utf-8")
                    )
                    self.assertEqual(tuple(assignments), spec["keys"])
                    self.assertTrue(all(value == "" for value in assignments.values()))
                else:
                    self.assertFalse(config_path.exists())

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

    def test_stdlib_scripts_point_at_official_hosts(self) -> None:
        edgar = _load_script(
            "sec-edgar", "scripts/edgar_cli.py", "sec_edgar_skill_script"
        )
        self.assertEqual(urlparse(edgar.SEC).netloc, "www.sec.gov")
        self.assertEqual(urlparse(edgar.DATA).netloc, "data.sec.gov")
        edgar_src = (
            SKILLS_ROOT / "sec-edgar" / "scripts" / "edgar_cli.py"
        ).read_text(encoding="utf-8")
        self.assertIn("https://efts.sec.gov/", edgar_src)
        self.assertIn("https://www.sec.gov/Archives/edgar/", edgar_src)

        ici = _load_script(
            "us-mutual-fund-stats",
            "scripts/ici.py",
            "us_mutual_fund_stats_skill_script",
        )
        self.assertEqual(urlparse(ici.HOST_FB).netloc, "icifactbook.org")
        self.assertEqual(urlparse(ici.HOST_ICI).netloc, "www.ici.org")


if __name__ == "__main__":
    unittest.main()
