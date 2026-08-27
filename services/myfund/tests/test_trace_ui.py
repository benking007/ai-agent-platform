# -*- coding: utf-8 -*-
"""前端 traceEvents：占位过滤 / 连续去重 / 折叠头截断。"""
from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[3] / "apps" / "myfund-web"
TRACE = WEB / "src" / "traceEvents.js"
NODE = os.environ.get("MYFUND_AGIM_NODE", "node")


def _eval(script: str) -> str:
    proc = subprocess.run(
        [NODE, "--input-type=module", "-e", script],
        cwd=str(WEB),
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        raise AssertionError(f"js failed: {proc.stderr or proc.stdout}")
    return proc.stdout


def _classify(events: list) -> dict:
    script = (
        f"import {{ classifyEvents, formatCollapsedHead }} from {json.dumps(str(TRACE))};\n"
        f"const events = {json.dumps(events, ensure_ascii=False)};\n"
        "const out = classifyEvents(events);\n"
        "process.stdout.write(JSON.stringify({ ...out, head: out.latest ? formatCollapsedHead(out.latest) : '' }));\n"
    )
    return json.loads(_eval(script))


class TraceUiTest(unittest.TestCase):
    def test_filters_placeholder_and_merges_prefix(self):
        out = _classify([
            {"kind": "reason", "text": "分析：思考", "icon": "💭"},
            {"kind": "reason", "text": "思考", "icon": "💭"},
            {"kind": "reason", "text": "用户说帮我选一只基金。这是普通投资问答。", "icon": "💭"},
            {"kind": "reason", "text": "用户说帮我选一只基金。这是普通投资问答。我拉了数据。", "icon": "💭"},
            {"kind": "reason", "text": "用户说帮我选一只基金。这是普通投资问答。我拉了数据。", "icon": "💭"},
            {"kind": "op", "text": "查询行情 510300.SH", "icon": "🔍", "detail": '{"ts_code":"510300.SH"}'},
        ])
        # 合并规则：仅完全相同的思考才合并（放宽后保留不同步骤）
        self.assertEqual(len(out["reasoning"]), 2)
        self.assertEqual(len(out["operations"]), 1)
        self.assertIn("我拉了数据", out["reasoning"][-1]["text"])
        self.assertFalse(any("分析：思考" in (it.get("text") or "") for it in out["items"]))

    def test_collapsed_head_truncates_to_about_12_chars(self):
        long_text = "帮我仔细对比两只基金的规模和净值变化情况再给出建议。"
        out = _classify([{"kind": "reason", "text": long_text, "icon": "✨"}])
        head = out["head"]
        self.assertTrue(head.startswith("推理 · ✨ "))
        self.assertIn("…", head)
        body = head.split("✨ ", 1)[1]
        self.assertLessEqual(len(body), 13)  # 12 字 + …

    def test_keeps_interleaved_steps(self):
        out = _classify([
            {"kind": "reason", "text": "先看宽基再比规模与净值。"},
            {"kind": "op", "text": "查询行情 510300.SH"},
            {"kind": "reason", "text": "行情确认后再看基金净值走势。"},
        ])
        self.assertEqual(len(out["items"]), 3)
        self.assertEqual(len(out["reasoning"]), 2)


if __name__ == "__main__":
    unittest.main()
