"""Single-shot /ext/v1/analyze executor: structure, safety and prompt contract."""

from __future__ import annotations

import os
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.agent_harness import AgentHarnessResult, AgentRunIdentity
from app.agent_runtime import run_agent
from app.agent_types import AgentResult
from myfund_legacy.ext_analyze import (
    ANALYSIS_SYSTEM_PROMPT,
    DISCLAIMER,
    AnalysisTarget,
    _search_catalog,
    _search_name,
    build_analysis_messages,
    resolve_analysis_target,
    run_analysis,
    select_brief_outline,
)

SNAPSHOT = {
    "last": 1688.0,
    "prev_close": 1667.16,
    "change_percent": 1.25,
    "price_source": "daily",
    "ma5": 1670.0,
    "ma10": 1660.0,
    "ma20": 1650.0,
    "ma60": 1600.0,
    "price_vs_ma20": "above",
    "ma_align": "golden",
    "ma5_cross_ma20": "none",
    "vol": 12345.0,
    "vol_ma5": 10000.0,
    "vol_ratio_5d": 1.23,
    "vol_state": "normal",
    "macd_dif": 12.34,
    "macd_dea": 10.0,
    "macd_hist": 4.68,
    "macd_cross": "golden",
    "kdj_k": 78.1,
    "kdj_d": 70.2,
    "kdj_j": 93.9,
    "kdj_cross": "none",
    "rsi6": 71.0,
    "rsi14": 62.3,
    "boll_upper": 1720.0,
    "boll_mid": 1650.0,
    "boll_lower": 1580.0,
    "boll_pos": "inside",
    "boll_break": "none",
    "turnover_rate": 0.35,
    "volume_ratio": 1.1,
    "pe_ttm": 22.5,
    "pe": 23.0,
    "pb": 7.2,
    "total_mv": 210000000.0,
    "name": "贵州茅台",
    "as_of": "2026-09-22T10:00:00+08:00",
    "adj": "qfq",
}
_GUIDE_PATH = Path(__file__).resolve().parents[2] / "invstbot" / "STOCK_ANALYSIS_GUIDE.md"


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
            patch("myfund_legacy.ext_analyze._entities_from_catalog", return_value=[])
        )
        self.search = self.enterContext(
            patch("myfund_legacy.ext_analyze._search_name", return_value=[])
        )
        self.snapshot = self.enterContext(
            patch("myfund_legacy.ext_analyze.fetch_min_snapshot", return_value=dict(SNAPSHOT))
        )
        self.harness = self.enterContext(
            patch(
                "app.agent_harness.execute_async_agent_run",
                new_callable=AsyncMock,
            )
        )
        self.harness.return_value = AgentHarnessResult(
            identity=AgentRunIdentity.create(
                surface="chat",
                mode="single",
                role="invest",
                backend="test",
            ),
            result=AgentResult(
                answer=(
                    "结论：贵州茅台现价1688.00元，短线偏强。"
                    "依据：涨跌幅1.25%，站上20日均线。"
                    "风险提示：高位波动，注意回撤。"
                )
            ),
            context={},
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
        self.harness.assert_awaited_once()
        spec = self.harness.await_args.args[0]
        self.assertEqual(spec.identity.mode.value, "adaptive")
        self.assertIs(self.harness.await_args.kwargs["run_single"], run_agent)
        self.assertEqual(
            self.harness.await_args.kwargs["run_orchestrated"].__name__,
            "run_orchestrated_chat",
        )
        decision = self.harness.await_args.kwargs["select_mode"](spec)
        self.assertEqual(decision.effective_mode.value, "single")
        self.snapshot.assert_called_once()

    def test_unresolved_target_returns_readable_hint(self):
        result = run_analysis("今天天气怎么样")

        self.assertEqual(result["symbol"], None)
        self.assertEqual(result["name"], None)
        self.assertEqual(result["disclaimer"], DISCLAIMER)
        self.assertIn("没能确定要分析哪只股票", result["answer"])
        self.assertIn("600519", result["answer"])
        self.harness.assert_not_called()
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
        self.harness.assert_not_called()

    def test_missing_data_is_marked_and_not_invented(self):
        self.snapshot.return_value = {
            "name": "贵州茅台",
            "last": None,
            "change_percent": None,
            "ma20": None,
            "price_vs_ma20": None,
        }
        self.harness.side_effect = RuntimeError("llm down")

        result = run_analysis("分析 600519")
        messages = self._messages_for_missing()

        self.assertEqual(result["symbol"], "600519.SH")
        self.assertIn("未核实/数据缺失", result["answer"])
        self.assertIn("因子与市场分位", result["answer"])
        self.assertIn("资金与筹码", result["answer"])
        self.assertIn("财务与基本面", result["answer"])
        self.assertNotIn("1688", result["answer"])
        self.assertNotRegex(result["answer"], r"(?<![0-9])1[5-9]\d{2}(?:\.\d+)?\s*元")
        user = messages[1]["content"]
        self.assertIn("未核实/数据缺失", user)
        self.assertIn("现价", user)
        self.assertIn("MACD快线", user)
        self.assertIn("因子与市场分位", user)
        self.assertIn("资金与筹码", user)
        self.assertIn("财务与基本面", user)
        self.assertNotIn("1688.00 元", user)
        self.assertNotIn("MACD快线：0", user)
        self.assertNotRegex(user, r"MACD快线：0(?:\.0+)?")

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
            "结论",
            "依据",
            "失效",
            "关注",
            "观察",
            "回避",
            "事实",
            "推断",
            "带单位",
            "禁止输出字段代码",
            "内部路径",
            "表名",
            "未核实/数据缺失",
            "不得编造",
            "不是研报",
            "不要写成买入",
        ):
            self.assertIn(token, system)
        for banned in ("300字", "一句话结论", "2到3条"):
            self.assertNotIn(banned, system)
            self.assertNotIn(banned, user)
        self.assertIn("用户问题：帮我分析一下茅台", user)
        self.assertIn("贵州茅台（600519.SH）", user)
        self.assertIn("现价：1688.00 元", user)
        self.assertIn("涨跌幅：1.25%", user)
        self.assertIn("10日均线：1660.00 元", user)
        self.assertIn("60日均线：1600.00 元", user)
        self.assertIn("站上", user)
        self.assertIn("MACD快线：12.34 元", user)
        self.assertIn("MACD信号线：10.00 元", user)
        self.assertIn("MACD柱：4.68 元", user)
        self.assertIn("金叉", user)
        self.assertIn("随机指标K：78.10", user)
        self.assertIn("随机指标D：70.20", user)
        self.assertIn("随机指标J：93.90", user)
        self.assertIn("布林上轨：1720.00 元", user)
        self.assertIn("布林中轨：1650.00 元", user)
        self.assertIn("布林下轨：1580.00 元", user)
        self.assertIn("处在上下轨之间", user)
        self.assertIn("市盈率TTM：22.50 倍", user)
        self.assertIn("市净率：7.20 倍", user)
        self.assertIn("总市值：210000000.00 万元", user)
        self.assertIn("换手率：0.35%", user)
        self.assertIn("量比：1.10 倍", user)
        self.assertIn("成交量：12345.00 手", user)
        self.assertIn("前复权", user)
        self.assertIn("最近收盘", user)
        self.assertIn("因子与市场分位", user)
        self.assertNotIn("price_vs_ma20", user)
        self.assertNotIn("macd_cross", user)
        self.assertNotIn("macd_dif", user)
        self.assertNotIn("kdj_k", user)
        self.assertNotIn("boll_upper", user)
        self.assertNotIn("pe_ttm", user)
        self.assertNotIn("total_mv", user)
        self.assertNotIn("change_percent", user)
        self.assertNotIn("qfq", user)
        self.assertNotIn("/api/", user)
        self.assertNotIn("tushare", user.lower())
        self.assertNotIn("daily-basic", user.lower())
        self.assertNotIn("templates/task_scripts", user)

    def test_hk_volume_is_not_labeled_as_a_share_hands(self):
        target = AnalysisTarget("00700.HK", "腾讯控股", "HK", "equity")
        data = dict(SNAPSHOT)
        data["vol"] = 1000.0
        user = build_analysis_messages("分析腾讯", target, data)[1]["content"]

        self.assertIn("成交量：1000.00 百股", user)
        self.assertNotIn("成交量：1000.00 手", user)

    def test_question_selects_framework_excerpt_not_full_guide(self):
        guide = _GUIDE_PATH.read_text(encoding="utf-8")
        generic = select_brief_outline("帮我分析一下茅台")
        valued = select_brief_outline("贵州茅台现在贵不贵")
        dropped = select_brief_outline("贵州茅台为什么跌")

        self.assertIn("来源直接支持的信息", generic)
        self.assertIn("推断", generic)
        self.assertIn("关注", generic)
        self.assertIn("观察", generic)
        self.assertIn("回避", generic)
        self.assertIn("失效", generic)
        self.assertIn("触发条件", generic)
        self.assertIn("不得写成 0", generic)
        self.assertIn("技术面和资金面只描述市场状态", generic)
        self.assertIn("不要用单日涨跌替代中长期判断", generic)
        self.assertNotIn("只有 A 股才有值", generic)
        self.assertNotIn("技术指标滞后于价格", generic)
        self.assertNotIn("控股股东、实际控制人、前十大股东和一致行动关系", generic)
        self.assertNotIn("ADR 注明 ADS 与普通股比例", generic)
        self.assertNotIn("/api/", generic)
        self.assertNotIn("tushare", generic.lower())
        self.assertLess(len(generic), len(guide) // 3)
        self.assertLessEqual(len(generic), 2400)
        self.assertIn("只有 A 股才有值", valued)
        self.assertNotIn("技术指标滞后于价格", valued)
        self.assertIn("技术指标滞后于价格", dropped)
        self.assertNotIn("只有 A 股才有值", dropped)
        self.assertLess(len(valued), len(guide) // 3)
        self.assertLess(len(dropped), len(guide) // 3)

    def test_fallback_brief_keeps_numbers_and_invalidation(self):
        self.harness.side_effect = RuntimeError("llm down")

        result = run_analysis("分析 600519")
        answer = result["answer"]

        self.assertIn("结论", answer)
        self.assertIn("依据", answer)
        self.assertIn("失效", answer)
        self.assertIn("事实", answer)
        self.assertIn("推断", answer)
        self.assertIn("1688.00", answer)
        self.assertIn("12.34", answer)
        self.assertIn("22.50", answer)
        self.assertIn("未核实/数据缺失", answer)
        self.assertIn("因子与市场分位", answer)
        self.assertNotIn("买入", answer)
        self.assertNotIn("卖出", answer)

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
        self.enterContext(patch("myfund_legacy.ext_analyze.get_conn", return_value=conn))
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
            patch("myfund_legacy.ext_analyze.get_conn", side_effect=RuntimeError("db down")),
            patch(
                "app.agent_tools._h_stock_search",
                return_value='{"items": [{"ts_code": "600519.SH", "name": "贵州茅台"}]}',
            ) as upstream,
            self.assertLogs("myfund_legacy.ext_analyze", level="WARNING"),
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
