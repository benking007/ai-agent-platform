"""读者面向净化层回归：编排层开关名、内部端点、维度代号。

背景：2026-09-12 自动化兜底稿把 data_plan / kline.enabled / /api 路径 /
ts_code 以及维度代号 A、B、C 直接写给用户。本模块锁定这些词必须被过滤或
被改写，同时确认正常业务措辞不被误伤。
"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")

from app.automation_public_text import (
    INTERNAL_MECHANISM_RE,
    business_text,
    is_leading_process_preamble,
    prepare_public_artifact_text,
    strip_dimension_code,
    strip_leading_draft_before_heading,
)


class InternalMechanismVocabularyTests(unittest.TestCase):
    def test_orchestration_plan_and_switch_names_are_internal(self) -> None:
        for leak in (
            "data_plan 亦未开启 financials",
            "kline.enabled=false",
            "quotes.symbols 为空",
            "markets.symbols 未配置",
            "ts_code 必须为 A 股代码",
            "端点 /api/v1/factor/insight 返回 200",
        ):
            with self.subTest(leak=leak):
                self.assertTrue(
                    INTERNAL_MECHANISM_RE.search(leak), f"{leak} 应被判为内部机制"
                )

    def test_dimension_code_phrases_are_internal(self) -> None:
        for leak in ("该维度代号为 G", "维度 A 未覆盖", "J 维度 缺数据"):
            with self.subTest(leak=leak):
                self.assertTrue(INTERNAL_MECHANISM_RE.search(leak))

    def test_normal_business_prose_is_not_internal(self) -> None:
        for text in (
            "2026 年上半年营收同比增长 1.3%。",
            "估值处于近三年偏低区间，股息率约 4.1%。",
            "覆盖三个维度：估值、成长、质量。",
            "A 股与港股口径不同。",
        ):
            with self.subTest(text=text):
                self.assertFalse(INTERNAL_MECHANISM_RE.search(text), text)


class BusinessTextTests(unittest.TestCase):
    def test_diagnostic_clause_is_dropped_not_renamed(self) -> None:
        cleaned = business_text(
            "无目标标的，无法取公司治理数据；data_plan 亦未开启 financials。"
        )
        self.assertNotIn("data_plan", cleaned)
        self.assertNotIn("financials", cleaned)
        self.assertIn("无目标标的", cleaned)

    def test_api_path_clause_is_dropped(self) -> None:
        cleaned = business_text("数据取自 /api/v1/factor/insight 端点；结论暂缺。")
        self.assertNotIn("/api", cleaned)
        self.assertIn("结论暂缺", cleaned)

    def test_clean_business_text_is_untouched(self) -> None:
        text = "估值分位 12%，处于近三年偏低区间。"
        self.assertEqual(business_text(text), text)


class DimensionCodeStripTests(unittest.TestCase):
    def test_leading_code_is_removed(self) -> None:
        for raw, expected in (
            ("A 数据基准与分析边界", "数据基准与分析边界"),
            ("B1 核心结论", "核心结论"),
            ("C. 公司治理与资本配置", "公司治理与资本配置"),
            ("J 情景推演", "情景推演"),
            ("L、数据覆盖与限制", "数据覆盖与限制"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(strip_dimension_code(raw), expected)

    def test_labels_without_code_are_stable(self) -> None:
        for label in (
            "数据基准与分析边界",
            "资金、筹码与持仓",
            "A 股行业背景",
        ):
            with self.subTest(label=label):
                self.assertEqual(strip_dimension_code(label), label)

    def test_empty_input_returns_empty(self) -> None:
        self.assertEqual(strip_dimension_code(None), "")
        self.assertEqual(strip_dimension_code("   "), "")


class ProcessPreambleTests(unittest.TestCase):
    """产物必须以标题或正文开场；成稿前的草稿叙述不得进入交付产物。"""

    REAL_PREFIX = (
        "I now have comprehensive data. Let me compile the report.\n\n"
        "Key facts assembled:\n"
        "- **Price/technical**: close 1275.16, MA20 1298.32 > MA60 1278.01\n"
        "- **Valuation**: PE 19.36\n\n"
        "Now writing the report.\n\n"
    )
    HEADING_BODY = "# 贵州茅台周度体检：定档「观察」\n\n**核心结论：当前定档「观察」。**\n"

    def test_new_english_openers_are_detected(self) -> None:
        for opener in (
            "I now have comprehensive data. Let me compile the report.",
            "I now have all the data needed.",
            "Now let me write the report.",
            "Let me compile the report now.",
            "I can now assemble the report.",
            "Data collected. Writing the report.",
        ):
            with self.subTest(opener=opener):
                self.assertTrue(is_leading_process_preamble(opener), opener)

    def test_business_paragraphs_are_not_preambles(self) -> None:
        for text in (
            "2026 年上半年营收同比增长 1.3%。",
            "关键结论是估值便宜但盈利走平。",
            "I have no position in this stock.",
        ):
            with self.subTest(text=text):
                self.assertFalse(is_leading_process_preamble(text), text)

    def test_i_have_no_position_is_kept_as_body(self) -> None:
        text = "I have no position in this stock."
        self.assertFalse(is_leading_process_preamble(text))
        self.assertEqual(prepare_public_artifact_text(text).strip(), text)

    def test_precise_draft_markers_are_still_preambles(self) -> None:
        for opener in (
            "I now have the final numbers.",
            "Here is the final report.",
            "I have everything needed to write.",
        ):
            with self.subTest(opener=opener):
                self.assertTrue(is_leading_process_preamble(opener), opener)

    def test_real_draft_prefix_is_stripped_before_heading(self) -> None:
        artifact = self.REAL_PREFIX + self.HEADING_BODY
        published = prepare_public_artifact_text(artifact)
        self.assertTrue(published.startswith("# 贵州茅台周度体检"))
        for marker in ("I now have", "Key facts assembled", "Now writing"):
            self.assertNotIn(marker, published)
        self.assertIn("核心结论", published)

    def test_business_prefix_before_heading_is_kept(self) -> None:
        artifact = "这是一段业务说明，出现在标题之前。\n\n" + self.HEADING_BODY
        self.assertEqual(
            strip_leading_draft_before_heading(artifact),
            artifact,
        )

    def test_long_prefix_before_heading_is_kept(self) -> None:
        long_prefix = "背景说明。" * 300
        artifact = long_prefix + "\n\n" + self.HEADING_BODY
        self.assertEqual(strip_leading_draft_before_heading(artifact), artifact)

    def test_headingless_and_normal_artifacts_are_unchanged(self) -> None:
        for artifact in (
            self.HEADING_BODY,
            "这是结论段，没有标题。\n数据如下。\n",
        ):
            with self.subTest(artifact=artifact[:20]):
                self.assertEqual(
                    prepare_public_artifact_text(artifact).strip(), artifact.strip()
                )


if __name__ == "__main__":
    unittest.main()
