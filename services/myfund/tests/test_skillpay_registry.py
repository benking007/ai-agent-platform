# -*- coding: utf-8 -*-
"""SkillPay 优化清单第 1–6 条：注册表、商品、计费、目录排除与发现信息。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_NAME"] = "myfund_test"
os.environ["MYFUND_DB_HOST"] = "127.0.0.1"
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
os.environ.setdefault("MYFUND_EXT_PAY_MODE", "direct")

from fastapi import HTTPException

from app import agent_tools as at
from app.agent_tools import invoke_tool
from app.skillpay_registry import (
    DEPLOYED_EXT_PAY_MODE,
    SKILLPAY_SKILLS,
    BillingScheme,
    Delivery,
    IdentityScheme,
    is_product_skill,
    skill_by_id,
)
from app.skills_files import (
    SkillFileUpdate,
    _skill_dir,
    get_skills_file,
    list_skills_files,
    update_skills_file,
)

BASELINE = "a3ef365bf7918f90a61d39f2847862c5a489d49a"
ANALYSIS_SKU = "S0806000207837813"


def _split_skill_md(text: str) -> tuple[str, str]:
    raw = text.lstrip("\ufeff")
    if not raw.startswith("---\n"):
        raise AssertionError("SKILL.md 缺少 frontmatter")
    rest = raw[4:]
    marker = "\n---\n"
    end = rest.find(marker)
    if end < 0:
        raise AssertionError("SKILL.md frontmatter 未闭合")
    return rest[:end], rest[end + len(marker) :]


def _git_text(rel: str) -> str:
    return subprocess.check_output(
        ["git", "show", f"{BASELINE}:{rel}"],
        cwd=REPO,
        text=True,
    )


class SkillPayRegistryTests(unittest.TestCase):
    def test_two_rows_match_packages_and_entries(self):
        self.assertEqual(
            [row.skill_id for row in SKILLPAY_SKILLS],
            ["myfund-watch", "myfund-stock-analysis", "myfund-stock-pick"],
        )
        watch = skill_by_id("myfund-watch")
        analysis = skill_by_id("myfund-stock-analysis")
        self.assertIsNotNone(watch)
        self.assertIsNotNone(analysis)
        assert watch is not None and analysis is not None

        self.assertTrue((watch.package_path() / "SKILL.md").is_file())
        self.assertTrue((watch.package_path() / "scripts" / "myfund_watch.py").is_file())
        self.assertEqual(watch.server_entry, "app.ext_watch.router")
        self.assertEqual(watch.runtime_entry, "app.ext_watch_engine.start_engine")
        self.assertEqual(watch.identity, IdentityScheme.INSTALL)

        self.assertTrue((analysis.package_path() / "SKILL.md").is_file())
        self.assertTrue(
            (analysis.package_path() / "scripts" / "runtime_client.py").is_file()
        )
        self.assertEqual(analysis.server_entry, "app.ext_router.router")
        self.assertIsNone(analysis.runtime_entry)
        self.assertEqual(analysis.identity, IdentityScheme.EXTERNAL_ID)

        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("app.include_router(ext_router)", main)
        self.assertIn("app.include_router(ext_watch_router)", main)
        self.assertIn("start_engine()", main)
        self.assertNotIn("skillpay_registry", main)
        self.assertNotIn("SKILLPAY_SKILLS", main)

    def test_each_skill_has_its_own_product_and_no_bundle(self):
        watch = skill_by_id("myfund-watch")
        analysis = skill_by_id("myfund-stock-analysis")
        assert watch is not None and analysis is not None and watch.product and analysis.product

        self.assertIsNone(watch.product.sku_id)
        self.assertEqual(watch.product.sku_label(), "未登记")
        self.assertNotEqual(watch.product.sku_label(), ANALYSIS_SKU)
        self.assertEqual(watch.product.delivery, Delivery.SUBSCRIPTION_CLOUD)
        self.assertEqual(watch.product.charge_label(), "订阅")
        self.assertFalse(watch.product.listed)

        runtime = json.loads(
            (analysis.package_path() / "runtime-config.json").read_text(encoding="utf-8")
        )
        self.assertEqual(analysis.product.sku_id, ANALYSIS_SKU)
        self.assertEqual(analysis.product.sku_id, runtime["skuId"])
        self.assertEqual(analysis.product.delivery, Delivery.SUBSCRIPTION_CLOUD)
        self.assertEqual(analysis.product.charge_label(), "订阅")
        self.assertTrue(analysis.product.listed)

        skus = [row.product.sku_id for row in SKILLPAY_SKILLS if row.product and row.product.sku_id]
        self.assertEqual(skus, [ANALYSIS_SKU])
        watch_tree = "\n".join(
            path.read_text(encoding="utf-8")
            for path in watch.package_path().rglob("*")
            if path.is_file() and path.suffix in {".md", ".py", ".json"}
        )
        self.assertNotIn(ANALYSIS_SKU, watch_tree)

        script = (ROOT / "scripts" / "package_skill.sh").read_text(encoding="utf-8")
        self.assertIn('name="${1:-myfund-watch}"', script)
        self.assertIn('src="$svc_dir/skills/$name"', script)
        self.assertNotIn("all-in-one", script)
        self.assertNotIn("skills/*", script)

    def test_billing_is_platform_product_and_per_call_stays_direct(self):
        self.assertEqual(
            [item.value for item in BillingScheme],
            ["平台商品", "按次 402（关闭）", "不收费"],
        )
        self.assertEqual(DEPLOYED_EXT_PAY_MODE, "direct")
        for row in SKILLPAY_SKILLS:
            self.assertEqual(row.billing, BillingScheme.PLATFORM_PRODUCT)
            self.assertNotEqual(row.billing.value, "站内点数")

        ext_router = (ROOT / "app" / "ext_router.py").read_text(encoding="utf-8")
        self.assertIn(
            'os.environ.get("MYFUND_EXT_PAY_MODE", "direct")',
            ext_router,
        )
        direct_at = ext_router.find('if _pay_mode() == "direct"')
        paid_at = ext_router.find("fulfill_paid,", direct_at)
        self.assertGreater(direct_at, 0)
        self.assertGreater(paid_at, direct_at)
        self.assertNotIn("pay.deliver", ext_router)
        self.assertNotIn('request.headers.get("Payment-Proof")', ext_router[:direct_at])

        registry = (ROOT / "app" / "skillpay_registry.py").read_text(encoding="utf-8")
        self.assertNotIn("import payment", registry)
        self.assertNotIn("from .payment", registry)
        self.assertNotIn("from .ext_pay", registry)
        self.assertNotRegex(registry, r"\bdeliver\(")
        payment = (ROOT / "app" / "payment.py").read_text(encoding="utf-8")
        self.assertNotIn("skillpay_registry", payment)
        self.assertNotIn("myfund-watch", payment)
        self.assertNotIn("myfund-stock-analysis", payment)
        self.assertNotIn("myfund-stock-pick", payment)

    def test_descriptions_cover_one_task_and_bodies_match_baseline(self):
        expected = {
            "myfund-watch": ("持续盯盘", "价格提醒"),
            "myfund-stock-analysis": ("单次", "技术面"),
        }
        forbidden = {
            "myfund-watch": ("技术面", "简报", "全家桶", ANALYSIS_SKU),
            "myfund-stock-analysis": ("盯盘", "提醒", "全家桶"),
        }
        for skill_id, required in expected.items():
            row = skill_by_id(skill_id)
            assert row is not None
            rel = f"services/myfund/{row.package_dir}/SKILL.md"
            current = (row.package_path() / "SKILL.md").read_text(encoding="utf-8")
            previous = _git_text(rel)
            front, body = _split_skill_md(current)
            _prev_front, prev_body = _split_skill_md(previous)
            self.assertEqual(body, prev_body)
            self.assertIn(f"name: {skill_id}", front)
            description = front.split("description:", 1)[1].strip()
            for word in required:
                self.assertIn(word, description)
            for word in forbidden[skill_id]:
                self.assertNotIn(word, description)
            self.assertNotIn("description:", body)

    def test_package_script_still_zips_one_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["MYFUND_DOWNLOADS_DIR"] = tmp
            for skill_id in ("myfund-watch", "myfund-stock-analysis"):
                subprocess.check_call(
                    ["sh", "scripts/package_skill.sh", skill_id],
                    cwd=ROOT,
                    env=env,
                )
                archive = Path(tmp) / f"{skill_id}.zip"
                self.assertTrue(archive.is_file())
                with zipfile.ZipFile(archive) as zipped:
                    names = zipped.namelist()
                    self.assertTrue(all(name.startswith(f"{skill_id}/") for name in names))
                    other = (
                        "myfund-stock-analysis"
                        if skill_id == "myfund-watch"
                        else "myfund-watch"
                    )
                    self.assertFalse(any(name.startswith(f"{other}/") for name in names))
                    packed = zipped.read(f"{skill_id}/SKILL.md").decode("utf-8")
                source = (
                    skill_by_id(skill_id).package_path() / "SKILL.md"
                ).read_text(encoding="utf-8")
                self.assertEqual(_split_skill_md(packed)[1], _split_skill_md(source)[1])
                rel = f"services/myfund/skills/{skill_id}/SKILL.md"
                self.assertEqual(
                    _split_skill_md(packed)[1],
                    _split_skill_md(_git_text(rel))[1],
                )


class SkillCatalogExclusionTests(unittest.IsolatedAsyncioTestCase):
    def test_catalog_skips_product_packages_and_keeps_methodology(self):
        at.invalidate_skill_cache()
        names = {item["name"] for item in at.list_skill_catalog()}
        self.assertNotIn("myfund-watch", names)
        self.assertNotIn("myfund-stock-analysis", names)
        self.assertNotIn("myfund-stock-pick", names)
        self.assertIn("stock-screen", names)
        self.assertIn("factor-reading", names)
        self.assertIn("gold-silver-analysis", names)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in (
                "fin-data-demo",
                "myfund-watch",
                "myfund-stock-analysis",
                "myfund-stock-pick",
            ):
                skill_dir = root / name
                skill_dir.mkdir()
                (skill_dir / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: {name} 描述\n---\n# 正文\n",
                    encoding="utf-8",
                )
            listed = at.list_skill_catalog(skills_dir=root)
            self.assertEqual([item["name"] for item in listed], ["fin-data-demo"])
            self.assertIsNone(at.resolve_skill_path("myfund-watch", skills_dir=root))
            self.assertIsNone(
                at.resolve_skill_path("myfund-stock-analysis", skills_dir=root)
            )
            self.assertIsNone(
                at.resolve_skill_path("myfund-stock-pick", skills_dir=root)
            )
            self.assertIsNotNone(at.resolve_skill_path("fin-data-demo", skills_dir=root))

        self.assertIsNone(at.resolve_skill_path("myfund-watch"))
        self.assertIsNone(at.resolve_skill_path("myfund-stock-analysis"))
        self.assertIsNone(at.resolve_skill_path("myfund-stock-pick"))
        self.assertTrue(
            (ROOT / "skills" / "myfund-watch" / "SKILL.md").is_file()
        )
        self.assertIsNotNone(at.resolve_skill_path("factor-reading"))

    async def test_list_skills_and_read_skill_hide_product_packages(self):
        at.invalidate_skill_cache()
        payload = json.loads(await invoke_tool("list_skills", {}))
        names = {item["name"] for item in payload["skills"]}
        self.assertNotIn("myfund-watch", names)
        self.assertNotIn("myfund-stock-analysis", names)
        self.assertNotIn("myfund-stock-pick", names)
        self.assertIn("factor-reading", names)
        for skill_id in ("myfund-watch", "myfund-stock-analysis", "myfund-stock-pick"):
            text = await invoke_tool("read_skill", {"name": skill_id})
            self.assertIn("未找到", text)
            self.assertNotIn("Execution Instructions", text)
            self.assertNotIn("myfund_watch.py", text)

    def test_admin_editor_rejects_product_packages(self):
        listed = list_skills_files({})
        names = [item["name"] for item in listed["items"]]
        self.assertNotIn("myfund-watch", names)
        self.assertNotIn("myfund-stock-analysis", names)
        self.assertNotIn("myfund-stock-pick", names)
        self.assertIn("stock-screen", names)
        self.assertIn("factor-reading", names)
        self.assertTrue(_skill_dir("factor-reading").is_dir())

        for skill_id in ("myfund-watch", "myfund-stock-analysis", "myfund-stock-pick"):
            skill_md = ROOT / "skills" / skill_id / "SKILL.md"
            before = skill_md.read_bytes()
            with self.assertRaises(HTTPException) as listed_missing:
                _skill_dir(skill_id)
            self.assertEqual(listed_missing.exception.status_code, 404)
            with self.assertRaises(HTTPException) as got:
                get_skills_file(skill_id, "SKILL.md", {})
            self.assertEqual(got.exception.status_code, 404)
            with self.assertRaises(HTTPException) as saved:
                update_skills_file(
                    skill_id,
                    "SKILL.md",
                    SkillFileUpdate(content="不要写入商品包"),
                    {},
                )
            self.assertEqual(saved.exception.status_code, 404)
            self.assertEqual(skill_md.read_bytes(), before)
            self.assertTrue(is_product_skill(skill_id))


if __name__ == "__main__":
    unittest.main()
