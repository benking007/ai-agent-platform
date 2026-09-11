"""Market-wide factor_screen routing vs single-name factor_insight hints."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.factor_catalog import (
    detect_factor_intent,
    detect_residual_realtime_conditions,
    extract_factor_mentions,
    factor_only_plan,
    inject_factor_tool_hint,
)


class FactorCatalogRoutingTests(unittest.TestCase):
    def test_all_injected_hints_include_internal_routing_footnote(self):
        footnote = "（内部路由提示，仅供执行参考，勿在回复中复述本段内容。）"
        for query in (
            "茅台的回购比例是多少",
            "茅台的#回购比例是多少",
            "全面分析茅台的#回购比例",
            "最近哪些股票回购比例最高",
            "筛选现金流增速高且量比大于2的股票",
        ):
            with self.subTest(query=query):
                hint = inject_factor_tool_hint(query)
                self.assertIn("勿在回复中复述", hint)
                self.assertTrue(hint.endswith(footnote))
                self.assertEqual(hint.count(footnote), 1)

    def test_messages_without_factor_intent_do_not_get_footnote(self):
        for message in ("你好，请介绍一下你自己", "筛选量比大于2的股票"):
            with self.subTest(message=message):
                self.assertEqual(inject_factor_tool_hint(message), message)

    def test_repeated_injection_preserves_single_footnote(self):
        for query in (
            "茅台的回购比例是多少",
            "茅台的#回购比例是多少",
            "最近哪些股票回购比例最高",
        ):
            with self.subTest(query=query):
                hint = inject_factor_tool_hint("请分析", routing_message=query)
                repeated = inject_factor_tool_hint(hint, routing_message=query)
                self.assertEqual(repeated, hint)
                self.assertEqual(repeated.count("勿在回复中复述"), 1)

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

    def test_mixed_factor_and_realtime_condition_is_not_swallowed(self):
        query = "筛选现金流增速高且量比大于2的股票"
        clues = detect_factor_intent(query)
        self.assertEqual([item["factor_key"] for item in clues], ["yoy_ocf"])
        self.assertEqual(
            detect_residual_realtime_conditions(query, clues),
            ["量比"],
        )
        hint = inject_factor_tool_hint(query)
        self.assertIn("【全市场筛选提示】", hint)
        self.assertIn("混合请求需分步执行", hint)
        self.assertIn("不支持叠加", hint)
        self.assertIn("stock_screen", hint)
        self.assertNotIn(f'factor_screen(query="{query}")', hint)
        self.assertNotIn("按其数值/分位排序取候选", hint)

    def test_pure_single_factor_screen_hint_is_unchanged(self):
        query = "筛选现金流增速高的股票"
        self.assertEqual(
            detect_residual_realtime_conditions(query, detect_factor_intent(query)), []
        )
        hint = inject_factor_tool_hint(query)
        self.assertIn("【全市场筛选提示】", hint)
        self.assertIn(f'factor_screen(query="{query}")', hint)
        self.assertNotIn("混合请求需分步执行", hint)

    def test_gold_crowding_intent_is_market_level_not_factor_insight(self):
        query = "黄金拥挤度怎么样"
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent(query)],
            ["gold_crowding"],
        )
        hint = inject_factor_tool_hint(query)
        self.assertIn("【因子建议】", hint)
        self.assertIn("市场级因子", hint)
        self.assertIn("gold_crowding", hint)
        self.assertIn("fin_data_query", hint)
        self.assertIn("/api/v1/composite/gold-factors", hint)
        self.assertIn('params={"factor":"gold_crowding"}', hint)
        self.assertNotIn("factor_insight(ts_code", hint)
        self.assertNotIn("【全市场筛选提示】", hint)

    def test_gold_crowding_hashtag_is_market_level_not_factor_insight(self):
        query = "#黄金拥挤度"
        self.assertEqual(
            [item["factor_key"] for item in extract_factor_mentions(query)],
            ["gold_crowding"],
        )
        hint = inject_factor_tool_hint(query)
        self.assertIn("【#因子路由提示】", hint)
        self.assertIn("市场级因子", hint)
        self.assertIn("fin_data_query", hint)
        self.assertIn("/api/v1/composite/gold-factors", hint)
        self.assertNotIn("factor_insight(ts_code", hint)

    def test_gold_hashtag_with_stock_name_still_avoids_factor_insight(self):
        query = "#黄金拥挤度 贵州茅台怎么样"
        self.assertEqual(
            [item["factor_key"] for item in extract_factor_mentions(query)],
            ["gold_crowding"],
        )
        hint = inject_factor_tool_hint(query)
        self.assertIn("市场级因子", hint)
        self.assertIn("fin_data_query", hint)
        self.assertIn('params={"factor":"gold_crowding"}', hint)
        self.assertNotIn("factor_insight(ts_code", hint)

    def test_mixed_gold_and_regular_factor_hints_coexist(self):
        query = "#黄金拥挤度 #EP因子 茅台怎么样"
        mentions = extract_factor_mentions(query)
        self.assertEqual(
            [item["factor_key"] for item in mentions],
            ["gold_crowding", "earnings_to_price"],
        )
        hint = inject_factor_tool_hint(query)
        self.assertIn("市场级因子", hint)
        self.assertIn("fin_data_query", hint)
        self.assertIn("gold_crowding", hint)
        self.assertIn("factor_insight(ts_code, factors=[earnings_to_price])", hint)
        self.assertIn("#EP因子→earnings_to_price", hint)

    def test_gold_only_market_screen_does_not_use_factor_screen(self):
        query = "哪些股票黄金拥挤度最高"
        hint = inject_factor_tool_hint(query)
        self.assertIn("市场级因子", hint)
        self.assertIn("fin_data_query", hint)
        self.assertNotIn("factor_insight(ts_code", hint)
        self.assertNotIn("factor_screen", hint)


class FactorOnlyPlanTests(unittest.TestCase):
    def test_all_gold_uses_fin_data_query(self):
        mentions = extract_factor_mentions("#黄金定价锚 看看黄金走势现在在跟什么？")
        allowlist, extra = factor_only_plan(mentions)
        self.assertEqual([item["factor_key"] for item in mentions], ["gold_anchoring"])
        self.assertEqual(allowlist, ["fin_data_query"])
        self.assertIn("仅调用 fin_data_query", extra)
        self.assertIn("/api/v1/composite/gold-factors", extra)
        self.assertIn('params={"factor": "<key>"}', extra)
        self.assertIn("value/percentile/state/note/as_of", extra)
        self.assertIn("不得编造 ts_code", extra)
        self.assertIn("不得走证券级点查工具", extra)
        self.assertIn("不得扩展为深度研究", extra)
        self.assertNotIn("factor_insight", extra)

    def test_mixed_gold_and_regular_keeps_both_tools(self):
        mentions = extract_factor_mentions("#黄金定价锚 #EP因子")
        allowlist, extra = factor_only_plan(mentions)
        self.assertEqual(
            [item["factor_key"] for item in mentions],
            ["gold_anchoring", "earnings_to_price"],
        )
        self.assertEqual(allowlist, ["factor_insight", "fin_data_query"])
        self.assertIn("普通因子必须直接调用且仅对其调用 factor_insight", extra)
        self.assertIn("黄金因子必须直接调用且仅对其调用 fin_data_query", extra)
        self.assertIn("/api/v1/composite/gold-factors", extra)
        self.assertIn("轻量查询", extra)
        self.assertIn("不得扩展为深度研究", extra)

    def test_all_regular_keeps_factor_insight_copy(self):
        mentions = extract_factor_mentions("#PEG5Y因子 #EP因子")
        allowlist, extra = factor_only_plan(mentions)
        self.assertEqual(
            [item["factor_key"] for item in mentions],
            ["pegh5", "earnings_to_price"],
        )
        self.assertEqual(allowlist, ["factor_insight"])
        self.assertIn("必须直接调用且仅调用 factor_insight", extra)
        self.assertIn("current、pct_rank_market、as_of、note 和 signal", extra)
        self.assertIn("不得改用 fin_data_query 拉取全市场长表", extra)
        self.assertIn("不得扩展为深度研究", extra)

    def test_all_silver_uses_fin_data_query(self):
        mentions = extract_factor_mentions("#银因子 现在白银资金在进还是出？")
        allowlist, extra = factor_only_plan(mentions)
        self.assertEqual(
            [item["factor_key"] for item in mentions], ["silver_etf_flow"]
        )
        self.assertEqual(allowlist, ["fin_data_query"])
        self.assertIn("仅调用 fin_data_query", extra)
        self.assertIn("/api/v1/composite/silver-factors", extra)
        self.assertIn('params={"factor": "<key>"}', extra)
        self.assertIn("value/percentile/state/note/as_of", extra)
        self.assertIn("不得编造 ts_code", extra)
        self.assertIn("不得走证券级点查工具", extra)
        self.assertIn("不得扩展为深度研究", extra)
        self.assertNotIn("factor_insight", extra)
        self.assertNotIn("/api/v1/composite/gold-factors", extra)

    def test_mixed_silver_and_regular_keeps_both_tools(self):
        mentions = extract_factor_mentions("#银因子 #EP因子")
        allowlist, extra = factor_only_plan(mentions)
        self.assertEqual(
            [item["factor_key"] for item in mentions],
            ["silver_etf_flow", "earnings_to_price"],
        )
        self.assertEqual(allowlist, ["factor_insight", "fin_data_query"])
        self.assertIn("普通因子必须直接调用且仅对其调用 factor_insight", extra)
        self.assertIn("银因子必须直接调用且仅对其调用 fin_data_query", extra)
        self.assertIn("/api/v1/composite/silver-factors", extra)
        self.assertIn("轻量查询", extra)
        self.assertIn("不得扩展为深度研究", extra)


class SilverFactorHintTests(unittest.TestCase):
    def test_silver_hashtag_is_market_level_not_factor_insight(self):
        query = "#银因子"
        self.assertEqual(
            [item["factor_key"] for item in extract_factor_mentions(query)],
            ["silver_etf_flow"],
        )
        hint = inject_factor_tool_hint(query)
        self.assertIn("【#因子路由提示】", hint)
        self.assertIn("市场级因子", hint)
        self.assertIn("fin_data_query", hint)
        self.assertIn("/api/v1/composite/silver-factors", hint)
        self.assertIn('params={"factor":"silver_etf_flow"}', hint)
        self.assertNotIn("factor_insight(ts_code", hint)
        self.assertNotIn("/api/v1/composite/gold-factors", hint)

    def test_silver_intent_is_market_level_not_factor_insight(self):
        query = "SLV流量怎么样"
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent(query)],
            ["silver_etf_flow"],
        )
        hint = inject_factor_tool_hint(query)
        self.assertIn("【因子建议】", hint)
        self.assertIn("市场级因子", hint)
        self.assertIn("silver_etf_flow", hint)
        self.assertIn("fin_data_query", hint)
        self.assertIn("/api/v1/composite/silver-factors", hint)
        self.assertNotIn("factor_insight(ts_code", hint)

    def test_mixed_silver_and_regular_factor_hints_coexist(self):
        query = "#银因子 #EP因子 茅台怎么样"
        mentions = extract_factor_mentions(query)
        self.assertEqual(
            [item["factor_key"] for item in mentions],
            ["silver_etf_flow", "earnings_to_price"],
        )
        hint = inject_factor_tool_hint(query)
        self.assertIn("市场级因子", hint)
        self.assertIn("fin_data_query", hint)
        self.assertIn("silver_etf_flow", hint)
        self.assertIn("factor_insight(ts_code, factors=[earnings_to_price])", hint)

    def test_silver_only_market_screen_does_not_use_factor_screen(self):
        query = "哪些股票银因子最高"
        hint = inject_factor_tool_hint(query)
        self.assertIn("市场级因子", hint)
        self.assertIn("fin_data_query", hint)
        self.assertIn("/api/v1/composite/silver-factors", hint)
        self.assertNotIn("factor_insight(ts_code", hint)
        self.assertNotIn("factor_screen", hint)


if __name__ == "__main__":
    unittest.main()
