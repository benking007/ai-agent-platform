# -*- coding: utf-8 -*-
"""agim_ask.mjs action 文本：真实内容、无「正在…」、无 URL/IP/path 泄漏。"""
from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASK = ROOT / "scripts" / "agim_ask.mjs"
NODE = os.environ.get("MYFUND_AGIM_NODE", "node")


def _eval(script: str) -> str:
    proc = subprocess.run(
        [NODE, "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        raise AssertionError(f"js failed: {proc.stderr or proc.stdout}")
    return proc.stdout


def _action(step: dict) -> dict:
    script = (
        f"import {{ buildActivityEvent, formatStatusLine, shouldEmitActivity }} from {json.dumps(str(ASK))};\n"
        f"const step = {json.dumps(step, ensure_ascii=False)};\n"
        "const rec = buildActivityEvent(step);\n"
        "process.stdout.write(JSON.stringify({ rec, status: formatStatusLine(step), emit: shouldEmitActivity(rec) }));\n"
    )
    return json.loads(_eval(script))


def _apply(steps: list) -> list:
    script = (
        f"import {{ applyToolActivity, compactActivityEvents }} from {json.dumps(str(ASK))};\n"
        f"const steps = {json.dumps(steps, ensure_ascii=False)};\n"
        "const events = [];\n"
        "const map = new Map();\n"
        "for (const step of steps) applyToolActivity(events, map, step);\n"
        "process.stdout.write(JSON.stringify(compactActivityEvents(events)));\n"
    )
    return json.loads(_eval(script))


class ActionTextTest(unittest.TestCase):
    def test_quote_hk(self):
        out = _action({
            "kind": "tool",
            "label": "mcp_fin_data_quote_realtime",
            "status": "running",
            "preview": json.dumps({"symbols": "hk00700"}),
        })
        self.assertEqual(out["rec"]["kind"], "op")
        self.assertEqual(out["rec"]["text"], "查询行情 hk00700")
        self.assertEqual(out["status"], "查询行情 hk00700")
        self.assertNotIn("正在", out["rec"]["text"])

    def test_quote_sh(self):
        out = _action({
            "kind": "tool",
            "label": "mcp_fin_data_quote_realtime",
            "preview": json.dumps({"symbols": "sh600519"}),
        })
        self.assertEqual(out["rec"]["text"], "查询行情 sh600519")

    def test_news_tencent(self):
        out = _action({
            "kind": "tool",
            "label": "mcp_fin_data_news",
            "preview": json.dumps({"q": "腾讯", "source": "flash"}),
        })
        self.assertEqual(out["rec"]["text"], "检索资讯 腾讯")
        self.assertEqual(out["rec"]["icon"], "📰")

    def test_research(self):
        out = _action({
            "kind": "tool",
            "label": "mcp_fin_data_research",
            "preview": json.dumps({"code": "600519"}),
        })
        self.assertEqual(out["rec"]["text"], "分析研报 600519")
        self.assertEqual(out["rec"]["icon"], "📚")

    def test_moneyflow(self):
        out = _action({
            "kind": "tool",
            "label": "mcp_fin_data_moneyflow",
            "preview": json.dumps({"code": "600519", "granularity": "daily"}),
        })
        self.assertEqual(out["rec"]["text"], "查询资金流 600519")

    def test_hk_kline(self):
        out = _action({
            "kind": "tool",
            "label": "mcp_fin_data_hk_kline",
            "preview": json.dumps({"param": "hk00700"}),
        })
        self.assertEqual(out["rec"]["text"], "查询日K hk00700")

    def test_web_fetch_host_only(self):
        out = _action({
            "kind": "tool",
            "label": "agim_web_fetch",
            "preview": json.dumps({"url": "https://example.com/api/v1/foo?x=1"}),
        })
        self.assertEqual(out["rec"]["text"], "读取网页 example.com")
        self.assertEqual(out["rec"]["icon"], "🌐")
        self.assertNotIn("http", out["rec"]["text"])
        self.assertNotIn("/api/", out["rec"]["text"])
        self.assertNotIn("example.com/api", out["rec"]["text"])

    def test_strips_url_from_preview_dump(self):
        out = _action({
            "kind": "tool",
            "label": "mcp_fin_data_query",
            "preview": json.dumps({"path": "/api/v1/aspd/moneyflow/daily120", "code": "600519"}),
        })
        self.assertIn("600519", out["rec"]["text"])
        self.assertNotIn("/api/", out["rec"]["text"])
        self.assertNotIn("http", out["rec"]["text"])

    def test_reflect_prefers_preview(self):
        out = _action({
            "kind": "reflect",
            "label": "核对现有监控是否重复",
            "preview": "已有一条同类任务，先对照现有自动化再决定是否新建",
            "status": "success",
        })
        self.assertEqual(out["rec"]["kind"], "reason")
        self.assertEqual(out["rec"]["text"], "已有一条同类任务，先对照现有自动化再决定是否新建")
        self.assertEqual(out["rec"]["detail"], out["rec"]["text"])
        self.assertEqual(out["rec"]["icon"], "💭")
        self.assertNotIn("正在", out["rec"]["text"])

    def test_reflect_uses_label(self):
        out = _action({
            "kind": "reflect",
            "label": "核对现有监控是否重复",
            "preview": "",
            "status": "success",
        })
        self.assertEqual(out["rec"]["kind"], "reason")
        self.assertEqual(out["rec"]["text"], "核对现有监控是否重复")
        self.assertEqual(out["rec"]["icon"], "💭")
        self.assertNotIn("正在", out["rec"]["text"])

    def test_reflect_fallback(self):
        out = _action({"kind": "reflect", "label": "", "preview": ""})
        self.assertEqual(out["rec"]["text"], "")
        self.assertFalse(out["emit"])

    def test_reason_keeps_long_thinking(self):
        thinking = "用户问贵州茅台资金流向。方案：先查 moneyflow daily，再对照行情确认主力净流入是否持续。"
        out = _action({
            "kind": "reflect",
            "label": thinking,
            "preview": thinking,
            "reflects": [{"next": thinking, "stance": "keep"}],
        })
        self.assertGreater(len(out["rec"]["text"]), 10)
        self.assertIn("资金流向", out["rec"]["text"])
        self.assertIn("moneyflow", out["rec"]["detail"])
        self.assertLessEqual(len(out["rec"]["text"]), 241)

    def test_op_detail_json_and_duration(self):
        out = _action({
            "kind": "tool",
            "label": "mcp_fin_data_moneyflow",
            "preview": json.dumps({"code": "600519", "granularity": "daily"}),
            "startedAt": 1_000_000,
            "finishedAt": 1_000_419,
        })
        self.assertEqual(out["rec"]["text"], "查询资金流 600519")
        self.assertEqual(out["rec"]["durationMs"], 419)
        self.assertIn("600519", out["rec"]["detail"])
        self.assertIn("granularity", out["rec"]["detail"])
        self.assertIn("ts", out["rec"])
        blob = json.dumps(out["rec"], ensure_ascii=False)
        self.assertNotIn("http", blob)
        self.assertNotIn("/root/", blob)
        self.assertNotIn("127.0.0.1", blob)

    def test_detail_strips_url_ip_path_keeps_symbol(self):
        out = _action({
            "kind": "tool",
            "label": "mcp_fin_data_query",
            "preview": json.dumps({
                "path": "/api/v1/aspd/moneyflow/daily120",
                "code": "600519",
                "url": "https://qt.gtimg.cn/q=sh600519",
                "file": "/root/workspace/foo/bar.js",
            }),
        })
        detail = out["rec"]["detail"]
        self.assertIn("600519", detail)
        self.assertNotIn("http", detail)
        self.assertNotIn("/api/v1/", detail)
        self.assertNotIn("127.0.0.1", detail)
        self.assertNotIn("/root/", detail)
        self.assertNotIn("gtimg.cn", detail)
        self.assertIn("bar.js", detail)

    def test_result_json_does_not_steal_subject(self):
        news = _action({
            "kind": "tool",
            "label": "mcp_fin_data_news",
            "preview": json.dumps({"source": "flash", "label": "同花快讯", "items": ["x"]}),
        })
        self.assertEqual(news["rec"]["text"], "检索资讯")
        self.assertNotIn("同花快讯", news["rec"]["text"])
        quote = _action({
            "kind": "tool",
            "label": "mcp_fin_data_web_quote",
            "preview": json.dumps({"source": "yfinance 一致预期", "price": 445}),
        })
        self.assertEqual(quote["rec"]["text"], "查询行情")
        self.assertNotIn("一致预期", quote["rec"]["text"])

    def test_placeholder_reasons_not_emitted(self):
        for step in (
            {"kind": "reflect", "label": "思考", "preview": ""},
            {"kind": "reflect", "label": "分析：思考", "preview": ""},
            {"kind": "reflect", "label": "分析：思考研究", "preview": ""},
            {"kind": "reflect", "label": "分析：", "preview": ""},
            {"kind": "reflect", "label": "分析", "preview": "思考"},
        ):
            out = _action(step)
            self.assertFalse(out["emit"], msg=step)
            self.assertFalse(out["rec"]["text"], msg=step)

    def test_short_reason_below_six_chars_skipped(self):
        out = _action({"kind": "reflect", "label": "先查", "preview": "先查"})
        self.assertFalse(out["emit"])

    def test_same_id_reflect_upserts_not_duplicates(self):
        evs = _apply([
            {"id": "step-reflect-1", "kind": "reflect", "label": "", "preview": "", "status": "running"},
            {"id": "step-reflect-1", "kind": "reflect", "label": "用户问帮我选一只基金，先看宽基",
             "preview": "用户问帮我选一只基金，先看宽基", "status": "running"},
            {"id": "step-reflect-1", "kind": "reflect",
             "label": "用户问帮我选一只基金，先看宽基再比净值",
             "preview": "用户问帮我选一只基金，先看宽基再比净值", "status": "success"},
        ])
        reasons = [e for e in evs if e.get("kind") == "reason"]
        self.assertEqual(len(reasons), 1)
        self.assertIn("帮我选一只基金", reasons[0]["text"])
        self.assertNotIn("分析：思考", reasons[0]["text"])

    def test_consecutive_prefix_reasons_merge(self):
        evs = _apply([
            {"id": "a", "kind": "reflect", "preview": "用户说帮我选一只基金。这是普通投资问答。"},
            {"id": "b", "kind": "reflect", "preview": "用户说帮我选一只基金。这是普通投资问答。我拉了数据。"},
            {"id": "c", "kind": "reflect", "preview": "用户说帮我选一只基金。这是普通投资问答。我拉了数据。"},
            {"id": "t1", "kind": "tool", "label": "mcp_fin_data_quote_realtime",
             "preview": json.dumps({"ts_code": "510300.SH", "limit": 6})},
        ])
        reasons = [e for e in evs if e.get("kind") == "reason"]
        ops = [e for e in evs if e.get("kind") == "op"]
        self.assertEqual(len(reasons), 1, msg=evs)
        self.assertEqual(len(ops), 1)
        self.assertIn("我拉了数据", reasons[0]["text"])


if __name__ == "__main__":
    unittest.main()
