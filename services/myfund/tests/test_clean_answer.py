# -*- coding: utf-8 -*-
"""clean_answer / 角色 prompt：删内部地址/IP/路径，不破坏公开来源 URL。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_prompts import (  # noqa: E402
    AUTOMATION_CHILD_SYSTEM_PROMPT,
    EXECUTOR_SYSTEM_PROMPT,
    INVEST_SYSTEM_PROMPT,
    ORCHESTRATED_RESEARCH_EXECUTOR_PROMPT,
    clean_answer,
    resolve_system_prompt,
)


class CleanAnswerTest(unittest.TestCase):
    def test_strips_url_ip_path_keeps_tencent_label(self):
        raw = "来源：腾讯行情接口，经 fin-data http://127.0.0.1:8000/api/v1/realtime/quotes，2026-08-26 16:14"
        out = clean_answer(raw)
        self.assertIn("腾讯行情接口", out)
        self.assertNotIn("http://", out)
        self.assertNotIn("https://", out)
        self.assertNotIn("127.0.0.1", out)
        self.assertNotIn("/api/", out)
        self.assertNotIn("/api/v1/", out)

    def test_preserves_public_source_url(self):
        raw = "现价 4.65（来源：http://qt.gtimg.cn/q=sh510300）收盘。"
        out = clean_answer(raw)
        self.assertIn("现价 4.65", out)
        self.assertIn("收盘", out)
        self.assertIn("http://qt.gtimg.cn/q=sh510300", out)
        self.assertIn("（来源：http://qt.gtimg.cn/q=sh510300）", out)

    def test_preserves_proposal_json(self):
        raw = (
            "今日涨了，来源 http://127.0.0.1:8000/api/v1/findata/etf/daily\n"
            '{"proposal":{"name":"盯盘","task_type":"W1_WATCH_TIME",'
            '"schedule_type":"daily","schedule_value":"18:00",'
            '"description":"http://127.0.0.1:8000/keep",'
            '"symbols":["AAPL"],"timezone":"Asia/Shanghai"}}'
        )
        out = clean_answer(raw)
        self.assertIn('{"proposal"', out)
        self.assertIn("W1_WATCH_TIME", out)
        self.assertIn("http://127.0.0.1:8000/keep", out)
        head = out.split('{"proposal"', 1)[0]
        self.assertNotIn("http://", head)
        self.assertNotIn("/api/", head)

    def test_preserves_ask_user_json(self):
        raw = (
            "需要澄清 http://localhost:8000/api/v1/jobs/create\n"
            '{"ask_user":{"question":"目标事件是什么？","choices":["下一次财报"],"allow_custom":true}}'
        )
        out = clean_answer(raw)
        self.assertIn('{"ask_user"', out)
        self.assertIn("目标事件是什么？", out)
        head = out.split('{"ask_user"', 1)[0]
        self.assertNotIn("http://", head)
        self.assertNotIn("localhost", head)
        self.assertNotIn("/api/", head)

    def test_executor_prompt_bans_ask_user_and_strips_builder(self):
        exec_p = resolve_system_prompt("executor")
        self.assertIn("自动化执行器人设", exec_p)
        self.assertIn(EXECUTOR_SYSTEM_PROMPT, exec_p)
        self.assertIn("禁止输出", exec_p)
        self.assertIn('{"ask_user"', exec_p)
        self.assertIn('{"proposal"', exec_p)
        self.assertIn("已批准自动化任务执行器", exec_p)
        self.assertNotIn("任务构建者", exec_p)
        self.assertIn("已批准自动化任务执行器，冷静、严谨、专业", exec_p)
        self.assertIn("fin-data", exec_p)
        self.assertIn("任务构建者", INVEST_SYSTEM_PROMPT)

    def test_prompt_no_old_citation_rule_or_base_url(self):
        prompt = INVEST_SYSTEM_PROMPT
        self.assertIn("主要公开来源", prompt)
        self.assertIn("正文不得穿插来源说明", prompt)
        self.assertNotIn("引用数据时必须给出可核对的来源", prompt)
        self.assertNotIn("http://127.0.0.1:8000", prompt)
        self.assertNotIn("注明来源 URL", prompt)

    def test_runtime_prompts_do_not_embed_asset_strategy_or_static_budgets(self):
        combined = "\n".join(
            (
                INVEST_SYSTEM_PROMPT,
                ORCHESTRATED_RESEARCH_EXECUTOR_PROMPT,
                AUTOMATION_CHILD_SYSTEM_PROMPT,
            )
        )
        for removed in (
            "检查集中度、相关性和风格漂移",
            "一致预期 EPS",
            "产业链瓶颈",
            "最多六轮",
            "8,000 字符",
            "600519",
            "00700",
            "AAPL",
        ):
            self.assertNotIn(removed, combined)

    def test_invest_prompt_uses_self_hosted_tools(self):
        prompt = resolve_system_prompt("invest")
        self.assertNotIn("mcp_fin_", prompt)
        self.assertNotIn("mcp_guides_load_analysis_guide", prompt)
        self.assertNotIn("search_memos", prompt)
        self.assertNotIn("quote_a_realtime", INVEST_SYSTEM_PROMPT)
        self.assertNotIn("kline_a_daily", INVEST_SYSTEM_PROMPT)
        self.assertIn("运行时数据目录", prompt)
        self.assertIn("目录登记示例（运行时读取）", prompt)
        self.assertIn("asset registry 当前登记 guide 对象", prompt)
        self.assertNotIn("记忆能力暂未接入", prompt)


if __name__ == "__main__":
    unittest.main()
