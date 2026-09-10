"""factor_screen registration, parsing, ranking and output-budget tests."""

from __future__ import annotations

import json
import re
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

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
        self.assertIn("T+1", spec.description)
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
                "limit": 2,
            },
        )
        self.assertIn("因子选股：#现金流市值比（ocf_to_market）", text)
        self.assertIn("数据日期：20260908", text)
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

        self.assertEqual(mocked.await_args.args[1]["limit"], 100)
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
                    "limit": 10,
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

    async def test_local_moneyflow_ranks_without_hitting_factor_value(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "items": [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "20260908",
                        "net_mf_amount": 100,
                    },
                    {
                        "ts_code": "000001.SZ",
                        "trade_date": "20260908",
                        "net_mf_amount": 500,
                    },
                    {
                        "ts_code": "510050.SH",
                        "trade_date": "20260908",
                        "net_mf_amount": 9999,
                    },
                ]
            }

        text = await build_factor_screen(
            {"query": "moneyflow_net", "trade_date": "20260908", "limit": 10},
            fetcher=fetch,
        )

        self.assertEqual(
            [path for path, _params in calls], ["/api/v1/tushare/raw/moneyflow"]
        )
        self.assertEqual(calls[0][1], {"trade_date": "20260908"})
        self.assertIn("因子选股：#主力净流入（moneyflow_net）", text)
        self.assertIn("口径：本地计算，无横截面分位", text)
        self.assertIn("排序：因子值降序", text)
        self.assertLess(text.index("000001.SZ"), text.index("600519.SH"))
        self.assertNotIn("510050.SH", text)
        self.assertIn("市场分位=-", text)

    async def test_local_margin_ranks_without_hitting_factor_value(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            return {
                "items": [
                    {"ts_code": "600519.SH", "trade_date": "20260909", "rzye": 100},
                    {"ts_code": "000001.SZ", "trade_date": "20260909", "rzye": 300},
                ]
            }

        text = await build_factor_screen(
            {"query": "margin_balance", "trade_date": "20260909", "limit": 5},
            fetcher=fetch,
        )
        self.assertEqual(
            [path for path, _params in calls],
            ["/api/v1/tushare/flow/margin-detail"],
        )
        self.assertEqual(calls[0][1], {"trade_date": "20260909", "limit": 5000})
        self.assertIn("#融资余额（margin_balance）", text)
        self.assertLess(text.index("000001.SZ"), text.index("600519.SH"))

    async def test_local_pledge_rolls_back_to_friday_snapshot(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            if params.get("end_date") == "20260908":
                return {"items": []}
            return {
                "items": [
                    {
                        "ts_code": "000001.SZ",
                        "end_date": "20260904",
                        "pledge_ratio": 0.2,
                    },
                    {
                        "ts_code": "600519.SH",
                        "end_date": "20260904",
                        "pledge_ratio": 0.04,
                    },
                ]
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

        self.assertTrue(all(path.endswith("/pledge-stat") for path, _params in calls))
        self.assertFalse(
            any(path == "/api/v1/tushare/factor/value" for path, _params in calls)
        )
        self.assertEqual(calls[0][1], {"end_date": "20260908", "limit": 5000})
        self.assertEqual(calls[1][1], {"end_date": "20260904", "limit": 5000})
        self.assertIn("数据日期：20260904", text)
        self.assertLess(text.index("000001.SZ"), text.index("600519.SH"))

    async def test_local_factors_without_market_cross_section_are_explicit(self):
        mocked = AsyncMock()
        for factor_key in (
            "chip_winner_rate",
            "holder_number",
            "analyst_consensus",
        ):
            with self.subTest(factor_key=factor_key):
                payload = json.loads(
                    await build_factor_screen(
                        {"query": factor_key, "trade_date": "20260908"},
                        fetcher=mocked,
                    )
                )
                self.assertEqual(payload["error"], "local_factor_unavailable")
                self.assertIn("该因子本地计算暂不可用", payload["message"])
        mocked.assert_not_awaited()

    async def test_local_factor_rejects_percentile_filters(self):
        mocked = AsyncMock()
        payload = json.loads(
            await build_factor_screen(
                {
                    "query": "moneyflow_net",
                    "trade_date": "20260908",
                    "pct_min": 0.8,
                },
                fetcher=mocked,
            )
        )
        self.assertEqual(payload["error"], "local_factor_unavailable")
        self.assertIn("pct_min/pct_max", payload["message"])
        mocked.assert_not_awaited()


if __name__ == "__main__":
    import unittest

    unittest.main()
