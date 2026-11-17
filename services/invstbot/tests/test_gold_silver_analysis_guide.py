"""Gold-silver analysis guide registration and report-contract tests."""

from __future__ import annotations

import unittest
from pathlib import Path

from app.asset_registry import AssetRegistry, get_asset_registry
from app.guides_files import GUIDES_DIR, guide_report_contract, guide_report_modules

ROOT = Path(__file__).resolve().parents[1]
GUIDE_FILE = "skills/gold-silver-analysis/SKILL.md"
GUIDE_TYPE = "gold_silver_analysis"
EXPECTED_MODULES = (
    ("A", "因子快照"),
    ("B", "结论"),
    ("C", "操作框架"),
    ("D", "风险提示"),
    ("E", "近 7 日消息面与数据面"),
    ("F", "黄金单边视角"),
    ("G", "白银单边视角"),
)
STATUS_WORDS = ("满足条件", "接近满足", "不满足条件")
CONDITION_NAMES = ("金银比偏贵", "白银资金流入", "黄金未过度拥挤")
BANNED_OUTPUT_LEAKS = (
    "gold_gsr",
    "silver_etf_flow",
    "gold_crowding",
    "gold_anchoring",
    "gold_sge_premium",
    "gold_etf_entry",
    "gold_smart_money",
    "readiness",
    "read_guide",
    "caveat",
    "value=",
    "state=",
    "C1",
    "C2",
    "C3",
)


def _guide_text() -> str:
    return (GUIDES_DIR / GUIDE_FILE).read_text(encoding="utf-8")


def _section_from(text: str, heading: str) -> str:
    start = text.index(heading)
    return text[start:]


def _example_block(text: str) -> str:
    start = text.index("```text")
    end = text.index("```", start + 7)
    return text[start:end]


class GoldSilverAnalysisGuideTests(unittest.TestCase):
    def test_registry_schema_accepts_the_new_asset_type(self) -> None:
        registry = AssetRegistry.from_path(ROOT / "asset_registry.v1.json")

        self.assertEqual(registry.schema_version, 1)
        self.assertIn(GUIDE_TYPE, registry.guide_types)
        self.assertEqual(registry.guide_files()[GUIDE_TYPE], GUIDE_FILE)
        self.assertEqual(
            registry.guide_registration("gold")["file"], "GOLD_ANALYSIS_GUIDE.md"
        )
        self.assertEqual(
            registry.guide_registration("fund")["file"], "FUND_ANALYSIS_GUIDE.md"
        )

    def test_guide_file_declares_fetch_list_and_placeholder_examples(self) -> None:
        text = _guide_text()

        self.assertIn("name: gold-silver-analysis", text)
        self.assertIn("金银综合分析", text)
        self.assertIn("/api/v1/composite/gold-factors", text)
        self.assertIn("/api/v1/composite/silver-factors", text)
        self.assertIn("gold_gsr", text)
        self.assertIn("silver_etf_flow", text)
        self.assertIn("gold_crowding", text)
        self.assertIn("readiness", text)
        self.assertIn("read_guide", text)
        self.assertIn("【金银综合分析】", text)
        self.assertIn("`news`", text)
        self.assertIn("/api/v1/composite/macro-overview", text)
        self.assertIn("/api/v1/composite/macro-indicators", text)
        self.assertIn("/api/v1/composite/macro-freshness", text)
        self.assertIn("/api/v1/composite/gold-news-sentiment", text)
        self.assertIn("data_index_search", text)
        self.assertIn("近 7 日消息面与数据面", text)
        self.assertIn("黄金单边视角", text)
        self.assertIn("白银单边视角", text)
        self.assertIn("覆盖金银相对价值信号 + 黄金/白银单边买卖视角", text)
        self.assertIn("不构成投资建议", text)
        self.assertIn("___", text)
        self.assertIn("结构示意", text)
        self.assertNotIn("68.2094", text)
        self.assertNotIn("0.3203", text)
        self.assertNotIn("不替代黄金单边", text)
        self.assertNotIn("不覆盖黄金单边", text)
        self.assertNotIn("不替代黄金单边判断", text)
        self.assertNotIn("仅相对价值策略", text)
        self.assertNotIn("只覆盖「黄金相对白银偏贵", text)

    def test_status_words_and_expression_rules(self) -> None:
        text = _guide_text()
        output_spec = _section_from(text, "## 3. 输出结构")
        example = _example_block(text)

        for word in STATUS_WORDS:
            self.assertIn(word, text)
            self.assertIn(word, output_spec)
            self.assertIn(word, example)
        for name in CONDITION_NAMES:
            self.assertIn(name, text)
            self.assertIn(name, example)

        self.assertIn("## 2.5 表达规范", text)
        self.assertIn("skills/humanizer-zh/SKILL.md", text)
        self.assertIn("删除填充语", text)
        self.assertIn("现在不是买点", text)
        self.assertIn("条件不足，观望", text)
        self.assertIn("一句大白话解释", text)
        self.assertIn("这次不适用，备用条目如下", text)
        self.assertIn("中文名 + 读数 + 一句判读", text)
        self.assertIn("位置：处于近一年多的", text)

        self.assertNotIn("未触发", text)
        self.assertNotIn("未触发", output_spec)
        self.assertNotIn("触发 / 接近 / 未触发", text)
        self.assertNotIn("状态：触发", text)
        self.assertNotIn("规则原文", example)
        self.assertNotIn("判读原文", example)
        self.assertNotIn("警示原文", example)

        for leak in BANNED_OUTPUT_LEAKS:
            self.assertNotIn(leak, example, leak)

    def test_report_contract_parses_seven_output_modules(self) -> None:
        contract = guide_report_contract(GUIDE_TYPE)

        self.assertEqual(contract["status"], "guide")
        self.assertEqual(contract["reason"], "guide_report_section_parsed")
        modules = list(contract["modules"])
        self.assertEqual(
            [(item["module_id"], item["title"]) for item in modules],
            list(EXPECTED_MODULES),
        )
        self.assertEqual(
            [
                (item["module_id"], item["title"])
                for item in guide_report_modules(GUIDE_TYPE)
            ],
            list(EXPECTED_MODULES),
        )
        self.assertTrue(all(item["required"] for item in modules))

    def test_trigger_request_resolves_to_this_guide(self) -> None:
        registry = get_asset_registry()
        cases = (
            "金银综合分析",
            "金银分析",
            "请评估对冲组合",
            "收敛对冲信号今天触发了吗",
            "看一下白银对冲怎么做",
            "金银比收敛现在能否建仓",
            "GSR收敛现在怎样",
            "GSR-Convergence",
        )
        for request in cases:
            with self.subTest(request=request):
                types = registry.resolve_types(request)
                self.assertIn(GUIDE_TYPE, types, request)
                self.assertEqual(
                    registry.guide_registration(GUIDE_TYPE)["file"], GUIDE_FILE
                )
                self.assertEqual(guide_report_contract(GUIDE_TYPE)["status"], "guide")

    def test_bare_gsr_does_not_steal_from_stock_ticker_rule(self) -> None:
        registry = get_asset_registry()
        types = registry.resolve_types("GSR")
        self.assertNotIn(GUIDE_TYPE, types)
        self.assertEqual(registry.resolve_types("金银比现在多少"), ("gold",))


if __name__ == "__main__":
    unittest.main()
