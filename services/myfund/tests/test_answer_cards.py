# -*- coding: utf-8 -*-
"""Long expert Markdown becomes a reader card; short answers stay plain."""
from __future__ import annotations

import unittest

from app.answer_cards import (
    build_answer_cards,
    is_long_form,
    reader_card_from_markdown,
    reader_markdown_from_cards,
)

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
        self.assertEqual(reader["markdown"], REPORT)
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


if __name__ == "__main__":
    unittest.main()
