# -*- coding: utf-8 -*-
"""fin-data MCP 桥：白名单 + stdio 握手 + 真实只读调用。"""
from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASK = ROOT / "scripts" / "agim_ask.mjs"
MCP = ROOT / "scripts" / "fin_data_mcp.mjs"
NODE = os.environ.get("MYFUND_AGIM_NODE", "node")


def _run(args, timeout=60):
    return subprocess.run(
        [NODE, *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class FinDataMcpBridgeTest(unittest.TestCase):
    def test_tool_gate_allows_fin_data_readonly(self):
        proc = _run([str(ASK), "--self-test-tools"], timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("answer"), "tool-gate-ok")

    def test_mcp_http_self_test(self):
        proc = _run([str(MCP), "--self-test"], timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload.get("ok"), payload)
        by_name = {r["name"]: r for r in payload.get("results") or []}
        self.assertIn("moneyflow", by_name)
        self.assertIn("research", by_name)
        self.assertIn("catalog", by_name)
        self.assertGreaterEqual(int((by_name["catalog"].get("metrics") or {}).get("count") or 0), 1)
        pmi = by_name.get("query_macro_pmi") or {}
        self.assertFalse(pmi.get("isError"), pmi)
        self.assertGreaterEqual(int((pmi.get("metrics") or {}).get("count") or 0), 1, pmi)
        self.assertEqual((pmi.get("metrics") or {}).get("human_label"), "宏观-PMI 数据", pmi)
        self.assertIsNone((pmi.get("metrics") or {}).get("path"), pmi)
        self.assertIsNone((pmi.get("metrics") or {}).get("url"), pmi)
        self.assertFalse((by_name.get("query_post_denied") or {}).get("metrics", {}).get("ok", True))
        self.assertFalse((by_name.get("query_writeish_denied") or {}).get("metrics", {}).get("ok", True))

        wq = by_name.get("web_quote") or {}
        self.assertFalse(wq.get("isError"), wq)
        wq_m = wq.get("metrics") or {}
        self.assertIsNotNone(wq_m.get("price"), wq)
        self.assertIsNotNone(wq_m.get("trailing_pe"), wq)
        self.assertIsNotNone(wq_m.get("target_mean"), wq)

        hk = by_name.get("hk_kline") or {}
        self.assertFalse(hk.get("isError"), hk)
        hk_m = hk.get("metrics") or {}
        self.assertGreaterEqual(int(hk_m.get("count") or 0), 20, hk)
        self.assertTrue(hk_m.get("source"), hk)

        dossier = by_name.get("dossier") or {}
        self.assertFalse(dossier.get("isError"), dossier)
        self.assertEqual((dossier.get("metrics") or {}).get("supported"), False, dossier)

    def test_agim_mcp_handshake_and_moneyflow(self):
        proc = _run([str(ASK), "--self-test-mcp"], timeout=45)
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload.get("ok"), payload)
        tools = payload.get("tools") or []
        self.assertIn("mcp_fin_data_moneyflow", tools)
        self.assertIn("mcp_fin_data_web_quote", tools)
        self.assertIn("mcp_fin_data_hk_kline", tools)
        self.assertIn("mcp_fin_data_catalog", tools)
        self.assertIn("mcp_fin_data_query", tools)
        preview = payload.get("moneyflowPreview") or ""
        self.assertIn("600519", preview)
        self.assertIn("main_net", preview)
        self.assertNotIn("http://", preview)
        self.assertNotIn("127.0.0.1", preview)
        self.assertNotIn("/api/", preview)

    def test_catalog_fund_group(self):
        proc = _run([str(MCP), "--eval-tool", "fin_data_catalog", json.dumps({"group": "fund"})], timeout=40)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertNotEqual(payload.get("ok"), False, payload)
        self.assertGreaterEqual(int(payload.get("count") or 0), 1, payload)
        blob = "\n".join(payload.get("endpoints") or [])
        self.assertIn("/api/v1/tushare/fund/", blob)

    def test_query_macro_pmi_real(self):
        proc = _run(
            [
                str(MCP),
                "--eval-tool",
                "fin_data_query",
                json.dumps(
                    {
                        "path": "/api/v1/tushare/macro/pmi",
                        "params": {
                            "start_m": "202501",
                            "end_m": "202608",
                            "limit": 3,
                            "fields": "month,pmi010000",
                        },
                    }
                ),
            ],
            timeout=40,
        )
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertNotEqual(payload.get("ok"), False, payload)
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:])
        self.assertEqual(payload.get("human_label"), "宏观-PMI 数据")
        self.assertNotIn("path", payload)
        self.assertNotIn("url", payload)
        blob = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("http://", blob)
        self.assertNotIn("https://", blob)
        self.assertNotIn("/api/", blob)
        items = payload.get("items") or []
        self.assertGreaterEqual(len(items), 1, payload)
        self.assertTrue(any("pmi" in str(it).lower() or it.get("month") for it in items), payload)

    def test_query_rejects_write_and_post(self):
        post = _run(
            [str(MCP), "--eval-tool", "fin_data_query", json.dumps({"path": "/api/v1/macro/query"})],
            timeout=20,
        )
        post_body = json.loads(post.stdout.strip().splitlines()[-1])
        self.assertEqual(post_body.get("ok"), False, post_body)
        self.assertRegex(str(post_body.get("error") or ""), r"只读|GET")

        writeish = _run(
            [str(MCP), "--eval-tool", "fin_data_query", json.dumps({"path": "/api/v1/jobs/create"})],
            timeout=20,
        )
        write_body = json.loads(writeish.stdout.strip().splitlines()[-1])
        self.assertEqual(write_body.get("ok"), False, write_body)
        self.assertRegex(str(write_body.get("error") or ""), r"只读|拒绝")


if __name__ == "__main__":
    unittest.main()
