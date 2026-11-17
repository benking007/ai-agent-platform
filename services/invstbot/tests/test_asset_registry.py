"""Versioned asset/guide registry contracts."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.asset_registry import AssetRegistry, get_asset_registry


class AssetRegistryTests(unittest.TestCase):
    def test_default_registry_declares_guides_and_explicit_fallbacks(self) -> None:
        registry = get_asset_registry()

        self.assertEqual(registry.schema_version, 1)
        self.assertTrue(registry.registry_version)
        self.assertEqual(set(registry.guide_files()), set(registry.guide_types))
        for asset_type in registry.asset_types:
            registration = registry.guide_registration(asset_type)
            self.assertIn(registration["status"], {"guide", "generic_fallback"})
            if registration["status"] == "generic_fallback":
                self.assertTrue(registration["reason"])

    def test_one_resolver_handles_request_types_and_reference_formats(self) -> None:
        registry = get_asset_registry()

        self.assertEqual(
            registry.resolve_types("分析 600570；关联标的 510300"), ("stock", "fund")
        )
        a_share = registry.resolve_reference("600519")
        fund = registry.resolve_reference("510300")
        hk_share = registry.resolve_reference("00700")

        self.assertEqual(a_share.asset_type, "stock")
        self.assertEqual(a_share.output("realtime"), "sh600519")
        self.assertEqual(fund.asset_type, "fund")
        self.assertEqual(fund.output("ts_code"), "510300.SH")
        self.assertEqual(hk_share.market, "HK")
        self.assertEqual(hk_share.output("ts_code"), "00700.HK")

    def test_type_mentions_preserve_manifest_terms_for_subject_inheritance(self) -> None:
        registry = get_asset_registry()

        self.assertEqual(
            registry.find_type_mentions("继续核验美国 CPI 新闻以及对黄金的影响"),
            ("CPI", "黄金"),
        )

    def test_manifest_adds_an_asset_and_guide_without_python_changes(self) -> None:
        payload = {
            "schema_version": 1,
            "registry_version": "test-extension",
            "fallbacks": {"financial_research": "generic"},
            "asset_types": [
                {
                    "name": "generic",
                    "label": "Generic",
                    "guide": {
                        "status": "generic_fallback",
                        "reason": "guide_not_declared",
                    },
                    "recognition": {"keywords": [], "patterns": []},
                },
                {
                    "name": "custom",
                    "label": "Custom asset",
                    "guide": {"status": "guide", "file": "CUSTOM_GUIDE.md"},
                    "recognition": {
                        "keywords": ["CustomAsset"],
                        "patterns": ["(?<![A-Z])ZX[0-9]{3}(?![0-9])"],
                    },
                },
            ],
            "reference_rules": [
                {
                    "id": "custom_reference",
                    "asset_type": "custom",
                    "market": "TEST",
                    "priority": 1,
                    "pattern": "^ZX(?P<code>[0-9]{3})$",
                    "outputs": {
                        "canonical": "ZX{code}.TEST",
                        "query": "{code}.ZX",
                    },
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "registry.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            registry = AssetRegistry.from_path(path)

        self.assertEqual(registry.resolve_types("研究 CustomAsset ZX007"), ("custom",))
        reference = registry.resolve_reference("ZX007")
        self.assertEqual(reference.canonical, "ZX007.TEST")
        self.assertEqual(reference.output("query"), "007.ZX")
        self.assertEqual(registry.guide_files(), {"custom": "CUSTOM_GUIDE.md"})

    def test_gold_silver_analysis_trigger_hits_dedicated_guide_not_generic_gold(
        self,
    ) -> None:
        registry = get_asset_registry()

        self.assertEqual(
            registry.guide_registration("gold_silver_analysis"),
            {
                "asset_type": "gold_silver_analysis",
                "status": "guide",
                "reason": "",
                "file": "skills/gold-silver-analysis/SKILL.md",
            },
        )
        self.assertEqual(
            registry.resolve_types("请评估对冲组合"),
            ("gold_silver_analysis",),
        )
        self.assertIn("gold_silver_analysis", registry.resolve_types("金银综合分析"))
        self.assertIn("gold_silver_analysis", registry.resolve_types("金银分析"))
        self.assertNotIn("gold_silver_analysis", registry.resolve_types("GSR"))
        self.assertEqual(registry.resolve_types("现在金价多少"), ("gold",))
        self.assertEqual(registry.resolve_types("金银比现在多少"), ("gold",))

        mixed = registry.resolve_types("金银比收敛对冲信号")
        self.assertEqual(mixed[0], "gold_silver_analysis")
        self.assertIn("gold", mixed)


if __name__ == "__main__":
    unittest.main()
