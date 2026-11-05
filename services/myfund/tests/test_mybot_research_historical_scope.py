"""Historical market questions retain their event, sample and return contract.

These pure specification checks read the local asset registry only; they do
not run models, tools, browsers or database queries.
"""
from datetime import datetime
import unittest
from zoneinfo import ZoneInfo

from app.mybot_research import build_research_spec, classify_research_intent


NOW = datetime(2026, 11, 5, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
ELECTION_QUESTION = "深度分析下，历史上美国中期选举中，总统同时失去参众两院的情况下，之后两年美股、黄金的{}"


class HistoricalResearchScopeTests(unittest.TestCase):
    def test_original_question_and_synonym_keep_the_historical_comparison_contract(self):
        for outcome in ("走势", "表现"):
            prompt = ELECTION_QUESTION.format(outcome)
            with self.subTest(outcome=outcome):
                intent = classify_research_intent(prompt)
                self.assertEqual(intent.mode, "deep")
                self.assertTrue(intent.requires_research)
                spec = build_research_spec(prompt, now=NOW)
                self.assertEqual(spec.horizon, "之后两年")
                questions = "\n".join(spec.questions)
                for required in ("历史样本与事件条件", "资产表现与观察窗口", "比较口径与样本局限", "反证"):
                    self.assertIn(required, questions)
                for irrelevant in ("商业模式与竞争", "经营驱动与财报质量", "预期与估值", "价格量能验证"):
                    self.assertNotIn(irrelevant, questions)
                self.assertIn("只读研究", "\n".join(spec.evidence_contract))
                self.assertIn("来源披露日期不得晚于本轮 as_of", "\n".join(spec.evidence_contract))

    def test_numeric_event_window_and_explicit_information_cutoff_are_preserved(self):
        spec = build_research_spec("截至2020-12-31，深度研究历次美国大选后2年黄金表现", now=NOW)
        self.assertEqual(spec.horizon, "后2年")
        self.assertEqual(spec.as_of[:10], "2020-12-31")
        self.assertEqual(spec.cutoff_status, "explicit")
        self.assertIn("历史样本与事件条件", "\n".join(spec.questions))

    def test_explicit_company_questions_within_an_event_study_remain_required(self):
        spec = build_research_spec("深度研究历次美国大选后美股公司的利润和估值变化", now=NOW)
        questions = "\n".join(spec.questions)
        self.assertIn("历史样本与事件条件", questions)
        self.assertIn("经营驱动与财报质量", questions)
        self.assertIn("预期与估值", questions)

    def test_current_events_and_company_elections_do_not_become_historical_market_studies(self):
        for prompt in ("分析明天美国中期选举对美股的影响", "分析历史上公司董事会选举后股票表现",
                       "美股刚创历史新高；深度分析明天美国中期选举后两年美股和黄金可能的表现"):
            with self.subTest(prompt=prompt):
                spec = build_research_spec(prompt, now=NOW)
                self.assertNotIn("历史样本与事件条件", "\n".join(spec.questions))
        spec = build_research_spec("分析明天美国中期选举对美股的影响", now=NOW)
        self.assertEqual(spec.horizon, "明天")

    def test_existing_company_depth_topics_and_investment_horizons_are_unchanged(self):
        spec = build_research_spec("深度分析600519中期走势与买点", symbols=["600519"], now=NOW)
        self.assertEqual(spec.horizon, "中期")
        self.assertIn("交易与事件", "\n".join(spec.questions))
        spec = build_research_spec("研究AAPL未来2年利润和估值", symbols=["AAPL"], now=NOW)
        self.assertEqual(spec.horizon, "未来2年")
        self.assertIn("经营驱动与财报质量", "\n".join(spec.questions))
        self.assertIn("预期与估值", "\n".join(spec.questions))
        spec = build_research_spec("深度分析600519", symbols=["600519"], now=NOW)
        for required in ("商业模式与竞争", "经营驱动与财报质量", "预期与估值"):
            self.assertIn(required, "\n".join(spec.questions))


if __name__ == "__main__":
    unittest.main()
