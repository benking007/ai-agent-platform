"""Single-shot /ext/v1/analyze executor: structure, safety and prompt contract."""

from __future__ import annotations

import os
import sqlite3
import unittest
from unittest.mock import patch

from app.ext_analyze import (
    ANALYSIS_SYSTEM_PROMPT,
    DISCLAIMER,
    AnalysisTarget,
    _search_catalog,
    _search_name,
    build_analysis_messages,
    resolve_analysis_target,
    run_analysis,
)

SNAPSHOT = {
    "last": 1688.0,
    "change_percent": 1.25,
    "ma5": 1670.0,
    "ma20": 1650.0,
    "price_vs_ma20": "above",
    "ma_align": "golden",
    "macd_cross": "golden",
    "vol_state": "normal",
    "rsi14": 62.3,
    "name": "贵州茅台",
    "as_of": "2026-09-22T10:00:00+08:00",
}


class ExtAnalyzeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (
            os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
            or os.environ.get("DB_ENGINE") != "mysql"
        ):
            raise AssertionError("Use run_tests.sh against myfund_test_local only")

    def setUp(self):
        self.catalog = self.enterContext(
            patch("app.ext_analyze._entities_from_catalog", return_value=[])
        )
        self.search = self.enterContext(
            patch("app.ext_analyze._search_name", return_value=[])
        )
        self.snapshot = self.enterContext(
            patch("app.ext_analyze.fetch_min_snapshot", return_value=dict(SNAPSHOT))
        )
        self.llm = self.enterContext(
            patch(
                "app.ext_analyze._invoke_llm",
                return_value=(
                    "结论：贵州茅台现价1688.00元，短线偏强。"
                    "依据：涨跌幅1.25%，站上20日均线。"
                    "风险提示：高位波动，注意回撤。"
                ),
            )
        )

    def test_run_analysis_returns_full_payload_and_disclaimer(self):
        result = run_analysis("帮我分析一下茅台", symbol="600519")

        self.assertEqual(
            set(result),
            {"answer", "symbol", "name", "generated_at", "disclaimer"},
        )
        self.assertTrue(result["answer"])
        self.assertEqual(result["symbol"], "600519.SH")
        self.assertEqual(result["name"], "贵州茅台")
        self.assertTrue(result["generated_at"])
        self.assertEqual(result["disclaimer"], DISCLAIMER)
        self.assertIn("不构成投资建议", result["disclaimer"])
        self.llm.assert_called_once()
        self.snapshot.assert_called_once()

    def test_unresolved_target_returns_readable_hint(self):
        result = run_analysis("今天天气怎么样")

        self.assertEqual(result["symbol"], None)
        self.assertEqual(result["name"], None)
        self.assertEqual(result["disclaimer"], DISCLAIMER)
        self.assertIn("没能确定要分析哪只股票", result["answer"])
        self.assertIn("600519", result["answer"])
        self.llm.assert_not_called()
        self.snapshot.assert_not_called()

    def test_ambiguous_name_search_asks_for_clarification(self):
        self.search.return_value = [
            AnalysisTarget("600519.SH", "贵州茅台", "A", "equity"),
            AnalysisTarget("600809.SH", "山西汾酒", "A", "equity"),
        ]

        result = run_analysis("帮我分析一下酒")

        self.assertIsNone(result["symbol"])
        self.assertIn("多个可能标的", result["answer"])
        self.assertIn("600519.SH", result["answer"])
        self.llm.assert_not_called()

    def test_missing_data_is_marked_and_not_invented(self):
        self.snapshot.return_value = {
            "name": "贵州茅台",
            "last": None,
            "change_percent": None,
            "ma20": None,
            "price_vs_ma20": None,
        }
        self.llm.side_effect = RuntimeError("llm down")

        result = run_analysis("分析 600519")
        messages = self._messages_for_missing()

        self.assertEqual(result["symbol"], "600519.SH")
        self.assertIn("未核实/数据缺失", result["answer"])
        self.assertNotIn("1688", result["answer"])
        self.assertNotRegex(result["answer"], r"(?<![0-9])1[5-9]\d{2}(?:\.\d+)?\s*元")
        user = messages[1]["content"]
        self.assertIn("未核实/数据缺失", user)
        self.assertIn("现价", user)
        self.assertNotIn("1688.00 元", user)

    def test_prompt_includes_style_constraints_and_human_labels(self):
        target = AnalysisTarget("600519.SH", "贵州茅台", "A", "equity")
        messages = build_analysis_messages("帮我分析一下茅台", target, SNAPSHOT)

        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")
        system = messages[0]["content"]
        user = messages[1]["content"]
        self.assertEqual(system, ANALYSIS_SYSTEM_PROMPT)
        for token in (
            "只用中文",
            "说人话",
            "300字",
            "一句话结论",
            "风险提示",
            "数值必须带单位",
            "禁止输出字段代码",
            "内部路径",
            "未核实/数据缺失",
            "不得编造",
        ):
            self.assertIn(token, system)
        self.assertIn("用户问题：帮我分析一下茅台", user)
        self.assertIn("贵州茅台（600519.SH）", user)
        self.assertIn("现价：1688.00 元", user)
        self.assertIn("涨跌幅：1.25%", user)
        self.assertIn("站上", user)
        self.assertNotIn("price_vs_ma20", user)
        self.assertNotIn("macd_cross", user)
        self.assertNotIn("change_percent", user)
        self.assertNotIn("/api/", user)
        self.assertNotIn("templates/task_scripts", user)

    def test_explicit_symbol_wins_over_question_text(self):
        result = run_analysis("帮我分析一下茅台", symbol="000001.SZ")

        self.assertEqual(result["symbol"], "000001.SZ")
        self.snapshot.assert_called_once_with("000001.SZ", "A")

    def test_question_extracts_code_via_identity_resolver(self):
        target = resolve_analysis_target("代码：【600519】帮我看看")

        self.assertIsInstance(target, AnalysisTarget)
        self.assertEqual(target.symbol, "600519.SH")
        self.search.assert_not_called()

    def test_name_query_reuses_existing_search(self):
        self.search.return_value = [
            AnalysisTarget("600519.SH", "贵州茅台", "A", "equity", "stock_search")
        ]

        target = resolve_analysis_target("帮我分析一下茅台")

        self.assertEqual(target.symbol, "600519.SH")
        self.assertEqual(target.name, "贵州茅台")
        self.search.assert_called()
        queried = [call.args[0] for call in self.search.call_args_list]
        self.assertTrue(any("茅台" in item for item in queried))

    def _local_catalog(self, rows=()):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        conn.execute(
            "CREATE TABLE security_catalog "
            "(code TEXT, name TEXT, type TEXT, market TEXT, exchange TEXT, kw TEXT)"
        )
        conn.executemany("INSERT INTO security_catalog VALUES (?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
        self.enterContext(patch("app.ext_analyze.get_conn", return_value=conn))
        self.search.side_effect = _search_name

    def test_name_query_prefers_local_catalog(self):
        self._local_catalog([("600519", "贵州茅台", "stock", "CN", "XSHG", "")])
        with patch("app.agent_tools._h_stock_search") as upstream:
            target = resolve_analysis_target("帮我分析一下茅台")

        self.assertIsInstance(target, AnalysisTarget)
        self.assertEqual(target.symbol, "600519.SH")
        self.assertEqual(target.name, "贵州茅台")
        self.assertEqual(target.reason, "security_catalog")
        upstream.assert_not_called()

    def test_empty_catalog_falls_back_to_stock_search(self):
        self._local_catalog()
        with patch(
            "app.agent_tools._h_stock_search",
            return_value='{"items": [{"ts_code": "600519.SH", "name": "贵州茅台"}]}',
        ) as upstream:
            target = resolve_analysis_target("帮我分析一下茅台")

        self.assertIsInstance(target, AnalysisTarget)
        self.assertEqual(target.symbol, "600519.SH")
        self.assertEqual(target.name, "贵州茅台")
        self.assertEqual(target.reason, "stock_search")
        upstream.assert_awaited_once_with({"q": "茅台", "limit": 5})

    def test_catalog_failure_preserves_stock_search_fallback(self):
        self.search.side_effect = _search_name
        with (
            patch("app.ext_analyze.get_conn", side_effect=RuntimeError("db down")),
            patch(
                "app.agent_tools._h_stock_search",
                return_value='{"items": [{"ts_code": "600519.SH", "name": "贵州茅台"}]}',
            ) as upstream,
            self.assertLogs("app.ext_analyze", level="WARNING"),
        ):
            target = resolve_analysis_target("帮我分析一下茅台")

        self.assertEqual(target.symbol, "600519.SH")
        self.assertEqual(target.name, "贵州茅台")
        upstream.assert_awaited_once()

    def test_catalog_matches_code_name_and_keyword_in_priority_order(self):
        self._local_catalog(
            [
                ("600519", "贵州茅台", "stock", "CN", "XSHG", "apple"),
                ("MSFT", "Apple partner", "us", "US", "NASDAQ", ""),
                ("apple", "代码匹配", "us", "us", "nasdaq", ""),
            ]
        )

        targets = _search_catalog(" ApPlE ")

        self.assertEqual(
            [target.symbol for target in targets], ["APPLE", "MSFT", "600519.SH"]
        )

    def test_catalog_keeps_listed_funds_and_filters_unsupported_before_limit(self):
        self._local_catalog(
            [(f"00000{i}", "测试场外基金", "fund", "CN", "OF", "") for i in range(6)]
            + [
                ("000006", "测试未知基金", "fund", "CN", "", ""),
                ("000007.of", "测试场外后缀", "fund", "CN", "SH", ""),
                ("XAUUSD", "测试黄金", "metal", "GLOBAL", "", ""),
                ("510300.sh", "测试沪深300ETF", "fund", "cn", "sh", ""),
                ("159915", "测试创业板ETF", "fund", "CN", "SZ", ""),
                ("00700", "测试腾讯", "hk", "HK", "HKEX", ""),
            ]
        )

        targets = _search_catalog("测试")

        self.assertEqual(
            [(target.symbol, target.market, target.asset_kind) for target in targets],
            [
                ("00700.HK", "HK", "equity"),
                ("159915.SZ", "A", "etf"),
                ("510300.SH", "A", "etf"),
            ],
        )

    def _messages_for_missing(self):
        target = AnalysisTarget("600519.SH", "贵州茅台", "A", "equity")
        return build_analysis_messages(
            "分析 600519",
            target,
            {
                "name": "贵州茅台",
                "last": None,
                "change_percent": None,
                "ma20": None,
            },
        )


if __name__ == "__main__":
    unittest.main()
