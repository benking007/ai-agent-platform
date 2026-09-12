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
    strip_dimension_code,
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


if __name__ == "__main__":
    unittest.main()
