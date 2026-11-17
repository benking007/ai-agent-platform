"""Factor-library taxonomy, search, and group resolution (stage 4)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.factor_catalog import (  # noqa: E402
    FACTOR_CATEGORIES,
    FACTOR_COVERAGES,
    FACTOR_SCOPES,
    FACTOR_SUBCATEGORIES,
    FACTOR_TIERS,
    detect_factor_intent,
    factor_lookup,
    get_factor_group,
    list_factor_groups,
    load_factor_catalog,
    parse_factor_group_ref,
    resolve_factor_group,
    resolve_factor_requests,
    search_factors,
)


class FactorCatalogTaxonomyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items = load_factor_catalog()
        cls.by_key = {item["factor_key"]: item for item in cls.items}

    def test_catalog_has_131_rows_with_legal_taxonomy(self):
        self.assertEqual(len(self.items), 131)
        for item in self.items:
            with self.subTest(factor_key=item["factor_key"]):
                self.assertIn(item["category"], FACTOR_CATEGORIES)
                self.assertIn(item["subcategory"], FACTOR_SUBCATEGORIES)
                self.assertIn(item["scope"], FACTOR_SCOPES)
                self.assertIn(item["tier"], FACTOR_TIERS)
                coverage = item.get("coverage") or ""
                self.assertTrue(coverage == "" or coverage in FACTOR_COVERAGES)
                self.assertTrue(item.get("factor_type"))

    def test_scope_defaults_stock_and_market_overlays_stay_market(self):
        gold = [item for item in self.items if item["category"] == "黄金"]
        silver = [item for item in self.items if item["category"] == "白银"]
        market = [item for item in self.items if item["factor_key"].startswith("mkt_")]
        self.assertTrue(gold and all(item["scope"] == "market" for item in gold))
        self.assertTrue(silver and all(item["scope"] == "market" for item in silver))
        self.assertTrue(market and all(item["scope"] == "market" for item in market))
        self.assertEqual(
            sum(1 for item in self.items if item["scope"] == "stock"),
            111,
        )

    def test_existing_lookup_and_intent_recall_unchanged(self):
        self.assertEqual(factor_lookup("#EP因子")["factor_key"], "earnings_to_price")
        self.assertEqual(factor_lookup("RSI")["factor_key"], "rsi")
        self.assertEqual(factor_lookup("bb width")["factor_key"], "bb_width")
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent("茅台的回购比例是多少")],
            ["act_repurchase_ratio_90d"],
        )
        resolved = resolve_factor_requests(["bb width", "golden cross", "布林带宽"])
        self.assertEqual(
            [item["factor_key"] for item in resolved],
            ["bb_width", "macd_golden_cross_days"],
        )


class FactorCatalogSearchTests(unittest.TestCase):
    def test_chinese_name_search(self):
        result = search_factors(q="净利增速")
        self.assertGreaterEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["factor_key"], "yoy_net_profit")

    def test_english_name_search(self):
        result = search_factors(q="Bollinger Band Width")
        self.assertEqual(result["items"][0]["factor_key"], "bb_width")

    def test_abbreviation_alias_search(self):
        result = search_factors(q="EP")
        self.assertEqual(result["items"][0]["factor_key"], "earnings_to_price")

    def test_category_and_subcategory_filters(self):
        value = search_factors(category="价值")
        self.assertEqual(value["total"], 6)
        self.assertTrue(all(item["category"] == "价值" for item in value["items"]))
        ma = search_factors(subcategory="均线", enabled=True)
        self.assertGreaterEqual(ma["total"], 1)
        self.assertTrue(all(item["subcategory"] == "均线" for item in ma["items"]))

    def test_pagination_does_not_overlap(self):
        first = search_factors(category="技术", page=1, page_size=10)
        second = search_factors(category="技术", page=2, page_size=10)
        self.assertEqual(first["page"], 1)
        self.assertEqual(first["page_size"], 10)
        self.assertEqual(first["total"], 43)
        self.assertEqual(len(first["items"]), 10)
        self.assertEqual(len(second["items"]), 10)
        first_keys = [item["factor_key"] for item in first["items"]]
        second_keys = [item["factor_key"] for item in second["items"]]
        self.assertFalse(set(first_keys) & set(second_keys))

    def test_rank_and_sort_are_stable(self):
        first = search_factors(q="rsi")
        second = search_factors(q="rsi")
        keys = [item["factor_key"] for item in first["items"]]
        self.assertEqual(keys[0], "rsi")
        self.assertEqual(keys, [item["factor_key"] for item in second["items"]])
        self.assertIn("pro_rsi_6", keys)
        self.assertLess(keys.index("rsi"), keys.index("pro_rsi_6"))


class FactorCatalogGroupTests(unittest.TestCase):
    def test_groups_are_rule_based_not_hardcoded_members(self):
        groups = {item["group_key"]: item for item in list_factor_groups()}
        self.assertIn("tech", groups)
        self.assertIn("category", groups["tech"]["match"])
        self.assertNotIn("members", groups["tech"])
        self.assertEqual(parse_factor_group_ref("factor_group:tech"), "tech")
        self.assertEqual(get_factor_group("factor_group:value")["group_key"], "value")

    def test_resolve_group_members_from_category_rule(self):
        tech = resolve_factor_group("factor_group:tech")
        self.assertEqual(len(tech), 43)
        self.assertTrue(all(item["category"] == "技术" for item in tech))
        p0 = resolve_factor_group("p0")
        self.assertEqual(len(p0), 12)
        self.assertTrue(all(item["tier"] == "P0" for item in p0))

    def test_new_factor_is_automatically_reachable(self):
        catalog = load_factor_catalog()
        extra = {
            "factor_key": "new_ma_overlay",
            "display_name": "#新均线",
            "display_name_en": "#New MA",
            "description": "test overlay",
            "description_en": "test overlay",
            "category": "技术",
            "subcategory": "均线",
            "scope": "stock",
            "coverage": "daily",
            "tier": "P1",
            "enabled": True,
            "factor_type": "Technical",
            "source": "tushare",
            "aliases": ["新均线"],
            "aliases_en": ["new ma"],
            "intent_keywords": ["新均线"],
            "local_fallback": {"note": "test", "calc_type": "combo"},
        }
        tech = resolve_factor_group("tech", catalog=[*catalog, extra])
        ma = resolve_factor_group("factor_group:ma", catalog=[*catalog, extra])
        self.assertIn("new_ma_overlay", {item["factor_key"] for item in tech})
        self.assertIn("new_ma_overlay", {item["factor_key"] for item in ma})
        self.assertEqual(len(tech), 44)


if __name__ == "__main__":
    unittest.main()
