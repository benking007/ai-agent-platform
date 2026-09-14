"""Bilingual factor-catalog fields and English lookup."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.factor_catalog import (  # noqa: E402
    detect_factor_intent,
    factor_lookup,
    load_factor_catalog,
    resolve_factor_requests,
)


class FactorCatalogBilingualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items = load_factor_catalog()
        cls.by_key = {item["factor_key"]: item for item in cls.items}

    def test_catalog_has_english_fields_for_every_seed_row(self):
        self.assertEqual(len(self.items), 131)
        for item in self.items:
            with self.subTest(factor_key=item["factor_key"]):
                self.assertTrue(str(item.get("display_name_en") or "").strip())
                self.assertTrue(str(item.get("description_en") or "").strip())
                aliases_en = item.get("aliases_en") or []
                self.assertIsInstance(aliases_en, list)
                self.assertGreaterEqual(len(aliases_en), 1)
                self.assertTrue(str(item["display_name"]).startswith("#"))
                self.assertTrue(str(item["display_name_en"]).startswith("#"))

    def test_chinese_lookup_recall_is_unchanged(self):
        self.assertEqual(factor_lookup("#EP因子")["factor_key"], "earnings_to_price")
        self.assertEqual(factor_lookup("布林带宽")["factor_key"], "bb_width")
        self.assertEqual(factor_lookup("均线多头排列")["factor_key"], "ma_bull_align")
        self.assertEqual(factor_lookup("#金叉强度")["factor_key"], "macd_golden_cross_days")
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent("茅台的回购比例是多少")],
            ["act_repurchase_ratio_90d"],
        )

    def test_english_display_name_alias_and_abbrev_hit_the_same_row(self):
        self.assertEqual(factor_lookup("bb width")["factor_key"], "bb_width")
        self.assertEqual(factor_lookup("BB Width")["factor_key"], "bb_width")
        self.assertEqual(
            factor_lookup("Bollinger Band Width")["factor_key"], "bb_width"
        )
        self.assertEqual(factor_lookup("golden cross")["factor_key"], "macd_golden_cross_days")
        self.assertEqual(
            factor_lookup("move average alignment")["factor_key"], "ma_bull_align"
        )
        self.assertEqual(
            factor_lookup("Moving Average Alignment")["factor_key"], "ma_bull_align"
        )
        self.assertEqual(factor_lookup("RSI")["factor_key"], "rsi")
        self.assertEqual(factor_lookup("Limit-Up Count")["factor_key"], "mkt_limit_up_cnt")
        self.assertEqual(
            factor_lookup("20-Day Limit-Up Count")["factor_key"],
            "heat_limit_up_cnt_20d",
        )

    def test_english_intent_phrases_resolve_without_blocking_chinese(self):
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent("watch bb width")],
            ["bb_width"],
        )
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent("any golden cross setup")],
            ["macd_golden_cross_days"],
        )
        resolved = resolve_factor_requests(
            ["bb width", "golden cross", "布林带宽"],
        )
        self.assertEqual(
            [item["factor_key"] for item in resolved],
            ["bb_width", "macd_golden_cross_days"],
        )


if __name__ == "__main__":
    unittest.main()
