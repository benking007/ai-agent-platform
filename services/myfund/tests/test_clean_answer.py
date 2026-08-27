# -*- coding: utf-8 -*-
"""agim_ask.mjs cleanAnswer：删 URL/IP/路径，不破坏 proposal/ask_user。"""
from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASK = ROOT / "scripts" / "agim_ask.mjs"
NODE = os.environ.get("MYFUND_AGIM_NODE", "node")


def _eval_js(script: str, timeout=20) -> subprocess.CompletedProcess:
    return subprocess.run(
        [NODE, "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _clean(raw: str) -> str:
    script = (
        f"import {{ cleanAnswer }} from {json.dumps(str(ASK))};\n"
        f"process.stdout.write(cleanAnswer({json.dumps(raw)}));\n"
    )
    proc = _eval_js(script)
    if proc.returncode != 0:
        raise AssertionError(f"cleanAnswer failed: {proc.stderr or proc.stdout}")
    return proc.stdout


class CleanAnswerTest(unittest.TestCase):
    def test_strips_url_ip_path_keeps_tencent_label(self):
        raw = "来源：腾讯行情接口，经 fin-data http://127.0.0.1:8000/api/v1/realtime/quotes，2026-08-26 16:14"
        out = _clean(raw)
        self.assertIn("腾讯行情接口", out)
        self.assertNotIn("http://", out)
        self.assertNotIn("https://", out)
        self.assertNotIn("127.0.0.1", out)
        self.assertNotIn("/api/", out)
        self.assertNotIn("/api/v1/", out)

    def test_strips_public_hosts_and_orphan_source_paren(self):
        raw = "现价 4.65（来源：http://qt.gtimg.cn/q=sh510300）收盘。"
        out = _clean(raw)
        self.assertIn("现价 4.65", out)
        self.assertIn("收盘", out)
        self.assertNotIn("gtimg.cn", out)
        self.assertNotIn("http", out)
        self.assertNotIn("（来源：）", out)

    def test_preserves_proposal_json(self):
        raw = (
            "今日涨了，来源 http://127.0.0.1:8000/api/v1/tushare/etf/daily\n"
            '{"proposal":{"name":"盯盘","task_type":"W1_WATCH_TIME",'
            '"schedule_type":"daily","schedule_value":"18:00",'
            '"description":"http://127.0.0.1:8000/keep",'
            '"symbols":["AAPL"],"timezone":"Asia/Shanghai"}}'
        )
        out = _clean(raw)
        self.assertIn('{"proposal"', out)
        self.assertIn("W1_WATCH_TIME", out)
        self.assertIn("http://127.0.0.1:8000/keep", out)
        head = out.split('{"proposal"', 1)[0]
        self.assertNotIn("http://", head)
        self.assertNotIn("/api/", head)

    def test_preserves_ask_user_json(self):
        raw = (
            '需要澄清 http://localhost:8000/api/v1/jobs/create\n'
            '{"ask_user":{"question":"目标事件是什么？","choices":["下一次财报"],"allow_custom":true}}'
        )
        out = _clean(raw)
        self.assertIn('{"ask_user"', out)
        self.assertIn("目标事件是什么？", out)
        head = out.split('{"ask_user"', 1)[0]
        self.assertNotIn("http://", head)
        self.assertNotIn("localhost", head)
        self.assertNotIn("/api/", head)

    def test_executor_prompt_bans_ask_user_and_strips_builder(self):
        script = (
            f"import {{ EXECUTOR_SYSTEM_PROMPT, INVEST_SYSTEM_PROMPT, "
            f"resolveSystemPrompt }} from {json.dumps(str(ASK))};\n"
            "const execP = resolveSystemPrompt('executor');\n"
            "if (execP !== EXECUTOR_SYSTEM_PROMPT) process.exit(2);\n"
            "process.stdout.write(execP);\n"
        )
        proc = _eval_js(script)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        prompt = proc.stdout
        self.assertIn("禁止输出", prompt)
        self.assertIn('{"ask_user"', prompt)
        self.assertIn('{"proposal"', prompt)
        self.assertIn("已批准自动化任务执行器", prompt)
        self.assertNotIn("任务构建者", prompt)
        self.assertIn("冷静严谨的金融分析助理", prompt)
        self.assertIn("fin-data", prompt)
        invest = _eval_js(
            f"import {{ INVEST_SYSTEM_PROMPT }} from {json.dumps(str(ASK))};\n"
            "process.stdout.write(INVEST_SYSTEM_PROMPT);\n"
        )
        self.assertEqual(invest.returncode, 0, invest.stderr)
        self.assertIn("任务构建者", invest.stdout)

    def test_prompt_no_old_citation_rule_or_base_url(self):
        script = (
            f"import {{ INVEST_SYSTEM_PROMPT }} from {json.dumps(str(ASK))};\n"
            "process.stdout.write(INVEST_SYSTEM_PROMPT);\n"
        )
        proc = _eval_js(script)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        prompt = proc.stdout
        self.assertIn("数据来源", prompt)
        self.assertIn("不得在正文任何位置穿插来源说明", prompt)
        self.assertNotIn("引用数据时必须给出可核对的来源", prompt)
        self.assertNotIn("http://127.0.0.1:8000", prompt)
        self.assertNotIn("注明来源 URL", prompt)


if __name__ == "__main__":
    unittest.main()
