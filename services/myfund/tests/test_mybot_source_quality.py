"""Incident609 regression: encoding, trace statistics and truthful fallback."""
from __future__ import annotations

import codecs
import json
import unittest
from unittest.mock import patch

import httpx

from app import agent_tools_web as web
from app.agent_summary import build_deterministic_chat_summary
from app.research_evidence import read_evidence, record_observation
from app.text_quality import text_quality_issue


class WebBodyDecodingTests(unittest.TestCase):
    def test_gb2312_html_meta_uses_gb18030_superset(self):
        source = '<meta charset="gb2312"><h1>恒生电子600570</h1><p>业绩与风险，𠀀</p>'
        self.assertEqual(web._decode_web_body(source.encode("gb18030"), "text/html"), source)

    def test_http_equiv_and_header_aliases(self):
        for header, meta in [
            ("text/html", '<meta http-equiv="Content-Type" content="text/html; charset=GBK">'),
            ("text/html; charset=gb2312", ""),
            ("text/html; charset='gbk'", ""),
        ]:
            raw = meta + "中文财务数据"
            with self.subTest(header=header):
                self.assertEqual(web._decode_web_body(raw.encode("gbk"), header), raw)

    def test_utf8_default_and_bom(self):
        raw = "<p>收入100，风险仍需核验</p>"
        self.assertEqual(web._decode_web_body(raw.encode(), "text/html"), raw)
        self.assertEqual(web._decode_web_body(codecs.BOM_UTF8 + raw.encode(), "text/html"), raw)
        self.assertEqual(web._decode_web_body(raw.encode("utf-16"), "text/html"), raw)
        self.assertEqual(web._decode_web_body(raw.encode("utf-32"), "text/html"), raw)

    def test_unknown_charset_can_fallback_without_loss(self):
        raw = "<p>业绩分析</p>"
        self.assertEqual(web._decode_web_body(raw.encode(), "text/html; charset=not-a-codec"), raw)

    def test_cap_cut_multibyte_tail_never_inserts_replacements(self):
        raw = "<p>有效中文资料".encode()
        self.assertEqual(web._decode_web_body(raw[:-1], "text/html; charset=utf-8", truncated=True), "<p>有效中文资")
        raw_gbk = '<meta charset="gbk">有效资料'.encode("gbk")
        self.assertEqual(web._decode_web_body(raw_gbk[:-1], "text/html", truncated=True), '<meta charset="gbk">有效资')

    def test_preexisting_corruption_and_binary_body_rejected(self):
        for source in ["600570����业绩", "\x00" * 20]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                web._decode_web_body(source.encode(), "text/html")

    def test_multilingual_article_not_rejected_by_language(self):
        for text in ["Прогноз прибыли компании", "日本語の財務資料", "An article mentions � once among many ordinary words and dates."]:
            self.assertIsNone(text_quality_issue(text))


class WebFetchQualityTests(unittest.IsolatedAsyncioTestCase):
    async def _fetch(self, body, content_type="text/html", *, cap=None):
        real_client = httpx.AsyncClient
        def handler(request):
            return httpx.Response(200, headers={"content-type": content_type}, content=body)
        transport = httpx.MockTransport(handler)
        def client(**kwargs):
            kwargs.pop("transport", None)
            return real_client(transport=transport, **kwargs)
        with patch.object(web, "public_http_url_error", return_value=None), patch.object(httpx, "AsyncClient", side_effect=client):
            if cap is None:
                return await web._h_web_fetch({"url": "https://public.example/report"})
            with patch.object(web, "WEB_FETCH_MAX_BYTES", cap):
                return await web._h_web_fetch({"url": "https://public.example/report"})

    async def test_actual_fetch_decodes_html_meta_not_response_default(self):
        body = '<meta charset="gb2312"><p>恒生电子：营收与风险</p>'.encode("gb18030")
        self.assertEqual(await self._fetch(body), "恒生电子：营收与风险")

    async def test_corrupted_fetch_is_failure_not_success_text(self):
        output = await self._fetch("����财务数据".encode())
        self.assertTrue(output.startswith("抓取失败:"))
        self.assertNotIn("�", output)

    async def test_byte_cap_still_enforced_without_network(self):
        output = await self._fetch(b"<p>" + b"A" * 5000, cap=128)
        self.assertIn("已截断", output)
        self.assertLess(len(output), 200)


