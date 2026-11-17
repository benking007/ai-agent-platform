# -*- coding: utf-8 -*-
"""Long expert Markdown becomes a reader card; short answers stay plain."""
from __future__ import annotations

import unittest

from app.answer_cards import (
    build_answer_cards,
    ensure_reader_report_body,
    is_long_form,
    reader_card_from_markdown,
    reader_markdown_from_cards,
)
from app.guides_files import guide_report_modules
from app.report_quality import assess_guide_module_coverage

SHORT = "盘前没有新公告。"
REPORT = "\n".join(
    [
        "# 贵州茅台深度分析",
        "",
        "估值与资金面共振，短线观望为主，等待回调后再看多头接力。",
        "",
        "## 结论",
        "",
        "当前价位已经计入大部分乐观预期。量能没有同步放大，不宜追第一波。",
        "",
        "## 估值",
        "",
        "PE 仍在近三年中枢上沿。若盈利兑现不及预期，估值收缩会先于价格反映。",
        "",
        "## 资金",
        "",
        "北向与主力净流入转为震荡，短线更像是存量博弈，而不是新趋势启动。",
    ]
)


class AnswerCardTests(unittest.TestCase):
    def test_short_answer_stays_plain(self):
        self.assertFalse(is_long_form(SHORT))
        self.assertIsNone(reader_card_from_markdown(SHORT))
        text, cards = build_answer_cards(SHORT)
        self.assertEqual(text, SHORT)
        self.assertEqual(cards, [])

    def test_long_markdown_becomes_reader_card(self):
        self.assertTrue(is_long_form(REPORT))
        lead, cards = build_answer_cards(REPORT)
        self.assertEqual(len(cards), 1)
        reader = cards[0]
        self.assertEqual(reader["type"], "reader")
        self.assertEqual(reader["kind"], "report")
        self.assertEqual(reader["title"], "贵州茅台深度分析")
        self.assertIn("估值与资金面共振", reader["excerpt"])
        self.assertEqual(reader["toc"][:3], ["结论", "估值", "资金"])
        self.assertIn("# 贵州茅台深度分析", reader["markdown"])
        self.assertIn("## 目录", reader["markdown"])
        self.assertIn("## 结论", reader["markdown"])
        self.assertEqual(lead, reader["excerpt"])
        self.assertLess(len(lead), len(REPORT))

    def test_local_path_does_not_mint_reader_card(self):
        text, cards = build_answer_cards(REPORT, allow_reader=False)
        self.assertEqual(text, REPORT)
        self.assertEqual(cards, [])
        raw = (
            REPORT
            + '\n\n{"ask_user":{"question":"先看估值还是资金？","choices":["估值","资金"]}}'
        )
        kept, ask_cards = build_answer_cards(raw, allow_reader=False)
        self.assertEqual(kept, raw)
        self.assertEqual([card["type"] for card in ask_cards], ["ask_user"])

    def test_ask_user_and_reader_can_coexist(self):
        raw = (
            REPORT
            + '\n\n{"ask_user":{"question":"先看估值还是资金？","choices":["估值","资金"]}}'
        )
        lead, cards = build_answer_cards(raw)
        types = [card["type"] for card in cards]
        self.assertEqual(types, ["reader", "ask_user"])
        self.assertIn("估值与资金面共振", lead)
        self.assertNotIn("ask_user", cards[0]["markdown"])
        self.assertEqual(cards[1]["question"], "先看估值还是资金？")

    def test_reader_markdown_prefers_card_body(self):
        cards = [{"type": "reader", "markdown": REPORT, "title": "研报"}]
        self.assertEqual(reader_markdown_from_cards(cards, "摘要"), REPORT)
        self.assertEqual(reader_markdown_from_cards([], "摘要"), "摘要")

    def test_framework_report_gets_user_title_and_body_toc(self):
        framework_report = "\n".join(
            [
                "## 模块 A：数据基准与分析边界",
                "",
                "标的身份已核实：MiniMax 是已上市的港股。",
                "",
                "## 模块 B：核心结论",
                "",
                "结论偏中性，等待更多数据确认。",
                "",
                "## 模块 C：公司、治理与资本配置",
                "",
                "治理结构稳定，资本开支节奏可控。",
            ]
        )
        user_title = "帮我研究稀宇科技 MiniMax 的投资价值"
        card = reader_card_from_markdown(framework_report, report_title=user_title)
        self.assertIsNotNone(card)
        markdown = card["markdown"]
        self.assertTrue(markdown.startswith(f"# {user_title}"))
        self.assertIn("## 目录", markdown)
        self.assertIn("- 模块 A：数据基准与分析边界", markdown)
        self.assertIn("## 模块 A：数据基准与分析边界", markdown)
        self.assertEqual(card["title"], user_title)
        self.assertEqual(card["toc"][0], "模块 A：数据基准与分析边界")

        coverage = assess_guide_module_coverage(markdown, guide_report_modules("stock"))
        covered_ids = {item["module_id"] for item in coverage["covered_modules"]}
        self.assertTrue({"A", "B", "C"}.issubset(covered_ids))

    def test_reader_toc_lists_all_module_headings_beyond_five(self):
        modules = [
            "模块 A：数据基准与分析边界",
            "模块 B：核心结论",
            "模块 C：公司、治理与资本配置",
            "模块 C1：行业、产业链与指数背景",
            "模块 D：行情、技术与交易特征",
            "模块 E：估值与情景",
            "模块 F：风险与跟踪清单",
        ]
        blocks = []
        for title in modules:
            blocks.extend([f"## {title}", "", f"{title} 正文段落。" * 3, ""])
        framework_report = "\n".join(blocks).strip()
        self.assertTrue(is_long_form(framework_report))
        card = reader_card_from_markdown(
            framework_report,
            report_title="帮我深度分析下股票：miniMax",
        )
        self.assertIsNotNone(card)
        toc = card["toc"]
        self.assertGreater(len(toc), 5)
        self.assertEqual(len(toc), len(modules))
        for title in modules:
            self.assertIn(title, toc)
        self.assertEqual(toc[-1], "模块 F：风险与跟踪清单")


if __name__ == "__main__":
    unittest.main()
