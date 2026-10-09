"""stock_screen 工具契约与上游容错测试。"""

from __future__ import annotations

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

from app import agent_tools


class StockScreenToolTests(IsolatedAsyncioTestCase):
    def test_registry_contract(self):
        spec = agent_tools.TOOL_REGISTRY["stock_screen"]
        parameters = spec.schema["parameters"]

        self.assertEqual(parameters["required"], ["query"])
        self.assertFalse(parameters["additionalProperties"])
        self.assertEqual(parameters["properties"]["limit"]["default"], 50)
        self.assertEqual(parameters["properties"]["limit"]["minimum"], 1)
        self.assertEqual(parameters["properties"]["limit"]["maximum"], 100)
        self.assertIn("39 个预设策略", spec.description)
        self.assertNotIn("42 个预设策略", spec.description)
        self.assertIn("自动翻译为海通", spec.description)
        visible = next(
            item["function"]["description"]
            for item in agent_tools.openai_tools()
            if item["function"]["name"] == "stock_screen"
        )
        self.assertIn("39 个预设策略", visible)

    async def test_formats_result_and_applies_limit(self):
        payload = {
            "source": "mall.95579.com",
            "query": "20日新高且量比大于1.5",
            "fetched_at": "2026-09-09T10:20:30+08:00",
            "items": [
                {
                    "symbol": "600519.SH",
                    "code": "600519",
                    "market": "SH",
                    "name": "贵州茅台",
                    "last": 1468.5,
                    "change_percent": 1.236,
                },
                {
                    "symbol": "000001.SZ",
                    "code": "000001",
                    "market": "SZ",
                    "name": "平安银行",
                    "last": 12,
                    "change_percent": -0.5,
                },
                {
                    "symbol": "300750.SZ",
                    "code": "300750",
                    "market": "SZ",
                    "name": "宁德时代",
                    "last": 250,
                    "change_percent": 2,
                },
            ],
        }
        mocked = AsyncMock(return_value=payload)

        with patch.object(agent_tools, "_fin_get", new=mocked):
            text = await agent_tools.invoke_tool(
                "stock_screen",
                {"query": "20日新高且量比大于1.5", "limit": 2},
            )

        mocked.assert_awaited_once_with(
            "/api/v1/realtime/conditions",
            {"q": "20日新高且量比大于1.5", "limit": 2},
        )
        self.assertIn("选股结果（数据源：实时行情）", text)
        self.assertNotIn(payload["source"], text)
        self.assertIn("命中 3 只，展示 2 只（上限 2）", text)
        self.assertIn("抓取时间：2026-09-09T10:20:30+08:00", text)
        self.assertNotIn("数据日期：2026-09-09\n", text + "\n")
        self.assertIn(
            "贵州茅台｜symbol=600519.SH｜code=600519｜market=SH"
            "｜最新价=1468.50｜涨跌幅=+1.24%",
            text,
        )
        self.assertIn("平安银行", text)
        self.assertNotIn("宁德时代", text)

    async def test_clamps_limit_to_one_hundred(self):
        mocked = AsyncMock(
            return_value={
                "query": "箱体突破",
                "fetched_at": "2026-09-09",
                "items": [],
            }
        )

        with (
            patch.object(agent_tools, "_fin_get", new=mocked),
            patch.object(agent_tools, "insert_screen_badcase") as record_badcase,
        ):
            text = await agent_tools.invoke_tool(
                "stock_screen", {"query": "箱体突破", "limit": 999}
            )

        mocked.assert_awaited_once_with(
            "/api/v1/realtime/conditions", {"q": "箱体突破", "limit": 100}
        )
        self.assertIn("上限 100", text)
        record_badcase.assert_called_once()
        self.assertEqual(record_badcase.call_args.kwargs["stage"], "empty_result")
        self.assertEqual(record_badcase.call_args.kwargs["fail_code"], "empty_result")

    async def test_http_error_and_timeout_are_friendly_text(self):
        failures = (
            (
                HTTPException(status_code=400, detail="bad condition"),
                ("选股失败", "HTTP 400", "bad condition"),
                "upstream_reject",
            ),
            (
                httpx.ReadTimeout("slow upstream"),
                ("选股失败", "请求超时"),
                "upstream_timeout",
            ),
        )
        for error, expected_parts, expected_code in failures:
            with self.subTest(error=type(error).__name__):
                with (
                    patch.object(
                        agent_tools,
                        "_fin_get",
                        new=AsyncMock(side_effect=error),
                    ),
                    patch.object(
                        agent_tools, "insert_screen_badcase"
                    ) as record_badcase,
                ):
                    text = await agent_tools.invoke_tool(
                        "stock_screen",
                        {"query": "低市净率低市盈率"},
                        context={
                            "user_id": 7,
                            "task_id": 42,
                            "run_id": 99,
                            "_agent_run": {
                                "surface": "automation",
                                "trace_id": "trace-stock-screen-test",
                            },
                        },
                    )
                for part in expected_parts:
                    self.assertIn(part, text)
                record_badcase.assert_called_once()
                recorded = record_badcase.call_args.kwargs
                self.assertEqual(recorded["user_id"], 7)
                self.assertEqual(recorded["surface"], "automation")
                self.assertEqual(recorded["trace_id"], "trace-stock-screen-test")
                self.assertEqual(recorded["task_id"], "42")
                self.assertEqual(recorded["tool"], "stock_screen")
                self.assertEqual(recorded["stage"], "upstream_reject")
                self.assertEqual(recorded["fail_code"], expected_code)
                self.assertEqual(recorded["fail_category"], "upstream")

    async def test_badcase_persistence_failure_does_not_change_error_text(self):
        with (
            self.assertLogs("app.agent_tools", level="WARNING"),
            patch.object(
                agent_tools,
                "_fin_get",
                new=AsyncMock(side_effect=httpx.ReadTimeout("slow upstream")),
            ),
            patch.object(
                agent_tools,
                "insert_screen_badcase",
                side_effect=RuntimeError("telemetry db down"),
            ),
        ):
            text = await agent_tools.invoke_tool(
                "stock_screen", {"query": "低市净率低市盈率"}
            )

        self.assertIn("选股失败", text)
        self.assertIn("请求超时", text)

    async def test_missing_query_is_not_recorded(self):
        with patch.object(agent_tools, "insert_screen_badcase") as record_badcase:
            text = await agent_tools.invoke_tool("stock_screen", {"query": ""})

        self.assertIn("缺少 query", text)
        record_badcase.assert_not_called()

    def test_fetched_at_keeps_timezone_and_does_not_truncate(self):
        self.assertEqual(
            agent_tools._stock_screen_fetched_at("2026-09-09T10:20:30+08:00"),
            "2026-09-09T10:20:30+08:00",
        )
        self.assertEqual(
            agent_tools._stock_screen_fetched_at("2026-09-09T02:20:30Z"),
            "2026-09-09T02:20:30+00:00",
        )
        self.assertTrue(
            agent_tools._stock_screen_fetched_at("2026-09-09T10:20:30").endswith(
                "+08:00"
            )
        )
        self.assertEqual(agent_tools._stock_screen_fetched_at("2026-09-09"), "2026-09-09")

    def test_number_keeps_real_zero_and_marks_missing(self):
        self.assertEqual(agent_tools._stock_screen_number(0), "0.00")
        self.assertEqual(agent_tools._stock_screen_number(0, percent=True), "+0.00%")
        self.assertEqual(agent_tools._stock_screen_number(None), "缺失")
        self.assertEqual(agent_tools._stock_screen_number("", percent=True), "缺失")
        self.assertEqual(agent_tools._stock_screen_number("nan"), "缺失")
        self.assertEqual(
            agent_tools._stock_screen_number(0, missing=True, percent=True), "缺失"
        )

    async def test_null_quotes_show_missing_and_keep_raw_summary(self):
        payload = {
            "query": "20日新高",
            "fetched_at": "2026-09-09T15:10:00+08:00",
            "items": [
                {
                    "symbol": "600519.SH",
                    "code": "600519",
                    "market": "SH",
                    "name": "贵州茅台",
                    "last": None,
                    "change_percent": None,
                    "missing": True,
                    "value_reason": {"last": "missing", "change_percent": "invalid"},
                    "raw": {"最新价": None, "最新涨跌幅": ""},
                },
                {
                    "symbol": "000001.SZ",
                    "code": "000001",
                    "market": "SZ",
                    "name": "平安银行",
                    "last": 0,
                    "change_percent": 0,
                },
            ],
        }
        with patch.object(agent_tools, "_fin_get", new=AsyncMock(return_value=payload)):
            text = await agent_tools.invoke_tool(
                "stock_screen", {"query": "20日新高", "limit": 10}
            )

        self.assertIn("最新价=缺失｜涨跌幅=缺失｜原始：最新价=空,最新涨跌幅=空", text)
        self.assertNotIn("最新价=0.00｜涨跌幅=+0.00%", text.split("平安银行")[0])
        self.assertIn(
            "平安银行｜symbol=000001.SZ｜code=000001｜market=SZ"
            "｜最新价=0.00｜涨跌幅=+0.00%",
            text,
        )
        self.assertNotIn("数据时段：", text)

    async def test_session_note_sits_beside_fetched_at(self):
        payload = {
            "query": "箱体突破",
            "fetched_at": "2026-09-09T15:30:01+08:00",
            "trading_session": "after_close",
            "realtime": False,
            "session_note": "盘后（数据为当日收盘）",
            "data_time": None,
            "items": [
                {
                    "symbol": "600519.SH",
                    "code": "600519",
                    "market": "SH",
                    "name": "贵州茅台",
                    "last": 1468.5,
                    "change_percent": 1.2,
                }
            ],
        }
        with patch.object(agent_tools, "_fin_get", new=AsyncMock(return_value=payload)):
            text = await agent_tools.invoke_tool(
                "stock_screen", {"query": "箱体突破"}
            )

        self.assertIn("抓取时间：2026-09-09T15:30:01+08:00", text)
        self.assertIn("数据时段：盘后（数据为当日收盘）", text)
        self.assertNotIn("数据时段：盘后\n", text + "\n")
        self.assertNotIn("after_close", text)

    async def test_trading_session_fallback_when_note_absent(self):
        payload = {
            "query": "低市净率低市盈率",
            "fetched_at": "2026-09-09T10:20:30+08:00",
            "trading_session": "morning",
            "realtime": True,
            "items": [],
        }
        with patch.object(agent_tools, "_fin_get", new=AsyncMock(return_value=payload)):
            text = await agent_tools.invoke_tool(
                "stock_screen", {"query": "低市净率低市盈率"}
            )
        self.assertIn("抓取时间：2026-09-09T10:20:30+08:00", text)
        self.assertIn("数据时段：早盘", text)

    async def test_queue_full_and_timeout_codes_are_friendly(self):
        cases = (
            (
                HTTPException(
                    status_code=502,
                    detail={
                        "error_code": "queue_full",
                        "upstream_status": 503,
                        "retryable": True,
                        "detail": "条件选股在途请求已满，请稍后重试",
                        "message": "上游服务繁忙，请稍后重试。",
                    },
                ),
                ("选股失败", "繁忙", "稍后重试"),
                "upstream_http_error",
            ),
            (
                HTTPException(
                    status_code=502,
                    detail={
                        "error_code": "upstream_timeout",
                        "upstream_status": 504,
                        "retryable": True,
                        "detail": "条件选股请求总时限已到",
                        "message": "上游请求超时，请稍后重试。",
                    },
                ),
                ("选股失败", "超时", "稍后重试"),
                "upstream_timeout",
            ),
        )
        for error, expected_parts, expected_code in cases:
            with self.subTest(code=expected_code):
                with (
                    patch.object(
                        agent_tools, "_fin_get", new=AsyncMock(side_effect=error)
                    ),
                    patch.object(agent_tools, "insert_screen_badcase") as record_badcase,
                ):
                    text = await agent_tools.invoke_tool(
                        "stock_screen", {"query": "箱体突破"}
                    )
                for part in expected_parts:
                    self.assertIn(part, text)
                self.assertNotIn("queue_full", text)
                self.assertNotIn("error_code", text)
                self.assertEqual(
                    record_badcase.call_args.kwargs["fail_code"], expected_code
                )

    async def test_not_executed_is_not_empty_result(self):
        payload = {
            "query": "放量突破且5日振幅小于10%",
            "fetched_at": "2026-10-09T21:03:52+08:00",
            "items": [],
            "execution_status": "not_executed",
            "constraints": [
                {
                    "clause": "放量突破",
                    "status": "dropped",
                    "reason": "复合查询中尚无可确认的条件映射",
                },
                {
                    "clause": "5日振幅小于10%",
                    "status": "unsupported",
                    "reason": "振幅/乖离率海通无此条件",
                },
            ],
            "warnings": [
                "条件「5日振幅小于10%」未被执行：振幅/乖离率海通无此条件",
            ],
        }
        with (
            patch.object(agent_tools, "_fin_get", new=AsyncMock(return_value=payload)),
            patch.object(agent_tools, "insert_screen_badcase") as record_badcase,
        ):
            text = await agent_tools.invoke_tool(
                "stock_screen", {"query": "放量突破且5日振幅小于10%", "limit": 100}
            )
        self.assertIn("未执行选股", text)
        self.assertIn("振幅", text)
        self.assertIn("factor_screen", text)
        self.assertNotIn("未找到符合条件的股票。", text)
        recorded = record_badcase.call_args.kwargs
        self.assertEqual(recorded["fail_code"], "composite_untranslatable")
        self.assertEqual(recorded["fail_category"], "translation")
        self.assertIn("未被实时通道执行", recorded["reason"])

    def test_description_points_unsupported_semantics_to_factor_screen(self):
        spec = agent_tools.TOOL_REGISTRY["stock_screen"]
        self.assertIn("factor_screen", spec.description)
        self.assertIn("上市年限", spec.description)
        self.assertIn("不会伪装成空结果", spec.description)

    async def test_financial_ratios_hard_route_to_factor_screen(self):
        queries = (
            "ROE最高",
            "净利润同比前20",
            "市现率最低",
            "PB最低",
            "现金流",
        )
        for query in queries:
            with self.subTest(query=query):
                factor = AsyncMock(return_value="因子选股结果")
                upstream = AsyncMock()
                with (
                    patch.object(agent_tools, "_h_factor_screen", factor),
                    patch.object(agent_tools, "_fin_get", upstream),
                ):
                    text = await agent_tools.invoke_tool(
                        "stock_screen", {"query": query, "limit": 20}
                    )
                upstream.assert_not_awaited()
                factor.assert_awaited_once()
                routed = factor.await_args.args[0]
                self.assertEqual(routed["query"], query)
                self.assertEqual(routed["limit"], 20)
                self.assertEqual(text, "因子选股结果")

    async def test_haitong_presets_and_mixed_queries_stay_on_stock_screen(self):
        queries = ("低市净率低市盈率", "箱体突破", "ROE最高且箱体突破", "市净率3-10")
        for query in queries:
            with self.subTest(query=query):
                upstream = AsyncMock(
                    return_value={
                        "query": query,
                        "fetched_at": "2026-10-09T10:00:00+08:00",
                        "items": [],
                        "execution_status": "executed",
                    }
                )
                factor = AsyncMock(return_value="不应改走因子")
                with (
                    patch.object(agent_tools, "_fin_get", upstream),
                    patch.object(agent_tools, "_h_factor_screen", factor),
                    patch.object(agent_tools, "insert_screen_badcase"),
                ):
                    await agent_tools.invoke_tool("stock_screen", {"query": query})
                factor.assert_not_awaited()
                upstream.assert_awaited_once()
                self.assertEqual(
                    upstream.await_args.args[0], "/api/v1/realtime/conditions"
                )


if __name__ == "__main__":
    import unittest

    unittest.main()
