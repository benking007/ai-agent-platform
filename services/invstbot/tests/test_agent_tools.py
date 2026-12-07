# -*- coding: utf-8 -*-
"""app.agent_tools 单元测试：注册表契约 / 缺参 / 压缩 / mock 上游。"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import agent_tools as at
from app.agent_tools import (
    TOOL_REGISTRY,
    compact_json,
    invoke_tool,
    openai_tools,
    shutdown_ifund_mcp,
    shutdown_user_data_mcp,
)
from app.asset_registry import configured_guides, get_asset_registry
from app.guides_files import GUIDES_DIR

EXPECTED_STATIC_TOOL_KEYS = (
    "load_analysis_guide",
    "dispatch_subagent",
    "quote_a_realtime",
    "quote_hk_realtime",
    "quote_us_realtime",
    "quote_index_realtime",
    "quote_precious_metals",
    "kline_a_daily",
    "kline_hk_daily",
    "read_run_file",
    "read_child_result",
    "read_snapshot_file",
    "ask_user",
    "propose_task",
    "web_quote",
    "factor_insight",
    "stock_daily_basic",
    "fina_indicator",
    "fina_statement",
    "moneyflow",
    "research",
    "announcements",
    "news",
    "flow_trade",
    "corporate_events",
    "fund_nav",
    "fund_basic",
    "fund_portfolio",
    "etf_daily",
    "rate_shibor",
    "rate_yc_cb",
    "rate_lpr",
    "macro_pmi",
    "stock_search",
    "stock_dossier",
    "hk_ggt",
    "agim_now",
    "memory_search",
    "memory_save",
    "list_skills",
    "read_skill",
    "data_index_search",
    "stock_screen",
    "factor_screen",
    "fin_data_catalog",
    "fin_data_query",
    "web_search",
    "web_fetch",
)
EXPECTED_STATIC_CONTRACT_SHA256 = (
    "35d9a28fd38d8652f10fd56146e6dd5eb693ef78cb3b716c9710a38be50e22e8"
)


def tearDownModule():
    import asyncio

    try:
        asyncio.run(shutdown_user_data_mcp())
    except Exception:
        pass
    try:
        asyncio.run(shutdown_ifund_mcp())
    except Exception:
        pass


class TestRegistry(unittest.TestCase):
    def test_count_and_unique_names(self):
        names = list(TOOL_REGISTRY)
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(
            # Bot/domain tools may register during imports; the static tools
            # must remain complete and preserve their relative order.
            [name for name in names if name in EXPECTED_STATIC_TOOL_KEYS],
            list(EXPECTED_STATIC_TOOL_KEYS),
        )

    def test_static_contract_hash_and_registry_singleton(self):
        from app import agent_tool_registry

        self.assertIs(TOOL_REGISTRY, agent_tool_registry.TOOL_REGISTRY)
        payload = [
            {
                "key": key,
                "description": TOOL_REGISTRY[key].description,
                "schema": TOOL_REGISTRY[key].schema,
                "handler": (
                    f"{TOOL_REGISTRY[key].handler.__module__}."
                    f"{TOOL_REGISTRY[key].handler.__qualname__}"
                ),
            }
            for key in EXPECTED_STATIC_TOOL_KEYS
        ]
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        self.assertEqual(
            hashlib.sha256(encoded).hexdigest(),
            EXPECTED_STATIC_CONTRACT_SHA256,
        )

    def test_required_surface(self):
        for name in (
            "quote_a_realtime",
            "quote_hk_realtime",
            "quote_us_realtime",
            "quote_index_realtime",
            "quote_precious_metals",
            "kline_a_daily",
            "kline_hk_daily",
            "web_quote",
            "stock_daily_basic",
            "fina_indicator",
            "fina_statement",
            "moneyflow",
            "fund_nav",
            "agim_now",
            "load_analysis_guide",
            "memory_search",
            "memory_save",
            "list_skills",
            "read_skill",
            "fin_data_catalog",
            "fin_data_query",
            "web_search",
            "web_fetch",
            "ask_user",
            "propose_task",
        ):
            self.assertIn(name, TOOL_REGISTRY, name)

    def test_spec_shape(self):
        for name, spec in TOOL_REGISTRY.items():
            self.assertEqual(spec.name, name)
            self.assertTrue(spec.description)
            self.assertIsInstance(spec.schema, dict)
            self.assertEqual(spec.schema.get("type"), "function")
            params = spec.schema.get("parameters") or {}
            self.assertEqual(params.get("type"), "object")
            self.assertIn("properties", params)
            self.assertIs(params.get("additionalProperties"), False)
            self.assertTrue(callable(spec.handler))

    def test_openai_tools_shape(self):
        tools = openai_tools()
        self.assertEqual(len(tools), len(TOOL_REGISTRY))
        first = tools[0]
        self.assertEqual(first["type"], "function")
        self.assertIn("name", first["function"])
        self.assertIn("parameters", first["function"])

    def test_model_visible_descriptions_keep_strategy_limits(self):
        from app.agent_tool_registry import (
            FIN_DATA_PRESET_STRATEGY_COUNT,
            FIN_DATA_QUERY_CONDITIONS_NOTE,
        )

        tools = {
            item["function"]["name"]: item["function"]["description"]
            for item in openai_tools()
        }
        count_text = f"{FIN_DATA_PRESET_STRATEGY_COUNT} 个"
        self.assertEqual(FIN_DATA_PRESET_STRATEGY_COUNT, 39)
        self.assertIn(f"{count_text}预设策略", tools["stock_screen"])
        self.assertIn(f"{count_text}预设策略", tools["factor_screen"])
        self.assertNotIn("42 个预设策略", tools["factor_screen"])
        self.assertIn("默认最近已发布交易日", tools["factor_screen"])
        self.assertIn("响应会告知实际数据日期", tools["factor_insight"])
        self.assertIn("strategy 必须是 fin-data 预设策略 key", tools["fin_data_query"])
        self.assertIn(FIN_DATA_QUERY_CONDITIONS_NOTE, tools["fin_data_query"])
        self.assertIn("trade_date=YYYYMMDD 必填", tools["flow_trade"])
        self.assertIn("至少提供一个", tools["stock_daily_basic"])
        self.assertEqual(
            TOOL_REGISTRY["stock_daily_basic"].schema["parameters"]["required"],
            ["symbol"],
        )


class TestHandlersLocal(unittest.IsolatedAsyncioTestCase):
    async def test_missing_symbol_is_text(self):
        text = await invoke_tool("quote_a_realtime", {})
        self.assertIn("缺少", text)
        self.assertLess(len(text), 200)

    async def test_unknown_tool(self):
        text = await invoke_tool("not_a_real_tool", {})
        self.assertIn("未知工具", text)

    async def test_web_search_missing_query(self):
        text = await invoke_tool("web_search", {})
        self.assertIn("缺少 query", text)

    def test_web_search_schema_optional_filters(self):
        spec = TOOL_REGISTRY["web_search"]
        props = spec.schema["parameters"]["properties"]
        self.assertIn("query", spec.schema["parameters"]["required"])
        self.assertNotIn("time_range", spec.schema["parameters"].get("required") or [])
        self.assertNotIn("category", spec.schema["parameters"].get("required") or [])
        self.assertEqual(
            props["time_range"]["enum"], ["none", "day", "week", "month", "year"]
        )
        self.assertEqual(props["category"]["enum"], ["general", "news", "it", "science"])
        self.assertIn("SearXNG", spec.description)
        self.assertEqual(at.WEB_SEARCH_MIN_INTERVAL, 0.8)

    async def test_web_fetch_intranet_rejected(self):
        text = await invoke_tool("web_fetch", {"url": "http://127.0.0.1/"})
        self.assertIn("内网", text)

    async def test_web_fetch_streams_and_caps_response_bytes(self):
        """P2-8：响应体按字节上限流式截断；非文本类型直接拒绝；不读完 GB 级流。"""
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from app import agent_tools_web as web

        sent = {"bytes": 0}

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):  # noqa: D401 - silence test server
                pass

            def do_GET(self):  # noqa: N802
                if self.path == "/binary":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    self.wfile.write(b"\x00" * 1024)
                    return
                if self.path == "/small":
                    body = "<html><body><p>你好 world</p></body></html>".encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                # /huge：chunked 无限流，只有客户端主动断开才结束
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                chunk = b"<p>" + b"A" * 8189 + b"</p>"
                try:
                    for _ in range(4096):  # 最多 32 MiB，远大于上限
                        self.wfile.write(f"{len(chunk):x}\r\n".encode())
                        self.wfile.write(chunk + b"\r\n")
                        self.wfile.flush()
                        sent["bytes"] += len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with (
                patch.object(web, "public_http_url_error", return_value=None),
                patch.object(web, "_ip_blocked", return_value=False),
                patch.object(web, "WEB_FETCH_MAX_BYTES", 64 * 1024),
            ):
                small = await web._h_web_fetch(
                    {"url": f"http://127.0.0.1:{port}/small"}
                )
                self.assertEqual(small, "你好 world")

                binary = await web._h_web_fetch(
                    {"url": f"http://127.0.0.1:{port}/binary"}
                )
                self.assertIn("非文本内容", binary)

                huge = await web._h_web_fetch({"url": f"http://127.0.0.1:{port}/huge"})
        finally:
            server.shutdown()
            server.server_close()
        self.assertIn("已截断", huge)
        self.assertIn("KiB", huge)
        self.assertLessEqual(len(huge), web.WEB_FETCH_MAX_CHARS)
        # 服务端最多只多发了几个 chunk 就被断开，绝不是 32 MiB 全量。
        self.assertLess(sent["bytes"], 1024 * 1024)

    async def test_agim_now(self):
        text = await invoke_tool("agim_now", {})
        payload = json.loads(text)
        self.assertEqual(payload.get("tz"), "Asia/Shanghai")
        self.assertTrue(payload.get("now"))

    async def test_ask_user_and_propose_task_json(self):
        asked = json.loads(
            await invoke_tool(
                "ask_user",
                {
                    "question": "阈值？",
                    "choices": ["10", "20"],
                    "allow_custom": True,
                },
            )
        )
        self.assertEqual(asked["ask_user"]["question"], "阈值？")
        self.assertEqual(asked["ask_user"]["choices"], ["10", "20"])
        proposed = json.loads(
            await invoke_tool(
                "propose_task",
                {
                    "name": "盯盘",
                    "task_type": "W3_CONDITION",
                    "schedule_type": "interval",
                    "schedule_value": "30m",
                    "symbols": ["600519"],
                },
            )
        )
        self.assertEqual(proposed["proposal"]["name"], "盯盘")
        self.assertEqual(proposed["proposal"]["symbols"], ["600519"])

    async def test_load_analysis_guide_all(self):
        titles = {
            "fund": "公募基金分析框架",
            "stock": "个股分析框架",
            "gold": "黄金/贵金属分析框架",
            "bond": "债券/利率分析框架",
            "macro": "宏观/经济分析框架",
            "gold_silver_analysis": "金银综合分析",
        }
        spec = TOOL_REGISTRY["load_analysis_guide"]
        params = spec.schema["parameters"]["properties"]["guide"]
        self.assertEqual(params["enum"], list(get_asset_registry().guide_types))
        self.assertEqual(spec.icon, "📚")
        for guide, title in titles.items():
            text = await invoke_tool("load_analysis_guide", {"guide": guide})
            expected = (GUIDES_DIR / configured_guides()[guide]).read_text(
                encoding="utf-8"
            )
            self.assertIn(title, text, guide)
            self.assertTrue(text.startswith(expected[:80]), guide)
            self.assertGreater(len(text), 4000, guide)
            self.assertLessEqual(len(text), at.GUIDE_MAX_CHARS)
            self.assertNotIn("已截断", text)

    async def test_load_analysis_guide_invalid(self):
        text = await invoke_tool("load_analysis_guide", {"guide": "crypto"})
        self.assertIn("guide 必须是", text)
        self.assertIn("fund", text)
        missing = await invoke_tool("load_analysis_guide", {})
        self.assertIn("guide 必须是", missing)

    async def test_list_and_read_gold_silver_analysis_skill(self):
        at.invalidate_skill_cache()
        catalog = at.list_skill_catalog()
        match = next(
            (item for item in catalog if item["name"] == "gold-silver-analysis"),
            None,
        )
        self.assertIsNotNone(match)
        self.assertTrue(str(match["description"]).strip())
        listed = json.loads(await invoke_tool("list_skills", {}))
        listed_match = next(
            (
                item
                for item in listed["skills"]
                if item["name"] == "gold-silver-analysis"
            ),
            None,
        )
        self.assertIsNotNone(listed_match)
        self.assertTrue(str(listed_match["description"]).strip())

        text = await invoke_tool("read_skill", {"name": "gold-silver-analysis"})
        expected = (ROOT / "skills" / "gold-silver-analysis" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.assertTrue(text.startswith(expected[:80]))
        self.assertIn("金银综合分析", text)
        self.assertIn("## 2.5 表达规范", text)
        self.assertLessEqual(len(text), at.SKILL_BODY_MAX_CHARS)

    async def test_bad_statement_type(self):
        text = await invoke_tool("fina_statement", {"symbol": "600519", "statement": "foo"})
        self.assertIn("参数错误", text)

    async def test_quote_mocked(self):
        fake = {
            "source": "open_financedb:rt_k",
            "partial": False,
            "missing_codes": [],
            "items": [
                {
                    "symbol": "sh600519",
                    "name": "贵州茅台",
                    "close": 1400.12,
                    "last": 1400.12,
                    "change": None,
                    "change_percent": None,
                }
            ],
            "unavailable_fields": {"change": "源没有该字段"},
        }
        with patch.object(
            at, "_fetch_a_share_realtime", new=AsyncMock(return_value=fake)
        ) as mocked:
            text = await invoke_tool("quote_a_realtime", {"symbol": "600519"})
        mocked.assert_awaited()
        self.assertEqual(mocked.await_args.args[0], ["sh600519"])
        payload = json.loads(text)
        self.assertEqual(payload["items"][0]["name"], "贵州茅台")
        self.assertIsNone(payload["items"][0]["change"])

    def test_security_normalizers_delegate_to_identity_resolver(self):
        self.assertEqual(at._a_rt("代码：600519"), "sh600519")
        self.assertEqual(at._a_ts_code("430047"), "430047.BJ")
        self.assertEqual(at._hk_rt("700"), "hk00700")
        self.assertEqual(at._us_rt("$brk.b"), "usBRK.B")
        self.assertEqual(at._index_rt("000300"), "sh000300")
        self.assertEqual(at._fund_ts("005827"), "005827.OF")

    async def test_stock_search_expands_market_candidates_and_tags_results(self):
        async def fake_get(path, params):
            if path == "/api/v1/findata/hk/basic":
                self.assertEqual(params["ts_code"], "00700.HK")
                return {"items": [{"ts_code": "00700.HK", "name": "腾讯控股"}]}
            raise AssertionError(path)

        with patch.object(
            at, "_identity_catalog_records", return_value=[]
        ), patch.object(at, "_fin_get", new=AsyncMock(side_effect=fake_get)) as mocked, patch(
            "app.open_masterdata.fetch_point", return_value={"items": []}
        ) as opened:
            text = await invoke_tool("stock_search", {"q": "00700"})

        payload = json.loads(text)
        paths = [call.args[0] for call in mocked.await_args_list]
        self.assertIn("/api/v1/findata/hk/basic", paths)
        self.assertNotIn("/api/v1/findata/stock/basic", paths)
        self.assertEqual(opened.call_args.args[0], "stock_basic")
        self.assertEqual(opened.call_args.kwargs["code"], "000700.SZ")
        self.assertEqual(payload["items"][0]["market"], "HK")
        self.assertEqual(payload["items"][0]["market_label"], "港股·港交所")
        self.assertNotEqual(payload["items"][0].get("asset_kind"), "equity")

    async def test_stock_search_prefers_master_type_and_blank_us_venue(self):
        async def fake_get(path, params):
            self.assertEqual(path, "/api/v1/instruments")
            if params.get("market") == "HK":
                self.assertEqual(params["code"], "02800")
                return {
                    "source": "core_instruments",
                    "items": [
                        {
                            "market": "HK",
                            "code": "02800",
                            "symbol": "02800.HK",
                            "name": "盈富基金",
                            "instrument_type": "etf",
                            "exchange": "HKEX",
                            "governance_flag": "active",
                        }
                    ],
                }
            if params.get("market") == "US":
                self.assertEqual(params["code"], "AAPL")
                return {
                    "source": "core_instruments",
                    "items": [
                        {
                            "market": "US",
                            "code": "AAPL",
                            "symbol": "AAPL.US",
                            "name": "Apple",
                            "instrument_type": "equity",
                            "exchange": None,
                            "governance_flag": "unclassified",
                        }
                    ],
                }
            raise AssertionError(path)

        with patch.object(
            at, "_identity_catalog_records", return_value=[]
        ), patch.object(at, "_fin_get", new=AsyncMock(side_effect=fake_get)) as mocked:
            hk_text = await invoke_tool("stock_search", {"q": "02800"})
            us_text = await invoke_tool("stock_search", {"q": "AAPL"})

        hk = json.loads(hk_text)
        us = json.loads(us_text)
        self.assertEqual(hk["source"], "core_instruments")
        self.assertEqual(hk["items"][0]["asset_kind"], "etf")
        self.assertEqual(hk["items"][0]["exchange"], "HKEX")
        self.assertFalse(hk["ambiguous"])
        self.assertEqual(us["items"][0]["exchange"], "")
        self.assertNotEqual(us["items"][0]["exchange"], "NASDAQ")
        self.assertEqual(us["items"][0]["asset_kind"], "equity")
        paths = [call.args[0] for call in mocked.await_args_list]
        self.assertTrue(all(path == "/api/v1/instruments" for path in paths))

    async def test_hk_kline_routes_when_type_is_open(self):
        rows = [{"trade_date": "20260831", "close": 300.0}]
        with patch.object(
            at, "_fin_get", new=AsyncMock(return_value={"count": 1, "items": rows})
        ) as mocked:
            text = await invoke_tool(
                "kline_hk_daily", {"symbol": "00700", "period": "1d"}
            )

        mocked.assert_awaited_once()
        self.assertEqual(mocked.await_args.args[0], "/api/v1/findata/hk/quote/daily")
        self.assertEqual(mocked.await_args.args[1]["ts_code"], "00700.HK")
        payload = json.loads(text)
        self.assertTrue(payload["available"])
        self.assertEqual(payload["source"], "tushare_hk_daily")

    async def test_handler_does_not_raise_on_upstream(self):
        from fastapi import HTTPException

        with patch.object(
            at,
            "_proxy_get",
            new=AsyncMock(side_effect=HTTPException(status_code=502, detail="上游挂了")),
        ):
            text = await invoke_tool("web_quote", {"symbol": "AAPL", "market": "US"})
        self.assertIn("上游", text)

    async def test_fin_data_4xx_tells_model_not_to_retry_as_is(self):
        from fastapi import HTTPException

        reject = HTTPException(
            status_code=502,
            detail="上游拒绝该请求（参数/路径不合法，请修正后重试，勿原样重复）：HTTP 422 field required",
        )
        with patch.object(at, "_proxy_get", new=AsyncMock(side_effect=reject)):
            query_text = await invoke_tool(
                "fin_data_query",
                {"path": "/api/v1/findata/stock/quote/daily"},
            )
            quote_text = await invoke_tool(
                "web_quote", {"symbol": "AAPL", "market": "US"}
            )
        query_payload = json.loads(query_text)
        self.assertEqual(query_payload["error"], "fin_data_upstream_http_error")
        self.assertIn("请修正参数，不要原样重试", query_payload["hint"])
        self.assertIn("请修正参数，不要原样重试", query_payload["message"])
        self.assertIn("请修正参数，不要原样重试", quote_text)

    async def test_fin_data_5xx_keeps_retryable_hint(self):
        from fastapi import HTTPException

        fault = HTTPException(
            status_code=502,
            detail="fin-data 上游故障（可重试）(HTTP 503): unavailable",
        )
        with patch.object(at, "_proxy_get", new=AsyncMock(side_effect=fault)):
            query_text = await invoke_tool(
                "fin_data_query",
                {"path": "/api/v1/findata/stock/quote/daily"},
            )
            quote_text = await invoke_tool(
                "web_quote", {"symbol": "AAPL", "market": "US"}
            )
        query_payload = json.loads(query_text)
        self.assertIn("上游故障（可重试）", query_payload["message"])
        self.assertNotEqual(query_payload["hint"], "请修正参数，不要原样重试")
        self.assertIn("上游故障（可重试）", quote_text)
        self.assertNotIn("请修正参数，不要原样重试", quote_text)

    async def test_stalled_flash_news_declares_and_switches_to_global(self):
        today = date.today()
        stale = (today - timedelta(days=1)).isoformat()
        current = today.isoformat()

        async def fake_get(path, _params):
            if path == "/api/v1/sources/ths_flash/search":
                return {"items": [{"publish_time": f"{current} 09:00:00"}]}
            if path == "/api/v1/sources/ths_flash/latest":
                return {"items": [{"create_time": f"{stale} 09:00:00"}]}
            if path == "/api/v1/aspd/news/global":
                return {"items": [{"publish_time": f"{current} 10:00:00"}]}
            raise AssertionError(path)

        with patch.object(at, "_fin_get", new=AsyncMock(side_effect=fake_get)) as mocked:
            text = await invoke_tool("news", {"source": "flash", "q": "金银"})

        payload = json.loads(text)
        self.assertEqual(mocked.await_count, 3)
        self.assertTrue(payload["source_stalled"])
        self.assertIn("源停滞", payload["declaration"])
        self.assertEqual(payload["source_health"]["latest_index_date"], stale)
        self.assertEqual(payload["active_source"], "/api/v1/aspd/news/global")
        self.assertTrue(payload["fallback"]["ok"])

    async def test_stalled_global_news_switches_to_web_search(self):
        today = date.today()
        stale = (today - timedelta(days=1)).isoformat()

        with patch.object(
            at,
            "_fin_get",
            new=AsyncMock(
                return_value={"items": [{"publish_time": f"{stale} 23:59:59"}]}
            ),
        ), patch.object(
            at,
            "_news_web_fallback",
            new=AsyncMock(
                return_value={
                    "source": "web_search",
                    "ok": True,
                    "query": "金银",
                    "result": "Reuters 运行日金银新闻",
                }
            ),
        ) as web_fallback:
            text = await invoke_tool("news", {"source": "global", "q": "金银"})

        payload = json.loads(text)
        web_fallback.assert_awaited_once_with("金银")
        self.assertTrue(payload["source_stalled"])
        self.assertEqual(payload["source_health"]["latest_index_date"], stale)
        self.assertEqual(payload["active_source"], "web_search")
        self.assertTrue(payload["fallback"]["web_search"]["ok"])

    async def test_news_freshness_policy_can_accept_previous_day(self):
        stale = (date.today() - timedelta(days=1)).isoformat()

        with patch(
            "app.automation_config.get_automation_config",
            return_value=SimpleNamespace(news_request_stale_days=1),
        ), patch.object(
            at,
            "_fin_get",
            new=AsyncMock(
                return_value={"items": [{"publish_time": f"{stale} 23:59:59"}]}
            ),
        ), patch.object(
            at, "_news_web_fallback", new=AsyncMock()
        ) as web_fallback:
            text = await invoke_tool("news", {"source": "global", "q": "金银"})

        payload = json.loads(text)
        web_fallback.assert_not_awaited()
        self.assertEqual(payload["source_health"]["status"], "healthy")
        self.assertEqual(payload["source_health"]["stale_after_days"], 1)
        self.assertFalse(payload["fallback"]["attempted"])

    def test_news_source_health_can_require_same_day_index(self):
        today = date.today()
        stale = (today - timedelta(days=1)).isoformat()

        health = at.news_source_health(
            {"items": [{"publish_time": stale}]}, today=today, stale_days=0
        )

        self.assertEqual(health["status"], "stalled")
        self.assertEqual(health["stale_after_days"], 0)

    async def test_fresh_flash_news_does_not_use_fallback(self):
        current = date.today().isoformat()

        async def fake_get(path, _params):
            if path == "/api/v1/sources/ths_flash/search":
                # 旧关键词命中不能误判整个新闻源停滞。
                return {"items": [{"date": "2024-01-01"}]}
            if path == "/api/v1/sources/ths_flash/latest":
                return {"items": [{"create_time": f"{current} 10:00:00"}]}
            raise AssertionError(path)

        with patch.object(
            at,
            "_fin_get",
            new=AsyncMock(side_effect=fake_get),
        ) as mocked:
            text = await invoke_tool("news", {"source": "flash", "q": "金银"})

        payload = json.loads(text)
        self.assertEqual(mocked.await_count, 2)
        self.assertEqual(payload["source_health"]["status"], "healthy")
        self.assertFalse(payload["fallback"]["attempted"])

    async def test_flash_and_global_failure_attempts_web_news_search(self):
        with patch.object(
            at,
            "_fin_get",
            new=AsyncMock(side_effect=RuntimeError("news upstream down")),
        ), patch.object(
            at,
            "_news_web_fallback",
            new=AsyncMock(
                return_value={
                    "source": "web_search",
                    "ok": True,
                    "query": "金银",
                    "result": "来源: test",
                }
            ),
        ) as web_fallback:
            text = await invoke_tool("news", {"source": "flash", "q": "金银"})

        payload = json.loads(text)
        web_fallback.assert_awaited_once_with("金银")
        self.assertIn("源停滞", payload["declaration"])
        self.assertEqual(payload["active_source"], "web_search")
        self.assertTrue(payload["fallback"]["web_search"]["ok"])

    async def test_web_quote_defaults_to_hybrid_auto_source(self):
        with patch.object(
            at,
            "_proxy_get",
            new=AsyncMock(return_value={"success": True, "source": "google_finance"}),
        ) as mocked:
            text = await invoke_tool("web_quote", {"symbol": "AAPL", "market": "US"})

        self.assertEqual(mocked.await_args.args[1]["source"], "auto")
        self.assertIsNone(mocked.await_args.kwargs["timeout"])
        self.assertEqual(json.loads(text)["source"], "google_finance")

    async def test_kline_daily_uses_tushare_stock_daily(self):
        rows = [{"trade_date": "20260831", "close": "12.3", "open": "12.0"}]
        with patch.object(
            at, "_fetch_a_share_daily", new=AsyncMock(return_value=rows)
        ) as mocked:
            text = await invoke_tool(
                "kline_a_daily",
                {
                    "symbol": "002155",
                    "period": "1d",
                    "fq": 2,
                    "start_date": "2026-01-01",
                    "end_date": "2026-08-31",
                },
            )

        mocked.assert_awaited_once_with("002155", "20260101", "20260831", 120)
        payload = json.loads(text)
        self.assertEqual(payload["source"], "open_financedb:daily")
        self.assertEqual(payload["source_path"], "/v1/datasets/daily/rows")
        self.assertEqual(payload["query"]["code"], "002155.SZ")
        self.assertEqual(payload["decimal_json"], "string")
        self.assertIsInstance(payload["rows"][0]["close"], str)
        self.assertEqual(payload["ts_code"], "002155.SZ")
        self.assertTrue(payload["available"])
        self.assertEqual(payload["requested_period"], "1d")
        self.assertEqual(payload["actual_period"], "1d")
        self.assertEqual(payload["requested_fq"], 2)
        self.assertFalse(payload["fq_applied"])
        self.assertEqual(payload["data_as_of"], "20260831")
        self.assertEqual(payload["rows"], rows)

    async def test_kline_daily_index_uses_index_daily(self):
        rows = [{"trade_date": "20260831", "close": 3500.0}]
        with patch.object(
            at, "_fin_get", new=AsyncMock(return_value={"count": 1, "items": rows})
        ) as mocked:
            text = await invoke_tool(
                "kline_a_daily", {"symbol": "000001.SH", "period": "1d"}
            )

        args = mocked.await_args.args
        self.assertEqual(args[0], "/api/v1/findata/index/quote/daily")
        self.assertEqual(args[1]["ts_code"], "000001.SH")
        self.assertEqual(args[1]["limit"], 120)
        payload = json.loads(text)
        self.assertEqual(payload["source"], "tushare_index_daily")
        self.assertEqual(payload["ts_code"], "000001.SH")
        self.assertTrue(payload["available"])

    async def test_kline_daily_unsupported_asset_returns_business_message(self):
        with patch.object(at, "_fin_get", new=AsyncMock()) as mocked:
            text = await invoke_tool(
                "kline_a_daily", {"symbol": "AAPL", "period": "1d"}
            )

        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertFalse(payload["available"])
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["reason"], "no_daily_source")
        self.assertIn("无可用日线源", payload["note"])

    async def test_long_kline_daily_uses_structured_compact(self):
        rows = [
            {
                "trade_date": str(20260101 + index),
                "ts_code": "600570.SH",
                "open": str(index + 0.5),
                "high": str(index + 1.5),
                "low": str(index + 0.25),
                "close": str(index + 1.0),
                "vol": str((index + 1) * 1000),
                "padding": "长字段" * 80,
            }
            for index in range(120)
        ]
        with patch.object(
            at,
            "_fetch_a_share_daily",
            new=AsyncMock(return_value=rows),
        ):
            text = await invoke_tool(
                "kline_a_daily",
                {
                    "symbol": "600570",
                    "start_date": "2026-01-01",
                    "end_date": "2026-05-01",
                },
            )

        payload = json.loads(text)
        self.assertEqual(payload["schema"], "kline_compact/v1")
        self.assertEqual(payload["symbol"], "600570.SH")
        self.assertEqual(payload["source_row_count"], 120)
        self.assertEqual(payload["moving_averages"]["ma20"], 110.5)
        self.assertEqual(payload["moving_averages"]["derived_from"], "decimal strings")
        self.assertIsInstance(payload["recent"][-1]["close"], str)
        self.assertNotIn("已截断", text)

    async def test_coarse_kline_periods_return_explicit_daily_resolution(self):
        rows = [{"trade_date": "20260831", "close": 12.3}]
        for requested_period in ("1w", "1mon", "1q", "1y"):
            with self.subTest(period=requested_period):
                with patch.object(
                    at,
                    "_fin_get",
                    new=AsyncMock(return_value={"count": 1, "items": rows}),
                ) as mocked:
                    text = await invoke_tool(
                        "kline_a_daily",
                        {"symbol": "002155", "period": requested_period, "fq": 2},
                    )

                self.assertEqual(
                    mocked.await_args.args[0], "/api/v1/findata/stock/quote/daily"
                )
                payload = json.loads(text)
                self.assertEqual(payload["requested_period"], requested_period)
                self.assertEqual(payload["actual_period"], "1d")
                self.assertFalse(payload["period_fulfilled"])
                self.assertEqual(payload["requested_fq"], 2)
                self.assertFalse(payload["fq_applied"])
                self.assertIn("without aggregation", payload["note"])

    async def test_kline_daily_empty_returns_structured_degradation(self):
        with patch.object(
            at,
            "_fetch_a_share_daily",
            new=AsyncMock(return_value=[]),
        ) as mocked:
            text = await invoke_tool(
                "kline_a_daily",
                {
                    "symbol": "002155",
                    "start_date": "2026-01-01",
                    "end_date": "2026-08-31",
                },
            )

        self.assertEqual(mocked.await_count, 1)
        payload = json.loads(text)
        self.assertFalse(payload["available"])
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["reason"], "daily_source_empty")
        self.assertEqual(payload["source"], "open_financedb:daily")
        self.assertEqual(payload["rows"], [])

    async def test_kline_daily_error_returns_structured_degradation(self):
        with (
            patch.object(
                at,
                "_fetch_a_share_daily",
                new=AsyncMock(side_effect=RuntimeError("upstream unavailable")),
            ) as mocked,
            patch.object(at.logger, "warning") as warning,
        ):
            text = await invoke_tool(
                "kline_a_daily",
                {
                    "symbol": "002155",
                    "start_date": "2026-01-01",
                    "end_date": "2026-08-31",
                },
            )

        self.assertEqual(mocked.await_count, 1)
        self.assertTrue(warning.called)
        self.assertIn("open_financedb:daily", str(warning.call_args))
        payload = json.loads(text)
        self.assertFalse(payload["available"])
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["reason"], "daily_source_unavailable")
        self.assertEqual(payload["source"], "open_financedb:daily")
        self.assertEqual(payload["rows"], [])

    async def test_intraday_kline_degrades_without_calling_upstream(self):
        with patch.object(at, "_fin_get", new=AsyncMock()) as mocked:
            text = await invoke_tool(
                "kline_hk_daily", {"symbol": "00700", "period": "5m"}
            )

        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertFalse(payload["available"])
        self.assertEqual(payload["reason"], "intraday_kline_source_unavailable")
        self.assertEqual(payload["data_as_of"], "2026-09-04")

    async def test_kline_daily_derives_start_date_and_passes_limit(self):
        end_date = "2026-09-01"
        expected_start = (
            date.fromisoformat(end_date) - timedelta(days=240)
        ).isoformat()
        with patch.object(
            at, "_fetch_a_share_daily", new=AsyncMock(return_value=[{"trade_date": "20260831"}])
        ) as mocked:
            await invoke_tool(
                "kline_a_daily",
                {"symbol": "002155", "limit": 200, "end_date": end_date},
            )

        self.assertEqual(
            mocked.await_args.args,
            (
                "002155",
                expected_start.replace("-", ""),
                end_date.replace("-", ""),
                200,
            ),
        )

    async def test_kline_daily_sh000001_uses_index_daily_not_xtick(self):
        rows = [{"trade_date": "20260831", "close": 3000.0}]
        with patch.object(
            at, "_fin_get", new=AsyncMock(return_value={"count": 1, "items": rows})
        ) as mocked:
            text = await invoke_tool(
                "kline_a_daily", {"symbol": "sh000001", "period": "1d"}
            )

        self.assertEqual(mocked.await_args.args[0], "/api/v1/findata/index/quote/daily")
        self.assertEqual(mocked.await_args.args[1]["ts_code"], "000001.SH")
        self.assertNotIn("xtick", mocked.await_args.args[0])
        payload = json.loads(text)
        self.assertEqual(payload["source"], "tushare_index_daily")
        self.assertTrue(payload["available"])
        self.assertIn("unadjusted", payload["note"])

    async def test_kline_daily_etf_uses_etf_daily(self):
        rows = [{"trade_date": "20260831", "close": 4.2}]
        with patch.object(
            at, "_fin_get", new=AsyncMock(return_value={"count": 1, "items": rows})
        ) as mocked:
            text = await invoke_tool(
                "kline_a_daily", {"symbol": "510300", "period": "1d"}
            )

        self.assertEqual(mocked.await_args.args[0], "/api/v1/findata/etf/daily")
        self.assertEqual(mocked.await_args.args[1]["ts_code"], "510300.SH")
        payload = json.loads(text)
        self.assertEqual(payload["source"], "tushare_etf_daily")
        self.assertTrue(payload["available"])

    async def test_kline_daily_never_calls_xtick(self):
        paths: list[str] = []

        async def fake_get(path, params):
            paths.append(path)
            return {"count": 1, "items": [{"trade_date": "20260831", "close": 1}]}

        with patch.object(at, "_fin_get", new=AsyncMock(side_effect=fake_get)):
            await invoke_tool("kline_a_daily", {"symbol": "600519", "period": "1d"})
            await invoke_tool("kline_a_daily", {"symbol": "000001.SH", "period": "1d"})
            await invoke_tool("kline_hk_daily", {"symbol": "00700", "period": "1d"})
        self.assertTrue(paths)
        self.assertTrue(all("xtick" not in path for path in paths))
        self.assertTrue(all("kline-local" not in path for path in paths))

    async def test_kline_daily_descending_source_uses_latest_limit_and_data_as_of(
        self,
    ):
        # Tushare daily 常见降序：尾切会丢掉最新交易日，data_as_of 也会记成最旧行。
        desc_rows = [
            {"trade_date": "20260910", "close": 3934.4},
            {"trade_date": "20260909", "close": 3951.5},
            {"trade_date": "20260908", "close": 3940.6},
            {"trade_date": "20260907", "close": 3932.7},
            {"trade_date": "20260904", "close": 3930.1},
            {"trade_date": "20260903", "close": 3942.1},
        ]
        with patch.object(
            at,
            "_fin_get",
            new=AsyncMock(return_value={"count": 6, "items": desc_rows}),
        ) as mocked:
            text = await invoke_tool(
                "kline_a_daily",
                {"symbol": "sh000001", "period": "1d", "limit": 5},
            )

        self.assertEqual(mocked.await_args.args[0], "/api/v1/findata/index/quote/daily")
        self.assertNotIn("xtick", mocked.await_args.args[0])
        payload = json.loads(text)
        dates = [row["trade_date"] for row in payload["rows"]]
        self.assertEqual(payload["data_as_of"], "20260910")
        self.assertEqual(payload["count"], 5)
        self.assertEqual(dates, [
            "20260910",
            "20260909",
            "20260908",
            "20260907",
            "20260904",
        ])
        self.assertNotIn("20260903", dates)
        self.assertEqual(payload["data_as_of"], max(dates))

    async def test_kline_daily_ascending_source_uses_latest_limit_and_data_as_of(
        self,
    ):
        asc_rows = [
            {"trade_date": "20260903", "close": 3942.1},
            {"trade_date": "20260904", "close": 3930.1},
            {"trade_date": "20260907", "close": 3932.7},
            {"trade_date": "20260908", "close": 3940.6},
            {"trade_date": "20260909", "close": 3951.5},
            {"trade_date": "20260910", "close": 3934.4},
        ]
        with patch.object(
            at,
            "_fin_get",
            new=AsyncMock(return_value={"count": 6, "items": asc_rows}),
        ) as mocked:
            text = await invoke_tool(
                "kline_a_daily",
                {"symbol": "sh000001", "period": "1d", "limit": 5},
            )

        self.assertEqual(mocked.await_args.args[0], "/api/v1/findata/index/quote/daily")
        self.assertNotIn("xtick", mocked.await_args.args[0])
        payload = json.loads(text)
        dates = [row["trade_date"] for row in payload["rows"]]
        self.assertEqual(payload["data_as_of"], "20260910")
        self.assertEqual(payload["count"], 5)
        self.assertEqual(dates, [
            "20260904",
            "20260907",
            "20260908",
            "20260909",
            "20260910",
        ])
        self.assertNotIn("20260903", dates)
        self.assertEqual(payload["data_as_of"], max(dates))


class TestFinDataParamCompatWriteback(unittest.IsolatedAsyncioTestCase):
    """agent_tools 必须把归一结果回写到实际上游参数，本地拦截不计失败率。"""

    async def test_reject_param_contract_writes_back_normalized_dates(self):
        params = {
            "ts_code": "300308.sz",
            "start_date": "2026-08-01",
            "end_date": "2026-09-11",
        }
        blocked = at._reject_param_contract(
            "/api/v1/findata/stock/daily-basic",
            params,
            tool="fin_data_query",
        )
        self.assertIsNone(blocked)
        self.assertEqual(params["start_date"], "20260801")
        self.assertEqual(params["end_date"], "20260911")
        self.assertEqual(params["ts_code"], "300308.SZ")

    async def test_fin_get_sends_normalized_dates(self):
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            await at._fin_get(
                "/api/v1/findata/factor/value",
                {
                    "ts_code": "300308.SZ",
                    "factor_name": "pro_ma_250",
                    "start_date": "2026-08-01",
                    "end_date": "2026-09-11",
                },
            )
        mocked.assert_awaited_once()
        self.assertEqual(mocked.call_args.args[1]["start_date"], "20260801")
        self.assertEqual(mocked.call_args.args[1]["end_date"], "20260911")

    async def test_local_guard_records_param_contract_fail_code(self):
        from app.screen_badcase_store import counts_as_call_failure

        token = None
        try:
            from app import agent_runtime

            token = agent_runtime.HARNESS_BADCASE_CONTEXT.set(
                {
                    "tool": "fin_data_query",
                    "user_id": 7,
                    "surface": "automation",
                    "task_id": 42,
                    "trace_id": "trace-local-guard-agent",
                }
            )
            with (
                patch.object(at, "_proxy_get", new=AsyncMock()) as mocked,
                patch.object(at, "record_harness_badcase") as rec,
            ):
                text = await invoke_tool(
                    "fin_data_query",
                    {
                        "path": "/api/v1/findata/stock/daily-basic",
                        "params": {
                            "ts_code": "600519.SH",
                            "end_date": "2026-9-11",
                        },
                    },
                )
        finally:
            if token is not None:
                from app import agent_runtime

                agent_runtime.HARNESS_BADCASE_CONTEXT.reset(token)
        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertEqual(payload["error"], "fin_data_param_contract")
        rec.assert_called()
        self.assertEqual(rec.call_args.args[2], "policy_blocked")
        self.assertEqual(rec.call_args.kwargs["fail_category"], "validation")
        self.assertFalse(counts_as_call_failure(rec.call_args.args[2]))


class TestCrossLoopWebThrottle(unittest.TestCase):
    def setUp(self):
        at._WEB_SEARCH_LAST = 0.0

    def test_sequential_asyncio_runs_do_not_bind_throttle_to_first_loop(self):
        import asyncio

        asyncio.run(at._throttle_web_search())
        asyncio.run(at._throttle_web_search())


class TestCompact(unittest.TestCase):
    def test_truncates_long_json(self):
        blob = {"rows": [{"x": i, "note": "字" * 80} for i in range(200)]}
        text = compact_json(blob, max_rows=80)
        self.assertLessEqual(len(text), at.MAX_CHARS)
        self.assertIn("已截断", text)

    def test_rounds_floats(self):
        text = compact_json({"v": 1.123456789}, max_rows=4)
        self.assertIn("1.123457", text)


if __name__ == "__main__":
    unittest.main()
