"""财务比率硬路由与因子关键词解析。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.automation_orchestrator import _child_assignment_directives
from app.factor_screen_tool import resolve_factor_screen_query
from app.stock_screen_route import should_hard_route_stock_screen_to_factor


class StockScreenRouteTests(unittest.TestCase):
    def test_financial_ratios_route_and_haitong_presets_stay(self):
        for query in ("ROE最高", "净利润同比前20", "市现率最低", "PB最低", "现金流"):
            with self.subTest(query=query):
                self.assertTrue(should_hard_route_stock_screen_to_factor(query))
        for query in (
            "低市净率低市盈率",
            "箱体突破",
            "ROE最高且箱体突破",
            "市净率3-10",
            "净资产收益率连续3年5%-15%",
            "放量突破",
        ):
            with self.subTest(query=query):
                self.assertFalse(should_hard_route_stock_screen_to_factor(query))

    def test_routed_queries_resolve_one_factor(self):
        expected = {
            "ROE最高": "roe_ttm",
            "净利润同比前20": "yoy_net_profit",
            "市现率最低": "ocf_to_market",
            "PB最低": "book_to_market",
            "现金流": "ocf_to_market",
        }
        for query, factor_key in expected.items():
            with self.subTest(query=query):
                factor, matches = resolve_factor_screen_query(query)
                self.assertIsNotNone(factor)
                self.assertEqual(factor["factor_key"], factor_key)
                self.assertEqual(matches, [])

    def test_scheduled_child_is_told_not_to_probe_empty_watchlist_endpoints(self):
        text = _child_assignment_directives(
            {"objective": "每天 08:30 盘前看自选"},
            SimpleNamespace(tool_groups=None),
        )
        self.assertIn("/api/v1/findata/raw/p_get", text)
        self.assertIn("/api/v1/composite/watchlist-calendar", text)
        self.assertIn("不要传空 params", text)
        self.assertIn("myfunds_list", text)


if __name__ == "__main__":
    unittest.main()
