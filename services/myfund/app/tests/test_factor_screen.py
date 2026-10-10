"""factor_screen registration, parsing, ranking and output-budget tests."""

from __future__ import annotations

import json
import re
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app import agent_tools
from app.factor_screen_tool import build_factor_screen, resolve_factor_screen_query


class FactorScreenToolTests(IsolatedAsyncioTestCase):
    def test_registry_schema_and_openai_exposure(self):
        spec = agent_tools.TOOL_REGISTRY["factor_screen"]
        parameters = spec.schema["parameters"]
        properties = parameters["properties"]

        self.assertEqual(parameters["required"], ["query"])
        self.assertFalse(parameters["additionalProperties"])
        self.assertEqual(properties["limit"]["default"], 30)
        self.assertEqual(properties["limit"]["maximum"], 100)
        self.assertEqual(properties["direction"]["enum"], ["asc", "desc"])
        self.assertEqual(properties["direction"]["default"], "desc")
        self.assertEqual(properties["pct_min"]["minimum"], 0)
        self.assertEqual(properties["pct_max"]["maximum"], 1)
        self.assertIn("默认最近已发布交易日", spec.description)
        self.assertIn("响应会告知实际数据日期", spec.description)
        self.assertNotIn("T+1", spec.description)
        self.assertIn("39 个预设策略", spec.description)
        self.assertNotIn("42 个预设策略", spec.description)
        self.assertIn("stock_screen", spec.description)
        self.assertIn("不要用 watchlist", spec.description)
        self.assertNotIn("海通", spec.description)
        names = [tool["function"]["name"] for tool in agent_tools.openai_tools()]
        self.assertIn("factor_screen", names)

    def test_resolves_alias_and_intent_keyword(self):
        alias, alias_matches = resolve_factor_screen_query("现金流增速前20名")
        intent, intent_matches = resolve_factor_screen_query("现金流同比最高")

        self.assertEqual(alias["factor_key"], "yoy_ocf")
        self.assertEqual(alias_matches, [])
        self.assertEqual(intent["factor_key"], "yoy_ocf")
        self.assertEqual(intent_matches, [])

    def test_resolves_factor_group_ref_from_catalog(self):
        factor, matches = resolve_factor_screen_query("factor_group:size")
        self.assertEqual(factor["factor_key"], "size")
        self.assertEqual(matches, [])

        missing, members = resolve_factor_screen_query("factor_group:value")
        self.assertIsNone(missing)
        self.assertGreaterEqual(len(members), 2)
        self.assertTrue(all(item["category"] == "价值" for item in members))

    def test_resolves_pro_technical_chinese_intents(self):
        cases = (
            ("MACD 金叉", "pro_macd_dif"),
            ("布林上轨", "pro_boll_upper"),
            ("站上20日线", "pro_ma_20"),
        )
        for query, factor_key in cases:
            with self.subTest(query=query):
                factor, matches = resolve_factor_screen_query(query)
                self.assertIsNotNone(factor)
                self.assertEqual(factor["factor_key"], factor_key)
                self.assertEqual(matches, [])

    def test_resolves_event_flow_heat_chinese_intents(self):
        cases = (
            ("回购金额", "act_repurchase_amt_90d"),
            ("北向持股", "flow_hk_ratio"),
            ("连续涨停", "heat_limit_up_cnt_20d"),
            ("机构调研", "heat_surv_cnt_90d"),
            ("业绩预告", "evt_forecast_type"),
            ("业绩快报", "evt_express_np_yoy"),
            ("解禁比例", "act_float_ratio_90d"),
            ("筹码集中度", "flow_chip_conc"),
            ("龙虎榜净买入", "flow_top_net"),
            ("人气榜", "heat_ths_rank"),
            ("竞价溢价", "heat_auction_prem"),
        )
        for query, factor_key in cases:
            with self.subTest(query=query):
                factor, matches = resolve_factor_screen_query(query)
                self.assertIsNotNone(factor)
                self.assertEqual(factor["factor_key"], factor_key)
                self.assertEqual(matches, [])

    async def test_sorts_filters_truncates_and_formats(self):
        payload = {
            "count": 3703,
            "note": "请求日休市，已回退最近交易日 20260908",
            "items": [
                {
                    "factor_name": "ocf_to_market",
                    "ts_code": "000001.SZ",
                    "name": "平安银行",
                    "trade_date": "20260908",
                    "factor_value": 0.12,
                    "pct_rank": 0.6,
                    "private_raw": "MUST_NOT_LEAK",
                },
                {
                    "factor_name": "ocf_to_market",
                    "ts_code": "600519.SH",
                    "name": "贵州茅台",
                    "trade_date": "20260908",
                    "factor_value": 0.2,
                    "pct_rank": 0.8,
                },
                {
                    "factor_name": "ocf_to_market",
                    "ts_code": "300750.SZ",
                    "name": "宁德时代",
                    "trade_date": "20260908",
                    "factor_value": 0.3,
                    "pct_rank": 0.95,
                },
                {
                    "factor_name": "ocf_to_market",
                    "ts_code": "601318.SH",
                    "name": "中国平安",
                    "trade_date": "20260908",
                    "factor_value": 0.1,
                    "pct_rank": 0.4,
                },
            ],
        }
        mocked = AsyncMock(return_value=payload)

        with patch.object(agent_tools, "_fin_get", new=mocked):
            text = await agent_tools.invoke_tool(
                "factor_screen",
                {
                    "query": "现金流市值比最高的30只",
                    "limit": 2,
                    "trade_date": "20260909",
                    "pct_min": 0.5,
                    "pct_max": 0.9,
                },
            )

        mocked.assert_awaited_once_with(
            "/api/v1/tushare/factor/value",
            {
                "factor_name": "ocf_to_market",
                "trade_date": "20260909",
                "with_pct": True,
            },
        )
        self.assertIn("因子选股：#现金流市值比（ocf_to_market）", text)
        self.assertIn("数据日期：20260908", text)
        self.assertIn("已从请求日 20260909 回退", text)
        self.assertIn("市场覆盖：3703 只；过滤后：2 只；展示：2 只", text)
        self.assertLess(text.index("贵州茅台"), text.index("平安银行"))
        self.assertIn("市场分位=80.00%", text)
        self.assertNotIn("宁德时代", text)
        self.assertNotIn("中国平安", text)
        self.assertNotIn("MUST_NOT_LEAK", text)

    async def test_ascending_order_and_factor_value_fallback(self):
        mocked = AsyncMock(
            return_value={
                "count": 2,
                "items": [
                    {
                        "factor_name": "yoy_ocf",
                        "ts_code": "000002.SZ",
                        "name": "股票乙",
                        "trade_date": "20260908",
                        "factor_value": 2,
                    },
                    {
                        "factor_name": "yoy_ocf",
                        "ts_code": "000001.SZ",
                        "name": "股票甲",
                        "trade_date": "20260908",
                        "factor_value": 1,
                    },
                ],
            }
        )

        with patch.object(agent_tools, "_fin_get", new=mocked):
            text = await agent_tools.invoke_tool(
                "factor_screen",
                {
                    "query": "现金流同比排名",
                    "trade_date": "20260908",
                    "direction": "asc",
                },
            )

        self.assertLess(text.index("股票甲"), text.index("股票乙"))
        self.assertIn("排序：因子值升序", text)
        self.assertIn("因子值=1", text)
        self.assertIn("市场分位=-", text)

    async def test_limit_is_clamped_to_one_hundred(self):
        items = [
            {
                "factor_name": "yoy_ocf",
                "ts_code": f"{index:06d}.SZ",
                "name": f"股票{index}",
                "trade_date": "20260908",
                "factor_value": index,
                "pct_rank": index / 110,
            }
            for index in range(110)
        ]
        mocked = AsyncMock(return_value={"count": 3703, "items": items})

        with patch.object(agent_tools, "_fin_get", new=mocked):
            text = await agent_tools.invoke_tool(
                "factor_screen",
                {"query": "现金流增速", "limit": 999, "trade_date": "20260908"},
            )

        self.assertNotIn("limit", mocked.await_args.args[1])
        self.assertIn("展示：100 只", text)
        self.assertEqual(len(re.findall(r"^\d+\. ", text, re.MULTILINE)), 100)

    async def test_exact_alpha_key_is_validated_against_runtime_catalog(self):
        mocked = AsyncMock(
            side_effect=[
                {
                    "count": 232,
                    "items": [
                        {
                            "factor_name": "alpha101_1",
                            "factor_type": "Alpha101",
                            "enabled": True,
                        }
                    ],
                },
                {
                    "count": 1,
                    "items": [
                        {
                            "factor_name": "alpha101_1",
                            "ts_code": "600519.SH",
                            "name": "贵州茅台",
                            "trade_date": "20260908",
                            "factor_value": 0.42,
                            "pct_rank": 0.88,
                        }
                    ],
                },
            ]
        )

        with patch.object(agent_tools, "_fin_get", new=mocked):
            text = await agent_tools.invoke_tool(
                "factor_screen",
                {"query": "alpha101_1 最高", "trade_date": "20260908", "limit": 10},
            )

        self.assertEqual(
            mocked.await_args_list[0].args, ("/api/v1/tushare/factor/list", {})
        )
        self.assertEqual(
            mocked.await_args_list[1].args,
            (
                "/api/v1/tushare/factor/value",
                {
                    "factor_name": "alpha101_1",
                    "trade_date": "20260908",
                    "with_pct": True,
                },
            ),
        )
        self.assertIn("#alpha101_1（alpha101_1）", text)
        self.assertIn("市场分位=88.00%", text)

    async def test_unknown_and_ambiguous_queries_return_structured_errors(self):
        mocked = AsyncMock()
        with patch.object(agent_tools, "_fin_get", new=mocked):
            unknown = json.loads(
                await agent_tools.invoke_tool(
                    "factor_screen", {"query": "神秘火箭因子"}
                )
            )
            ambiguous = json.loads(
                await agent_tools.invoke_tool("factor_screen", {"query": "动量排名"})
            )

        self.assertEqual(unknown["error"], "factor_not_resolved")
        suggested = {item["factor_name"] for item in unknown["suggestions"]}
        self.assertIn("yoy_ocf", suggested)
        self.assertIn("ocf_to_market", suggested)
        self.assertIn("earnings_to_price", suggested)
        self.assertEqual(ambiguous["error"], "factor_ambiguous")
        self.assertGreater(len(ambiguous["candidates"]), 1)
        mocked.assert_not_awaited()

    async def test_never_renders_the_full_market_table(self):
        items = [
            {
                "factor_name": "yoy_ocf",
                "ts_code": f"{index:06d}.SZ",
                "name": f"股票{index}",
                "trade_date": "20260908",
                "factor_value": index,
                "pct_rank": index / 500,
                "full_market_secret": "MUST_NOT_LEAK",
            }
            for index in range(500)
        ]
        with patch.object(
            agent_tools,
            "_fin_get",
            new=AsyncMock(return_value={"count": 3703, "items": items}),
        ):
            text = await agent_tools.invoke_tool(
                "factor_screen", {"query": "现金流增速", "trade_date": "20260908"}
            )

        self.assertIn("展示：30 只", text)
        self.assertEqual(len(re.findall(r"^\d+\. ", text, re.MULTILINE)), 30)
        self.assertNotIn("MUST_NOT_LEAK", text)
        self.assertNotIn("股票0｜", text)

    async def test_local_moneyflow_ranks_via_factor_value(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "count": 2,
                "as_of": "20260908",
                "items": [
                    {
                        "factor_name": "moneyflow_net",
                        "ts_code": "600519.SH",
                        "name": "贵州茅台",
                        "trade_date": "20260908",
                        "factor_value": 100,
                    },
                    {
                        "factor_name": "moneyflow_net",
                        "ts_code": "000001.SZ",
                        "name": "平安银行",
                        "trade_date": "20260908",
                        "factor_value": 500,
                    },
                ],
            }

        text = await build_factor_screen(
            {"query": "moneyflow_net", "trade_date": "20260908", "limit": 10},
            fetcher=fetch,
        )

        self.assertEqual(
            [path for path, _params in calls], ["/api/v1/tushare/factor/value"]
        )
        self.assertEqual(
            calls[0][1],
            {
                "factor_name": "moneyflow_net",
                "trade_date": "20260908",
            },
        )
        self.assertNotIn("with_pct", calls[0][1])
        self.assertIn("因子选股：#主力净流入（moneyflow_net）", text)
        self.assertIn("排序：因子值降序", text)
        self.assertLess(text.index("000001.SZ"), text.index("600519.SH"))
        self.assertIn("市场分位=-", text)

    async def test_market_scope_does_not_send_with_pct(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "count": 1,
                "as_of": "20260911",
                "items": [
                    {
                        "factor_name": "mkt_limit_up_cnt",
                        "ts_code": "",
                        "trade_date": "20260911",
                        "factor_value": 12,
                    }
                ],
            }

        text = await build_factor_screen(
            {"query": "mkt_limit_up_cnt", "trade_date": "20260911", "limit": 5},
            fetcher=fetch,
        )

        self.assertEqual(calls[0][0], "/api/v1/tushare/factor/value")
        self.assertEqual(
            calls[0][1],
            {"factor_name": "mkt_limit_up_cnt", "trade_date": "20260911"},
        )
        self.assertNotIn("with_pct", calls[0][1])
        self.assertIn("mkt_limit_up_cnt", text)
        self.assertIn("12", text)

    async def test_market_scope_rejects_percentile_filter(self):
        async def fetch(_path, _params):
            raise AssertionError("市场级因子不应为分位过滤调用上游")

        text = await build_factor_screen(
            {
                "query": "mkt_limit_up_cnt",
                "trade_date": "20260911",
                "pct_min": 0.8,
            },
            fetcher=fetch,
        )
        payload = json.loads(text)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "market_factor_pct_unsupported")

    async def test_local_margin_ranks_via_factor_value(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "count": 2,
                "items": [
                    {
                        "factor_name": "margin_balance",
                        "ts_code": "600519.SH",
                        "name": "贵州茅台",
                        "trade_date": "20260909",
                        "factor_value": 100,
                    },
                    {
                        "factor_name": "margin_balance",
                        "ts_code": "000001.SZ",
                        "name": "平安银行",
                        "trade_date": "20260909",
                        "factor_value": 300,
                    },
                ],
            }

        text = await build_factor_screen(
            {"query": "margin_balance", "trade_date": "20260909", "limit": 5},
            fetcher=fetch,
        )
        self.assertEqual(
            [path for path, _params in calls],
            ["/api/v1/tushare/factor/value"],
        )
        self.assertEqual(
            calls[0][1],
            {
                "factor_name": "margin_balance",
                "trade_date": "20260909",
            },
        )
        self.assertIn("#融资余额（margin_balance）", text)
        self.assertLess(text.index("000001.SZ"), text.index("600519.SH"))

    async def test_local_pledge_uses_factor_value_as_of(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "count": 2,
                "as_of": "20260904",
                "note": "请求日回退最近可用日 20260904",
                "items": [
                    {
                        "factor_name": "pledge_ratio",
                        "ts_code": "000001.SZ",
                        "name": "平安银行",
                        "trade_date": "20260904",
                        "factor_value": 0.2,
                    },
                    {
                        "factor_name": "pledge_ratio",
                        "ts_code": "600519.SH",
                        "name": "贵州茅台",
                        "trade_date": "20260904",
                        "factor_value": 0.04,
                    },
                ],
            }

        text = await build_factor_screen(
            {
                "query": "pledge_ratio",
                "trade_date": "20260908",
                "limit": 2,
                "direction": "desc",
            },
            fetcher=fetch,
        )

        self.assertEqual(
            [path for path, _params in calls], ["/api/v1/tushare/factor/value"]
        )
        self.assertEqual(
            calls[0][1],
            {
                "factor_name": "pledge_ratio",
                "trade_date": "20260908",
            },
        )
        self.assertIn("数据日期：20260904", text)
        self.assertLess(text.index("000001.SZ"), text.index("600519.SH"))

    async def test_local_factor_market_unsupported_is_passed_through(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "error": "local_factor_market_unsupported",
                "code": "local_factor_market_unsupported",
                "message": "cyq_perf 要求 ts_code，无法做全市场查询",
            }

        for factor_key in (
            "chip_winner_rate",
            "holder_number",
            "analyst_consensus",
        ):
            with self.subTest(factor_key=factor_key):
                payload = json.loads(
                    await build_factor_screen(
                        {"query": factor_key, "trade_date": "20260908"},
                        fetcher=fetch,
                    )
                )
                self.assertEqual(payload["error"], "local_factor_market_unsupported")
                self.assertEqual(
                    payload["message"], "cyq_perf 要求 ts_code，无法做全市场查询"
                )
                self.assertEqual(payload["factor_name"], factor_key)
        self.assertTrue(calls)
        self.assertTrue(
            all(path == "/api/v1/tushare/factor/value" for path, _params in calls)
        )
        self.assertTrue(all("with_pct" not in params for _path, params in calls))

    async def test_local_factor_pct_unsupported_is_passed_through(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "error": "local_factor_pct_unsupported",
                "code": "local_factor_pct_unsupported",
                "message": "本地计算因子无横截面分位，不支持 with_pct；口径仅提供原始值",
            }

        payload = json.loads(
            await build_factor_screen(
                {
                    "query": "moneyflow_net",
                    "trade_date": "20260908",
                    "pct_min": 0.8,
                },
                fetcher=fetch,
            )
        )
        self.assertEqual(
            [path for path, _params in calls], ["/api/v1/tushare/factor/value"]
        )
        self.assertEqual(calls[0][1]["with_pct"], True)
        self.assertEqual(payload["error"], "local_factor_pct_unsupported")
        self.assertEqual(
            payload["message"],
            "本地计算因子无横截面分位，不支持 with_pct；口径仅提供原始值",
        )
        self.assertNotIn("该因子本地计算暂不可用", payload["message"])

    async def test_mixed_realtime_condition_is_rejected_without_fetch(self):
        mocked = AsyncMock()
        with patch.object(agent_tools, "_fin_get", new=mocked):
            payload = json.loads(
                await agent_tools.invoke_tool(
                    "factor_screen",
                    {"query": "筛选现金流增速高且量比大于2的股票"},
                )
            )

        self.assertEqual(payload["error"], "mixed_conditions_unsupported")
        self.assertIn("单因子排序不支持叠加实时条件", payload["message"])
        self.assertIn("分步", payload["message"])
        self.assertIn("stock_screen", payload["message"])
        self.assertIn("量比", payload["message"])
        self.assertEqual(payload["residual_conditions"], ["量比"])
        mocked.assert_not_awaited()

    async def test_pure_single_factor_query_still_fetches(self):
        mocked = AsyncMock(
            return_value={
                "count": 1,
                "items": [
                    {
                        "factor_name": "yoy_ocf",
                        "ts_code": "600519.SH",
                        "name": "贵州茅台",
                        "trade_date": "20260908",
                        "factor_value": 0.2,
                    }
                ],
            }
        )
        with patch.object(agent_tools, "_fin_get", new=mocked):
            text = await agent_tools.invoke_tool(
                "factor_screen",
                {"query": "筛选现金流增速高的股票", "trade_date": "20260908"},
            )
        self.assertIn("因子选股：#现金流增速（yoy_ocf）", text)
        mocked.assert_awaited()

    async def test_event_factor_market_unsupported_is_not_retryable(self):
        async def fetch(_path, _params):
            return {
                "error": "event_factor_market_unsupported",
                "code": "event_factor_market_unsupported",
                "message": "flow_chip_conc 要求 ts_code，无法做全市场查询",
            }

        payload = json.loads(
            await build_factor_screen(
                {"query": "筹码集中度", "trade_date": "20260908"},
                fetcher=fetch,
            )
        )
        self.assertEqual(payload["error"], "event_factor_market_unsupported")
        self.assertEqual(
            payload["message"], "flow_chip_conc 要求 ts_code，无法做全市场查询"
        )
        self.assertNotIn("稍后重试", payload["message"])
        self.assertNotEqual(payload["error"], "factor_data_unavailable")

    async def test_contract_dates_show_fallback_when_data_date_differs(self):
        async def fetch(_path, _params):
            return {
                "count": 1,
                "requested_date": "20260910",
                "data_date": "20260908",
                "items": [
                    {
                        "factor_name": "yoy_ocf",
                        "ts_code": "600519.SH",
                        "name": "贵州茅台",
                        "trade_date": "20260910",
                        "factor_value": 0.2,
                    }
                ],
            }

        text = await build_factor_screen(
            {"query": "现金流增速", "trade_date": "20260910"},
            fetcher=fetch,
        )
        self.assertIn("数据日期：20260908", text)
        self.assertIn("已从请求日 20260910 回退", text)

    async def test_legacy_payload_without_contract_dates_still_renders(self):
        async def fetch(_path, _params):
            return {
                "count": 1,
                "as_of": "20260908",
                "items": [
                    {
                        "factor_name": "yoy_ocf",
                        "ts_code": "600519.SH",
                        "name": "贵州茅台",
                        "trade_date": "20260908",
                        "factor_value": 0.2,
                    }
                ],
            }

        text = await build_factor_screen(
            {"query": "现金流增速", "trade_date": "20260908"},
            fetcher=fetch,
        )
        self.assertIn("数据日期：20260908", text)
        self.assertNotIn("回退", text)
        self.assertIn("贵州茅台", text)

    def test_model_visible_tool_descriptions_use_unified_strategy_count(self):
        tools = {
            item["function"]["name"]: item["function"]["description"]
            for item in agent_tools.openai_tools()
        }
        for name in ("stock_screen", "factor_screen"):
            self.assertIn("39 个预设策略", tools[name], name)
            self.assertNotIn("42 个预设策略", tools[name], name)
        self.assertIn("默认最近已发布交易日", tools["factor_screen"])
        self.assertIn("响应会告知实际数据日期", tools["factor_screen"])
        self.assertIn("默认最近已发布交易日", tools["factor_insight"])
        self.assertIn("响应会告知实际数据日期", tools["factor_insight"])
        self.assertIn("strategy 必须是 fin-data 预设策略 key", tools["fin_data_query"])
        self.assertIn("39 个", tools["fin_data_query"])
        self.assertIn("不要自造策略名", tools["fin_data_query"])
        self.assertIn("q=自然语言条件", tools["fin_data_query"])

    async def test_queue_full_and_timeout_are_not_generic_unavailable(self):
        cases = (
            (
                "queue_full",
                HTTPException(
                    status_code=502,
                    detail={
                        "error": "realtime_conditions_busy",
                        "error_code": "queue_full",
                        "retryable": True,
                        "message": "条件选股在途请求已满，请稍后重试",
                    },
                ),
                "上游服务繁忙，请稍后重试。",
            ),
            (
                "upstream_timeout",
                HTTPException(
                    status_code=502,
                    detail={
                        "error": "realtime_upstream_timeout",
                        "error_code": "upstream_timeout",
                        "retryable": True,
                        "message": "条件选股请求总时限已到",
                    },
                ),
                "上游请求超时，请稍后重试。",
            ),
        )
        for error_code, exc, message in cases:
            with self.subTest(error_code=error_code):
                payload = json.loads(
                    await build_factor_screen(
                        {"query": "现金流增速", "trade_date": "20260908"},
                        fetcher=AsyncMock(side_effect=exc),
                    )
                )
                self.assertEqual(payload["error"], error_code)
                self.assertEqual(payload["message"], message)
                self.assertNotEqual(payload["error"], "factor_data_unavailable")
                self.assertNotIn("在途", payload["message"])

    async def test_sunk_combo_requests_pct_and_filters_rank(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "count": 4,
                "as_of": "20260911",
                "items": [
                    {
                        "factor_name": "ma_tightness",
                        "ts_code": "000001.SZ",
                        "name": "平安银行",
                        "trade_date": "20260911",
                        "factor_value": 0.05,
                        "pct_rank": 0.4,
                    },
                    {
                        "factor_name": "ma_tightness",
                        "ts_code": "600519.SH",
                        "name": "贵州茅台",
                        "trade_date": "20260911",
                        "factor_value": 0.018619,
                        "pct_rank": 0.22,
                    },
                    {
                        "factor_name": "ma_tightness",
                        "ts_code": "300750.SZ",
                        "name": "宁德时代",
                        "trade_date": "20260911",
                        "factor_value": 0.01,
                        "pct_rank": 0.08,
                    },
                    {
                        "factor_name": "ma_tightness",
                        "ts_code": "601318.SH",
                        "name": "中国平安",
                        "trade_date": "20260911",
                        "factor_value": 0.12,
                        "pct_rank": 0.9,
                    },
                ],
            }

        text = await build_factor_screen(
            {
                "query": "ma_tightness",
                "trade_date": "20260911",
                "pct_min": 0.1,
                "pct_max": 0.5,
                "direction": "asc",
                "limit": 10,
            },
            fetcher=fetch,
        )
        self.assertEqual(calls[0][0], "/api/v1/tushare/factor/value")
        self.assertEqual(calls[0][1]["factor_name"], "ma_tightness")
        self.assertTrue(calls[0][1]["with_pct"])
        self.assertIn("分位区间：10.00% - 50.00%", text)
        self.assertIn("贵州茅台", text)
        self.assertIn("平安银行", text)
        self.assertNotIn("宁德时代", text)
        self.assertNotIn("中国平安", text)
        self.assertLess(text.index("贵州茅台"), text.index("平安银行"))
        self.assertIn("市场分位=22.00%", text)

    async def test_window_combo_requests_pct_and_filters_rank(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "count": 3,
                "as_of": "20260911",
                "items": [
                    {
                        "factor_name": "dist_to_252d_high",
                        "ts_code": "600519.SH",
                        "name": "贵州茅台",
                        "trade_date": "20260911",
                        "factor_value": 0.167513,
                        "pct_rank": 0.42,
                    },
                    {
                        "factor_name": "dist_to_252d_high",
                        "ts_code": "000001.SZ",
                        "name": "平安银行",
                        "trade_date": "20260911",
                        "factor_value": 0.05,
                        "pct_rank": 0.11,
                    },
                    {
                        "factor_name": "dist_to_252d_high",
                        "ts_code": "300750.SZ",
                        "name": "宁德时代",
                        "trade_date": "20260911",
                        "factor_value": 0.3,
                        "pct_rank": 0.88,
                    },
                ],
            }

        text = await build_factor_screen(
            {
                "query": "dist_to_252d_high",
                "trade_date": "20260911",
                "pct_min": 0.2,
                "pct_max": 0.8,
                "direction": "asc",
                "limit": 10,
            },
            fetcher=fetch,
        )
        self.assertEqual(calls[0][0], "/api/v1/tushare/factor/value")
        self.assertEqual(calls[0][1]["factor_name"], "dist_to_252d_high")
        self.assertTrue(calls[0][1]["with_pct"])
        self.assertIn("分位区间：20.00% - 80.00%", text)
        self.assertIn("贵州茅台", text)
        self.assertNotIn("平安银行", text)
        self.assertNotIn("宁德时代", text)
        self.assertIn("市场分位=42.00%", text)

    async def test_window_factor_unavailable_is_passed_through(self):
        async def fetch(_path, _params):
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "window_factor_unavailable",
                    "error_code": "window_factor_unavailable",
                    "message": "该交易日窗口因子未预热",
                    "upstream_status": 503,
                },
            )

        payload = json.loads(
            await build_factor_screen(
                {
                    "query": "dist_to_252d_high",
                    "trade_date": "20260910",
                    "pct_min": 0.2,
                },
                fetcher=fetch,
            )
        )
        self.assertEqual(payload["error"], "window_factor_unavailable")
        self.assertIn("未预热", payload["message"])
        self.assertEqual(payload["factor_name"], "dist_to_252d_high")
        self.assertNotEqual(payload["error"], "factor_data_unavailable")


if __name__ == "__main__":
    import unittest

    unittest.main()
