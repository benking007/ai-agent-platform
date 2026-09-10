"""Market-wide factor_screen routing vs single-name factor_insight hints."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.factor_catalog import detect_factor_intent, inject_factor_tool_hint


class FactorCatalogRoutingTests(unittest.TestCase):
    def test_repurchase_ratio_outranks_amount_keyword(self):
        self.assertEqual(
            [
                item["factor_key"]
                for item in detect_factor_intent("哪些股票回购比例最高")
            ],
            ["act_repurchase_ratio_90d"],
        )
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent("回购金额")],
            ["act_repurchase_amt_90d"],
        )

    def test_market_wide_repurchase_ratio_routes_to_factor_screen(self):
        query = "最近哪些股票回购比例最高"
        hint = inject_factor_tool_hint(query)
        self.assertIn("【全市场筛选提示】", hint)
        self.assertIn("factor_screen", hint)
        self.assertIn("act_repurchase_ratio_90d", hint)
        self.assertIn(f'factor_screen(query="{query}")', hint)
        self.assertNotIn("优先调用 factor_insight", hint)

    def test_dividend_yield_top_n_routes_to_factor_screen(self):
        hint = inject_factor_tool_hint("按股息率排名前 20")
        self.assertIn("【全市场筛选提示】", hint)
        self.assertIn("factor_screen", hint)
        self.assertIn("act_div_yield", hint)
        self.assertNotIn("优先调用 factor_insight", hint)

    def test_single_name_repurchase_ratio_keeps_factor_insight(self):
        hint = inject_factor_tool_hint("茅台的回购比例是多少")
        self.assertIn("【因子建议】", hint)
        self.assertIn("factor_insight", hint)
        self.assertIn("act_repurchase_ratio_90d", hint)
        self.assertNotIn("【全市场筛选提示】", hint)
        self.assertNotIn("factor_screen", hint)

    def test_single_name_highest_comparison_is_not_market_screen(self):
        hint = inject_factor_tool_hint("茅台回购比例最高吗")
        self.assertIn("【因子建议】", hint)
        self.assertIn("factor_insight", hint)
        self.assertNotIn("【全市场筛选提示】", hint)

    def test_broad_research_exemption_stays_silent(self):
        message = "帮我全面研究一下茅台"
        self.assertEqual(inject_factor_tool_hint(message), message)

    def test_hint_markers_are_idempotent(self):
        for marker in ("【全市场筛选提示】", "【因子建议】", "【#因子路由提示】"):
            message = f"最近哪些股票回购比例最高\n\n{marker}已注入"
            with self.subTest(marker=marker):
                self.assertEqual(inject_factor_tool_hint(message), message)


if __name__ == "__main__":
    unittest.main()