class IncidentFallbackTests(unittest.TestCase):
    def _summary(self, events, reason="主执行墙钟已耗尽"):
        return build_deterministic_chat_summary("分析股票600570", events=events, reason=reason, elapsed_sec=305.9)

    def test_full_trace_count_not_last_three_and_catalog_not_fact(self):
        events = [{"kind": "tool", "label": "web_quote", "text": f"合成行情{number}，尚需核验"} for number in range(38)]
        events.extend([
            {"kind": "tool", "label": "web_fetch", "text": "恒生����乱码"},
            {"kind": "tool", "label": "fin_data_catalog", "text": json.dumps({"ok": True, "keyword": "top10", "items": ["only schema"]})},
            {"kind": "tool", "label": "fin_data_catalog", "text": json.dumps({"ok": True, "keyword": "sector", "items": ["only schema"]})},
        ])
        output = self._summary(events)
        self.assertIn("全程取得 38 条非空资料返回", output)
        self.assertIn("工具调用：41 次", output)
        self.assertIn("研究执行时间预算已用尽", output)
        self.assertIn("编码损坏或不可读返回：1 次", output)
        self.assertNotIn("only schema", output)
        self.assertNotIn("fin_data_catalog：", output)
        self.assertNotIn("�", output)
        self.assertNotIn("待上游恢复", output)

    def test_catalog_and_garble_alone_cannot_claim_evidence(self):
        output = self._summary([
            {"kind": "tool", "label": "web_fetch", "text": "����600570"},
            {"kind": "tool", "label": "data_index_search", "text": '{"matched":1,"items":["catalog"]}'},
        ])
        self.assertIn("数据获取：未取得数据", output)
        self.assertIn("无法确认请求中的事实", output)
        self.assertNotIn("数据源或模型上游调用失败", output)

    def test_wall_budget_has_primary_reason_with_separate_source_failure(self):
        output = self._summary([{"kind": "tool", "label": "fin_data_query", "text": "查询失败: HTTP 404"}])
        self.assertIn("研究执行时间预算已用尽", output)
        self.assertIn("数据源或模型上游调用失败", output)
        self.assertNotIn("工具或上游调用超时", output)

    def test_budget_and_real_call_timeout_are_reported_separately(self):
        output = self._summary([{"kind": "tool", "label": "web_quote", "text": "工具执行超时: timeout"}])
        self.assertIn("研究执行时间预算已用尽", output)
        self.assertIn("部分工具或模型调用超时", output)

    def test_blank_payload_counts_as_unavailable_not_success(self):
        output = self._summary([{"kind": "tool", "label": "web_fetch", "text": ""}])
        self.assertIn("工具调用：1 次；失败或空结果：1 次", output)

    def test_structured_payload_is_not_dumped_as_verified_conclusion(self):
        output = self._summary([{"kind": "tool", "label": "fin_data_query", "text": '{"ok":true,"data":[{"revenue":100}]}'}])
        self.assertIn("结构化数据，尚未完成核验与解读", output)
        self.assertNotIn('"revenue"', output)
        self.assertIn("不代表事实已核验", output)

    def test_corrupt_receipt_cannot_back_verified_findings(self):
        context = {"surface": "mybot_local", "_mybot_research": True, "user_id": 1, "bot_id": 2, "run_id": 3, "_mybot_research_tools": ["web_fetch"]}
        result = record_observation(context, "web_fetch", {"url": "https://example.com/report"}, "����600570")
        self.assertEqual(result["code"], "unreadable_observation")
        self.assertEqual(read_evidence(context)["total"], 0)
