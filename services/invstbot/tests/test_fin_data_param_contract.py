# -*- coding: utf-8 -*-
"""fin_data_query 三级参数预检 + 上游 4xx 透传 / badcase 分类。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi import HTTPException  # noqa: E402

from app import agent_tools as at  # noqa: E402
from app import fin_data_openapi as fd_oa  # noqa: E402
from app.agent_tools import invoke_tool  # noqa: E402


def _oa_query(name: str, description: str | None = None, **schema) -> dict:
    item = {"name": name, "in": "query", "schema": schema}
    if description:
        item["description"] = description
    return item


def _spec_for(path: str, parameters: list[dict]) -> dict:
    return {"paths": {path: {"get": {"parameters": parameters}}}}


GOLD_ETF = "/api/v1/composite/gold-etf-history"
GOLD_EXTRA = "/api/v1/composite/gold-extra-history"
GOLD_FACTORS = "/api/v1/composite/gold-factors"
DAILY_BASIC = "/api/v1/findata/stock/daily-basic"
EPS = "/api/v1/aspd/eps-forecast"
REALTIME = "/api/v1/aspd/quote/realtime"
INDUSTRY = "/api/v1/composite/industry-valuation"
FACTOR_VALUE = "/api/v1/findata/factor/value"
WATCHLIST = "/api/v1/composite/watchlist-calendar"
ETF_MIN = "/api/v1/findata/etf/min"
HSGT_HOLD = "/api/v1/findata/flow/hsgt/hold"
FUND_PORTFOLIO = "/api/v1/findata/fund/portfolio"
STOCK_SIGNALS = "/api/v1/composite/stock-signals"
IGNORED_NOTE_MARK = "注: 参数"

_BOUNDS_SPEC = {
    "paths": {
        GOLD_ETF: {
            "get": {
                "parameters": [
                    _oa_query("product", type="string"),
                    _oa_query("days", type="integer", maximum=500, minimum=1),
                ]
            }
        },
        GOLD_EXTRA: {
            "get": {
                "parameters": [
                    _oa_query("metric", type="string"),
                    _oa_query("days", type="integer", maximum=365, minimum=1),
                ]
            }
        },
        DAILY_BASIC: {
            "get": {
                "parameters": [
                    _oa_query("ts_code", type="string"),
                    _oa_query("trade_date", type="string"),
                    _oa_query("start_date", type="string"),
                    _oa_query("end_date", type="string"),
                    _oa_query("fields", type="string"),
                    _oa_query("limit", type="integer", maximum=6000),
                ]
            }
        },
        EPS: {
            "get": {
                "parameters": [
                    _oa_query("code", type="string"),
                    _oa_query("symbol", type="string"),
                ]
            }
        },
        REALTIME: {
            "get": {
                "parameters": [
                    _oa_query(
                        "codes",
                        type="string",
                        description="逗号分隔的 6 位代码，1-50 只",
                    ),
                    _oa_query(
                        "symbols",
                        type="string",
                        description="codes 的兼容别名，支持 sh/sz 前缀",
                    ),
                    _oa_query(
                        "ts_code",
                        type="string",
                        description="codes 的兼容别名，支持 000001.SZ",
                    ),
                ]
            }
        },
        GOLD_FACTORS: {
            "get": {
                "parameters": [
                    _oa_query("factor", type="string"),
                    _oa_query("date", type="string"),
                ]
            }
        },
        WATCHLIST: {
            "get": {
                "parameters": [
                    _oa_query("codes", type="string"),
                    _oa_query("days", type="integer", maximum=60, minimum=1),
                ]
            }
        },
        ETF_MIN: {
            "get": {
                "parameters": [
                    _oa_query("ts_code", type="string"),
                    _oa_query("freq", type="string"),
                    _oa_query("start_date", type="string", pattern=r"^\d{8}$"),
                    _oa_query("end_date", type="string", pattern=r"^\d{8}$"),
                ]
            }
        },
        HSGT_HOLD: {
            "get": {
                "parameters": [
                    _oa_query("ts_code", type="string"),
                    _oa_query("code", type="string"),
                    _oa_query("trade_date", type="string"),
                ]
            }
        },
        FUND_PORTFOLIO: {
            "get": {
                "parameters": [
                    _oa_query("ts_code", type="string"),
                    _oa_query("symbol", type="string"),
                    _oa_query("period", type="string"),
                ]
            }
        },
        STOCK_SIGNALS: {
            "get": {
                "parameters": [
                    _oa_query("code", type="string"),
                    _oa_query("ts_code", type="string"),
                    _oa_query("days", type="integer"),
                ]
            }
        },
        INDUSTRY: {
            "get": {
                "parameters": [
                    _oa_query("ind", type="string"),
                    _oa_query("keyword", type="string"),
                    _oa_query("date", type="string"),
                    _oa_query(
                        "level",
                        type="string",
                        enum=["gold_crowding", "basic", "l1", "l2", "l3"],
                    ),
                ]
            }
        },
        "/api/v1/findata/fina/indicator": {
            "get": {
                "parameters": [
                    _oa_query("ts_code", type="string"),
                    _oa_query("period", type="string"),
                ]
            }
        },
        FACTOR_VALUE: {
            "get": {
                "parameters": [
                    _oa_query("ts_code", type="string"),
                    _oa_query("factor_name", type="string"),
                    _oa_query("start_date", type="string"),
                    _oa_query("end_date", type="string"),
                    _oa_query("trade_date", type="string"),
                    _oa_query("with_pct", type="string"),
                ]
            }
        },
    }
}


class TestFinDataParamContract(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fd_oa._inject_spec_for_tests(_BOUNDS_SPEC)

    def tearDown(self):
        fd_oa._reset_for_tests()

    async def _query_text(self, path: str, params: dict | None = None) -> str:
        return await invoke_tool(
            "fin_data_query",
            {"path": path, "params": params or {}},
        )

    async def _query(self, path: str, params: dict | None = None) -> dict:
        return json.loads(await self._query_text(path, params))

    async def test_level1_unknown_symbol_on_daily_basic(self):
        """与 fin-data 同源：唯一 code 族声明时 symbol → ts_code，不再当幻觉拦。"""
        with (
            patch(
                "app.open_same_name.open_read_or_none",
                return_value={"ok": True, "dataset_id": "daily_basic"},
            ) as opened,
            patch.object(at, "_proxy_get", new=AsyncMock()) as proxied,
        ):
            payload = await self._query(DAILY_BASIC, {"symbol": "600519"})
        opened.assert_called_once()
        proxied.assert_not_awaited()
        sent = opened.call_args.args[1]
        self.assertEqual(sent["ts_code"], "600519")
        self.assertNotIn("symbol", sent)
        self.assertEqual(payload.get("dataset_id"), "daily_basic")
        self.assertTrue(payload.get("ok"))
        self.assertNotIn("ignored_params", payload)
        self.assertNotIn("已忽略", json.dumps(payload, ensure_ascii=False))

    async def test_level1_unknown_foo_on_daily_basic_still_blocks(self):
        """真正的参数名幻觉（无法归一）被忽略后仍缺 any_of，继续硬拦。"""
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await self._query_text(DAILY_BASIC, {"foo": "600519"})
        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertEqual(payload["error"], "fin_data_param_contract")
        self.assertEqual(payload["status"], 400)
        self.assertIn("至少提供", payload["message"])
        self.assertIn("ts_code", payload["message"])
        self.assertNotIn("已忽略", text)
        self.assertNotIn("openapi", payload["message"].lower())

    async def test_level1_unknown_ts_code_on_eps_forecast(self):
        """catalog 声明 symbol 为 code 的别名时，ts_code 归到 code，不得再标已忽略。"""
        with (
            patch.object(
                at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
            ) as mocked,
            patch.object(at, "record_harness_badcase") as rec,
        ):
            text = await self._query_text(EPS, {"ts_code": "300750.SZ"})
        mocked.assert_awaited_once()
        rec.assert_not_called()
        sent = mocked.call_args.args[1]
        self.assertEqual(sent["code"], "300750.SZ")
        self.assertNotIn("ts_code", sent)
        body = json.loads(text)
        self.assertTrue(body.get("ok"))
        self.assertNotIn("ts_code", body.get("ignored_params") or [])
        self.assertNotIn("已忽略", text)

    async def test_level1_unknown_code_on_quote_realtime(self):
        """aspd realtime：code → codes 归一生效，不得再出现在已忽略参数。"""
        with (
            patch.object(
                at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
            ) as mocked,
            patch.object(at, "_record_param_contract_badcase") as rec,
        ):
            text = await self._query_text(REALTIME, {"code": "600519"})
        mocked.assert_awaited_once()
        rec.assert_not_called()
        sent = mocked.call_args.args[1]
        self.assertEqual(sent["codes"], "600519")
        self.assertNotIn("code", sent)
        body = json.loads(text)
        self.assertTrue(body.get("ok"))
        self.assertNotIn("code", body.get("ignored_params") or [])
        self.assertNotIn("已忽略", text)
        self.assertNotIn(IGNORED_NOTE_MARK, text)

    async def test_level1_unknown_industry_on_valuation(self):
        """industry 被忽略后 one_of 仍不满足，继续硬拦并给出改法。"""
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            payload = await self._query(INDUSTRY, {"industry": "半导体"})
        mocked.assert_not_awaited()
        self.assertEqual(payload["status"], 400)
        self.assertIn("必须且只能提供", payload["message"])
        self.assertIn("ind", payload["hint"])
        self.assertIn("keyword", payload["hint"])
        self.assertNotIn("已忽略", payload["message"])
        self.assertNotIn("已忽略", payload["hint"])

    async def test_level2_gold_etf_days_over_max(self):
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            payload = await self._query(GOLD_ETF, {"days": 2000})
        mocked.assert_not_awaited()
        self.assertEqual(payload["status"], 400)
        self.assertIn("500", payload["message"])
        self.assertIn("days", payload["message"])

    async def test_level2_gold_extra_days_over_max(self):
        for days in (400, 500):
            with self.subTest(days=days):
                with (
                    patch.object(at, "_proxy_get", new=AsyncMock()) as mocked,
                    patch.object(at, "record_harness_badcase") as rec,
                ):
                    payload = await self._query(GOLD_EXTRA, {"days": days})
                mocked.assert_not_awaited()
                self.assertEqual(payload["status"], 400)
                self.assertIn("365", payload["message"])
                rec.assert_called()
                self.assertEqual(rec.call_args.args[2], "policy_blocked")
                self.assertEqual(rec.call_args.kwargs["fail_category"], "validation")

    async def test_level3_daily_basic_requires_any_of(self):
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            payload = await self._query(DAILY_BASIC, {"fields": "pe,pb"})
        mocked.assert_not_awaited()
        self.assertEqual(payload["status"], 400)
        self.assertIn("至少提供", payload["message"])
        self.assertIn("ts_code", payload["message"])

    async def test_level3_industry_valuation_requires_one_of(self):
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            payload = await self._query(INDUSTRY, {"date": "20260901"})
        mocked.assert_not_awaited()
        self.assertEqual(payload["status"], 400)
        self.assertIn("ind", payload["message"])
        self.assertIn("keyword", payload["message"])

    async def test_legal_calls_are_not_blocked(self):
        cases = (
            (GOLD_ETF, {"days": 90, "product": "GLD"}),
            (GOLD_EXTRA, {"days": 365, "metric": "dxy"}),
            (DAILY_BASIC, {"ts_code": "600519.SH"}),
            (EPS, {"code": "300750"}),
            (REALTIME, {"codes": "600519"}),
            (INDUSTRY, {"keyword": "半导体"}),
            (INDUSTRY, {"ind": "801080.SI"}),
        )
        from app.open_same_name import route_for_path

        for path, params in cases:
            with self.subTest(path=path, params=params):
                if route_for_path(path) is not None:
                    with (
                        patch(
                            "app.open_same_name.open_read_or_none",
                            return_value={"ok": True, "dataset_id": "open"},
                        ) as opened,
                        patch.object(at, "_proxy_get", new=AsyncMock()) as proxied,
                    ):
                        payload = await self._query(path, params)
                    opened.assert_called_once()
                    proxied.assert_not_awaited()
                    self.assertEqual(opened.call_args.args[0], path)
                else:
                    with patch.object(
                        at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
                    ) as mocked:
                        payload = await self._query(path, params)
                    mocked.assert_awaited_once()
                self.assertTrue(payload.get("ok"))

    async def test_openapi_unavailable_falls_back_without_blocking_known_params(self):
        fd_oa._inject_spec_for_tests(None)
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            payload = await self._query(GOLD_ETF, {"days": 2000})
        mocked.assert_awaited_once()
        self.assertTrue(payload.get("ok"))

    async def test_openapi_unavailable_still_rejects_missing_any_of_via_catalog(self):
        fd_oa._inject_spec_for_tests(None)
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            payload = await self._query(DAILY_BASIC, {"foo": "600519"})
        mocked.assert_not_awaited()
        self.assertEqual(payload["error"], "fin_data_param_contract")
        self.assertEqual(payload["status"], 400)
        self.assertIn("至少提供", payload["message"])
        self.assertIn("ts_code", payload["message"])

    async def test_upstream_400_status_passthrough_to_tool_payload(self):
        reject = HTTPException(
            status_code=400,
            detail={
                "error_code": "upstream_reject",
                "message": "上游拒绝该请求（参数/路径不合法，请修正后重试，勿原样重复）：HTTP 400 无匹配行业",
            },
        )
        with patch.object(at, "_proxy_get", new=AsyncMock(side_effect=reject)):
            payload = await self._query(INDUSTRY, {"keyword": "电池"})
        self.assertEqual(payload["status"], 400)
        self.assertEqual(payload["error"], "fin_data_upstream_http_error")
        self.assertIn("请修正参数，不要原样重试", payload["message"])

    async def test_upstream_404_status_passthrough_to_tool_payload(self):
        reject = HTTPException(
            status_code=404,
            detail={
                "error_code": "upstream_reject",
                "message": "上游拒绝该请求（参数/路径不合法，请修正后重试，勿原样重复）：HTTP 404 标的未收录",
            },
        )
        from app.open_financedb import OpenFinanceDbError

        opened_error = OpenFinanceDbError(
            "HTTP 404 标的未收录",
            status=404,
            error_code="upstream_reject",
        )
        with (
            patch(
                "app.open_same_name.open_read_or_none",
                side_effect=opened_error,
            ) as opened,
            patch.object(at, "_proxy_get", new=AsyncMock(side_effect=reject)) as proxied,
        ):
            payload = await self._query(DAILY_BASIC, {"ts_code": "600519.SH"})
        opened.assert_called_once()
        proxied.assert_not_awaited()
        self.assertEqual(payload["status"], 404)
        self.assertEqual(payload["error"], "open_financedb_error")
        self.assertIn("404", payload["message"])
        self.assertIn("没有退回 fin-data", payload["hint"])

    async def test_upstream_5xx_keeps_502_in_tool_payload(self):
        fault = HTTPException(
            status_code=502,
            detail={
                "error_code": "upstream_fault",
                "message": "fin-data 上游故障（可重试）(HTTP 503): unavailable",
            },
        )
        with patch.object(at, "_proxy_get", new=AsyncMock(side_effect=fault)):
            payload = await self._query(DAILY_BASIC, {"ts_code": "600519.SH"})
        self.assertEqual(payload["status"], 502)
        self.assertNotEqual(payload["hint"], "请修正参数，不要原样重试")

    async def test_extra_unknown_param_is_ignored_with_note(self):
        """(a) 多传未知参数 → 放行，返回文本带提示。"""
        params = {
            "ts_code": "600519.SH",
            "factor_name": "pe_ttm",
            "limit": 10,
        }
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True, "items": []})
        ) as mocked:
            text = await self._query_text(FACTOR_VALUE, params)
        mocked.assert_awaited_once()
        self.assertTrue(
            text.endswith(
                "已忽略；支持的参数: end_date/factor_name/start_date/trade_date/ts_code/with_pct"
            )
            or "已忽略" in text
        )
        self.assertIn("注: 参数 limit 不被该数据接口支持，已忽略", text)
        self.assertIn("支持的参数:", text)
        self.assertIn("factor_name", text)
        self.assertNotIn("data_plan", text)
        body = json.loads(text.split("\n注:", 1)[0])
        self.assertTrue(body.get("ok"))

    async def test_hallucinated_name_still_blocks_when_required_missing(self):
        """(b) 无法归一的幻觉名被忽略后仍缺 any_of，继续硬拦。"""
        with (
            patch.object(at, "_proxy_get", new=AsyncMock()) as mocked,
            patch.object(at, "record_harness_badcase") as rec,
        ):
            text = await self._query_text(DAILY_BASIC, {"industry": "白酒"})
        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertEqual(payload["status"], 400)
        self.assertEqual(payload["error"], "fin_data_param_contract")
        self.assertIn("至少提供", payload["message"])
        self.assertIn("ts_code", payload["hint"])
        self.assertNotIn("已忽略", text)
        rec.assert_called()

    async def test_hyphen_and_slash_dates_are_normalized_and_forwarded(self):
        """(a) 连字符/斜杠日期预检放行，实际发出的参数已归一为 YYYYMMDD。"""
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            payload = await self._query(
                FACTOR_VALUE,
                {
                    "ts_code": "300308.SZ",
                    "factor_name": "pro_ma_250",
                    "start_date": "2026-08-01",
                    "end_date": "2026/09/11",
                },
            )
        mocked.assert_awaited_once()
        sent = mocked.call_args.args[1]
        self.assertEqual(sent["start_date"], "20260801")
        self.assertEqual(sent["end_date"], "20260911")
        self.assertEqual(sent["ts_code"], "300308.SZ")
        self.assertTrue(payload.get("ok"))

    async def test_invalid_date_format_still_blocks(self):
        """(b) 归一后仍不是 YYYYMMDD 的日期继续拦，并给出下一步。"""
        cases = ("2026-9-11", "yesterday", "2026.09.11")
        for raw in cases:
            with self.subTest(raw=raw):
                with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
                    payload = await self._query(
                        DAILY_BASIC,
                        {"ts_code": "600519.SH", "trade_date": raw},
                    )
                mocked.assert_not_awaited()
                self.assertEqual(payload["status"], 400)
                self.assertEqual(payload["error"], "fin_data_param_contract")
                self.assertIn("trade_date", payload["message"])
                self.assertIn("YYYYMMDD", payload["message"])
                self.assertIn("请把日期改成 YYYYMMDD", payload["hint"])
                self.assertNotIn("已忽略", payload["message"])

    async def test_enum_case_and_separator_are_normalized_and_forwarded(self):
        """(c) 名称型枚举大小写/分隔符预检放行且回写。"""
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            payload = await self._query(
                INDUSTRY,
                {"keyword": "半导体", "level": "GOLD-CROWDING"},
            )
        mocked.assert_awaited_once()
        sent = mocked.call_args.args[1]
        self.assertEqual(sent["level"], "gold_crowding")
        self.assertEqual(sent["keyword"], "半导体")
        self.assertTrue(payload.get("ok"))

    async def test_code_suffix_uppercased_but_body_not_lowercased(self):
        """(d) 代码类不整体小写，仅后缀放大写。"""
        def _open_daily(**_kwargs):
            return patch(
                "app.open_same_name.open_read_or_none",
                return_value={"ok": True, "dataset_id": "daily_basic"},
            )

        with _open_daily() as opened, patch.object(at, "_proxy_get", new=AsyncMock()) as proxied:
            payload = await self._query(
                DAILY_BASIC, {"ts_code": "600519.sh"}
            )
        opened.assert_called_once()
        proxied.assert_not_awaited()
        self.assertEqual(opened.call_args.args[1]["ts_code"], "600519.SH")
        self.assertTrue(payload.get("ok"))

        with _open_daily() as opened, patch.object(at, "_proxy_get", new=AsyncMock()) as proxied:
            await self._query(DAILY_BASIC, {"ts_code": "AAPL"})
        opened.assert_called_once()
        proxied.assert_not_awaited()
        self.assertEqual(opened.call_args.args[1]["ts_code"], "AAPL")

        with _open_daily() as opened, patch.object(at, "_proxy_get", new=AsyncMock()) as proxied:
            await self._query(DAILY_BASIC, {"ts_code": "xY.sz"})
        opened.assert_called_once()
        proxied.assert_not_awaited()
        self.assertEqual(opened.call_args.args[1]["ts_code"], "xY.SZ")

    async def test_ignored_unknown_param_does_not_record_badcase(self):
        """(d) 被忽略参数不写 badcase。"""
        with (
            patch.object(
                at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
            ) as mocked,
            patch.object(at, "record_harness_badcase") as rec,
            patch.object(at, "_record_param_contract_badcase") as rec_contract,
        ):
            text = await self._query_text(
                GOLD_ETF, {"days": 90, "product": "GLD", "limit": 20}
            )
        mocked.assert_awaited_once()
        rec.assert_not_called()
        rec_contract.assert_not_called()
        self.assertIn("注: 参数 limit 不被该数据接口支持，已忽略", text)

    async def test_no_extra_params_omits_ignored_note(self):
        """(e) 没有多余参数时返回文本不出现忽略提示。"""
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            text = await self._query_text(GOLD_ETF, {"days": 90, "product": "GLD"})
        mocked.assert_awaited_once()
        self.assertNotIn(IGNORED_NOTE_MARK, text)
        self.assertNotIn("已忽略", text)
        self.assertTrue(json.loads(text).get("ok"))

    def test_param_contract_error_none_for_extra_unknown(self):
        from app.fin_data_param_contract import ignored_params, param_contract_error

        params = {"days": 90, "product": "GLD", "limit": 10}
        self.assertIsNone(param_contract_error(GOLD_ETF, params))
        self.assertEqual(ignored_params(GOLD_ETF, params), ["limit"])
        self.assertEqual(ignored_params(GOLD_ETF, {"days": 90}), [])


class TestParamCompatNormalize(unittest.TestCase):
    """与 fin-data 中间件同语义的归一/拦截边界。"""

    def setUp(self):
        fd_oa._inject_spec_for_tests(_BOUNDS_SPEC)

    def tearDown(self):
        fd_oa._reset_for_tests()

    def test_date_equivalent_forms_and_writeback(self):
        from app.fin_data_param_contract import apply_param_compat, param_contract_error

        params = {
            "ts_code": "300308.SZ",
            "start_date": "2026-08-01",
            "end_date": "2026-09-11",
        }
        self.assertIsNone(param_contract_error(DAILY_BASIC, params))
        self.assertEqual(params["start_date"], "20260801")
        self.assertEqual(params["end_date"], "20260911")
        rewritten = apply_param_compat({"trade_date": " 2026/09/11 "})
        self.assertEqual(rewritten["trade_date"], "20260911")

    def test_date_non_equivalent_forms_stay_blocked(self):
        from app.fin_data_param_contract import apply_param_compat, param_contract_error

        for raw in ("2026-9-11", "yesterday", "2026.09.11"):
            with self.subTest(raw=raw):
                self.assertEqual(apply_param_compat({"end_date": raw})["end_date"], raw)
                error = param_contract_error(
                    DAILY_BASIC, {"ts_code": "600519.SH", "end_date": raw}
                )
                self.assertIsNotNone(error)
                self.assertIn("YYYYMMDD", error["message"])
                self.assertIn("请把日期改成 YYYYMMDD", error["hint"])

    def test_datetime_is_passed_through_without_stripping_time(self):
        from app.fin_data_param_contract import apply_param_compat, param_contract_error

        cases = (
            "2026-09-11 15:00:00",
            "2026-09-11T15:00:00",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                params = {
                    "ts_code": "510330.SH",
                    "start_date": raw,
                    "end_date": raw,
                }
                self.assertIsNone(param_contract_error(ETF_MIN, params))
                self.assertEqual(params["start_date"], raw)
                self.assertEqual(params["end_date"], raw)
                rewritten = apply_param_compat({"start_date": raw})
                self.assertEqual(rewritten["start_date"], raw)

    def test_factor_gold_crowding_aliases_normalized(self):
        from app.fin_data_param_contract import apply_param_compat, param_contract_error

        for raw in ("GOLD_CROWDING", "gold-crowding"):
            with self.subTest(raw=raw):
                params = {"factor": raw}
                self.assertIsNone(param_contract_error(GOLD_FACTORS, params))
                self.assertEqual(params["factor"], "gold_crowding")
                self.assertEqual(
                    apply_param_compat({"factor": raw})["factor"], "gold_crowding"
                )

    def test_enum_fullwidth_hyphen_space_writeback(self):
        from app.fin_data_param_contract import apply_param_compat

        rewritten = apply_param_compat(
            {
                "level": "ＧＯＬＤ－ＣＲＯＷＤＩＮＧ",
                "preset": " gold crowding ",
            }
        )
        self.assertEqual(rewritten["level"], "gold_crowding")
        self.assertEqual(rewritten["preset"], "gold_crowding")

    def test_code_not_whole_lowercased(self):
        from app.fin_data_param_contract import apply_param_compat

        rewritten = apply_param_compat(
            {
                "ts_code": "600519.sh,000001.bj",
                "symbol": "AAPL",
                "code": "sh688981",
            }
        )
        self.assertEqual(rewritten["ts_code"], "600519.SH,000001.BJ")
        self.assertEqual(rewritten["symbol"], "AAPL")
        self.assertEqual(rewritten["code"], "sh688981")


class TestUpstreamFailCodeClassification(unittest.IsolatedAsyncioTestCase):
    def test_fail_code_maps_passthrough_and_faults(self):
        cases = (
            (
                HTTPException(
                    status_code=400,
                    detail={"error_code": "upstream_reject", "message": "拒"},
                ),
                "upstream_reject",
            ),
            (
                HTTPException(
                    status_code=404,
                    detail={"error_code": "upstream_reject", "message": "未收录"},
                ),
                "upstream_reject",
            ),
            (
                HTTPException(
                    status_code=502,
                    detail={"error_code": "upstream_fault", "message": "故障"},
                ),
                "upstream_http_error",
            ),
            (
                HTTPException(
                    status_code=504,
                    detail={"error_code": "upstream_timeout", "message": "超时"},
                ),
                "upstream_timeout",
            ),
            (
                HTTPException(
                    status_code=502,
                    detail={"error_code": "upstream_unreachable", "message": "不可达"},
                ),
                "upstream_unreachable",
            ),
            (
                HTTPException(
                    status_code=422,
                    detail={
                        "error_code": "missing_param",
                        "message": "缺参：trade_date 为必填",
                    },
                ),
                "validation",
            ),
            (
                HTTPException(
                    status_code=422,
                    detail={
                        "error_code": "value_out_of_range",
                        "message": "取值越界：days 超过上限 365",
                    },
                ),
                "value_out_of_range",
            ),
            (
                HTTPException(
                    status_code=404,
                    detail={"error_code": "data_not_found", "message": "数据不存在：标的未收录"},
                ),
                "upstream_reject",
            ),
            (
                HTTPException(
                    status_code=400,
                    detail={"error_code": "missing_codes", "message": "缺参：缺少 codes"},
                ),
                "validation",
            ),
            (
                HTTPException(
                    status_code=503,
                    detail={"error_code": "upstream_unavailable", "message": "上游不可用、可重试"},
                ),
                "upstream_http_error",
            ),
        )
        for exc, expected in cases:
            with self.subTest(status=exc.status_code, code=expected):
                self.assertEqual(at._fail_code_for_proxy_http(exc), expected)

    async def test_fin_get_records_fail_code_without_rewriting_status(self):
        cases = (
            (400, "upstream_reject", "upstream_reject"),
            (404, "upstream_reject", "upstream_reject"),
            (502, "upstream_fault", "upstream_http_error"),
            (504, "upstream_timeout", "upstream_timeout"),
            (502, "upstream_unreachable", "upstream_unreachable"),
        )
        for status, error_code, fail_code in cases:
            with self.subTest(status=status, error_code=error_code):
                exc = HTTPException(
                    status_code=status,
                    detail={"error_code": error_code, "message": error_code},
                )
                with (
                    patch.object(at, "_proxy_get", new=AsyncMock(side_effect=exc)),
                    patch.object(at, "_record_fin_get_badcase") as rec,
                ):
                    with self.assertRaises(HTTPException) as ctx:
                        await at._fin_get("/api/v1/findata/stock/daily-basic", {})
                self.assertEqual(ctx.exception.status_code, status)
                self.assertEqual(rec.call_args.kwargs["fail_code"], fail_code)


class TestOpenApiCache(unittest.TestCase):
    def tearDown(self):
        fd_oa._reset_for_tests()

    def test_ttl_reuses_cached_spec(self):
        fd_oa._reset_for_tests()
        spec = {"paths": {"/x": {"get": {"parameters": []}}}}
        with patch.object(fd_oa, "_fetch_openapi_spec", return_value=spec) as fetch:
            first = fd_oa.load_openapi_spec()
            second = fd_oa.load_openapi_spec()
        self.assertIs(first, spec)
        self.assertIs(second, spec)
        self.assertEqual(fetch.call_count, 1)

    def test_failed_fetch_is_cached_and_returns_none(self):
        fd_oa._reset_for_tests()
        with patch.object(fd_oa, "_fetch_openapi_spec", return_value=None) as fetch:
            self.assertIsNone(fd_oa.load_openapi_spec())
            self.assertIsNone(fd_oa.load_openapi_spec())
        self.assertEqual(fetch.call_count, 1)

    def test_fresh_process_fetches_even_with_low_uptime(self):
        """P2-3：monotonic() 在低 uptime 主机上小于 TTL，初值必须表示"未加载"。"""
        fd_oa._reset_for_tests()
        self.assertIsNone(fd_oa._spec_cache_ts)
        spec = {"paths": {"/x": {"get": {"parameters": []}}}}
        with (
            patch.object(fd_oa.time, "monotonic", return_value=12.0),
            patch.object(fd_oa, "_fetch_openapi_spec", return_value=spec) as fetch,
        ):
            self.assertIs(fd_oa.load_openapi_spec(), spec)
            self.assertIs(fd_oa.load_openapi_spec(), spec)
        self.assertEqual(fetch.call_count, 1)

    def test_endpoint_query_parameters_reads_bounds(self):
        spec = _spec_for(
            GOLD_ETF,
            [_oa_query("days", type="integer", maximum=500, minimum=1)],
        )
        info = fd_oa.endpoint_query_parameters(GOLD_ETF, spec)
        self.assertEqual(info["days"]["maximum"], 500)
        self.assertEqual(info["days"]["minimum"], 1)

    def test_endpoint_query_parameters_missing_path_returns_none(self):
        self.assertIsNone(fd_oa.endpoint_query_parameters("/no/such", {"paths": {}}))


class TestSharedParamContractAndDirectTools(unittest.IsolatedAsyncioTestCase):
    """公共预检 + 直连工具入口：required / 至少其一 / 不误拦。"""

    TOP_LIST = "/api/v1/findata/flow/top-list"
    US_TYCR = "/api/v1/findata/rate/us-tycr"
    RATE_DATE_ENDPOINTS = (
        "guangzhou",
        "hibor",
        "libor",
        "lpr",
        "shibor",
        "shibor-quote",
        "us-tbr",
        "us-tltr",
        "us-trltr",
        "us-trycr",
        "us-tycr",
        "wenzhou",
    )
    GGT_TOP10 = "/api/v1/findata/hk/ggt/top10"
    RT_QUOTES = "/api/v1/realtime/quotes"
    UNDECLARED = "/api/v1/findata/raw/st"

    def setUp(self):
        fd_oa._inject_spec_for_tests(None)

    def tearDown(self):
        fd_oa._reset_for_tests()

    async def test_flow_trade_missing_trade_date_blocks_locally(self):
        with (
            patch.object(at, "_proxy_get", new=AsyncMock()) as mocked,
            patch.object(at, "record_harness_badcase") as rec,
        ):
            text = await invoke_tool(
                "flow_trade",
                {"type": "top-list", "symbol": "600519"},
            )
        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertEqual(payload["error"], "fin_data_param_contract")
        self.assertEqual(payload["status"], 400)
        self.assertIn("trade_date", payload["message"])
        self.assertIn("YYYYMMDD", payload["hint"])
        rec.assert_called()
        self.assertEqual(rec.call_args.args[2], "policy_blocked")
        self.assertNotIn("upstream", rec.call_args.args[2])
        self.assertEqual(rec.call_args.kwargs["fail_category"], "validation")
        self.assertEqual(
            rec.call_args.kwargs["tool_input"]["error"], "fin_data_param_contract"
        )

    async def test_any_of_us_tycr_missing_all_dates(self):
        from app.fin_data_param_contract import param_contract_error

        payload = param_contract_error(self.US_TYCR, {"fields": "y10", "limit": 10})
        self.assertIsNotNone(payload)
        self.assertEqual(payload["error"], "fin_data_param_contract")
        self.assertIn("date", payload["message"])
        self.assertIn("start_date", payload["message"])
        self.assertIn("end_date", payload["message"])
        self.assertIn("至少传 date / start_date / end_date 之一", payload["hint"])
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool(
                "fin_data_query",
                {"path": self.US_TYCR, "params": {"fields": "y10"}},
            )
        mocked.assert_not_awaited()
        self.assertEqual(json.loads(text)["error"], "fin_data_param_contract")

    async def test_rate_missing_dates_blocks_locally(self):
        for endpoint in self.RATE_DATE_ENDPOINTS:
            path = f"/api/v1/findata/rate/{endpoint}"
            with self.subTest(path=path):
                with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
                    text = await invoke_tool(
                        "fin_data_query", {"path": path, "params": {}}
                    )
                mocked.assert_not_awaited()
                payload = json.loads(text)
                self.assertEqual(payload["error"], "fin_data_param_contract")
                self.assertEqual(payload["status"], 400)
                self.assertIn("至少提供", payload["message"])

    async def test_rate_yc_cb_missing_code_and_dates_blocks_locally(self):
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool(
                "fin_data_query",
                {"path": "/api/v1/findata/rate/yc-cb", "params": {}},
            )
        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertEqual(payload["error"], "fin_data_param_contract")
        self.assertEqual(payload["status"], 400)
        self.assertIn("至少提供", payload["message"])
        for name in ("ts_code", "trade_date", "start_date", "end_date"):
            self.assertIn(name, payload["message"])

    async def test_rate_any_single_date_is_proxied(self):
        from app.open_same_name import route_for_path

        for endpoint in self.RATE_DATE_ENDPOINTS:
            path = f"/api/v1/findata/rate/{endpoint}"
            route = route_for_path(path)
            for name in ("date", "start_date", "end_date"):
                params = {name: "20260911"}
                with self.subTest(path=path, params=params):
                    if route is not None and name in route.allowed:
                        opened = {
                            "dataset_id": route.dataset_id,
                            "items": [{name: "20260911"}],
                            "decimal_json": "passthrough",
                        }
                        with (
                            patch(
                                "app.open_same_name.fetch_point",
                                return_value=opened,
                            ) as opened_read,
                            patch.object(at, "_proxy_get", new=AsyncMock()) as proxied,
                        ):
                            text = await invoke_tool(
                                "fin_data_query", {"path": path, "params": params}
                            )
                        opened_read.assert_called_once()
                        self.assertEqual(opened_read.call_args.args[0], route.dataset_id)
                        proxied.assert_not_awaited()
                        self.assertEqual(json.loads(text)["dataset_id"], route.dataset_id)
                        continue
                    with patch.object(
                        at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
                    ) as mocked:
                        text = await invoke_tool(
                            "fin_data_query", {"path": path, "params": params}
                        )
                    mocked.assert_awaited_once()
                    self.assertEqual(mocked.call_args.args[1][name], "20260911")
                    self.assertTrue(json.loads(text)["ok"])

    async def test_rate_yc_cb_any_single_code_or_date_passes(self):
        from app.fin_data_param_contract import param_contract_error

        for name, value in (
            ("ts_code", "1001.CB"),
            ("trade_date", "20260911"),
            ("start_date", "20260911"),
            ("end_date", "20260911"),
        ):
            with self.subTest(name=name):
                self.assertIsNone(
                    param_contract_error("/api/v1/findata/rate/yc-cb", {name: value})
                )

    async def test_any_of_ggt_top10_missing_ts_code_and_trade_date(self):
        from app.fin_data_param_contract import param_contract_error

        payload = param_contract_error(self.GGT_TOP10, {"limit": 10})
        self.assertIsNotNone(payload)
        self.assertIn("ts_code", payload["message"])
        self.assertIn("trade_date", payload["message"])
        self.assertIn("至少传 ts_code / trade_date 之一", payload["hint"])

    async def test_any_of_realtime_quotes_missing_symbols_and_codes(self):
        from app.fin_data_param_contract import param_contract_error

        payload = param_contract_error(self.RT_QUOTES, {})
        self.assertIsNotNone(payload)
        self.assertIn("symbols", payload["message"])
        self.assertIn("codes", payload["message"])
        self.assertIn("至少传 symbols / codes 之一", payload["hint"])

    async def test_required_params_present_are_proxied(self):
        cases = (
            (
                "flow_trade",
                {"type": "top-list", "trade_date": "20260911"},
                self.TOP_LIST,
            ),
            (
                "fin_data_query",
                {"path": self.TOP_LIST, "params": {"trade_date": "20260911"}},
                self.TOP_LIST,
            ),
            (
                "quote_a_realtime",
                {"symbol": "600519"},
                self.RT_QUOTES,
            ),
            (
                "announcements",
                {"code": "600519"},
                "/api/v1/aspd/announcements",
            ),
        )
        open_cases = {
            "flow_trade": ("app.open_masterdata.fetch_point", "top_list"),
            "fin_data_query": ("app.open_same_name.fetch_point", "top_list"),
            "quote_a_realtime": ("app.a_share_open.fetch_realtime_quotes", "rt_k"),
        }
        for tool, args, expected_path in cases:
            with self.subTest(tool=tool):
                if tool in open_cases:
                    target, dataset_id = open_cases[tool]
                    opened = (
                        {"items": [{"close": 1.0}], "partial": False}
                        if tool == "quote_a_realtime"
                        else {
                            "dataset_id": dataset_id,
                            "items": [{"trade_date": "20260911"}],
                            "decimal_json": "passthrough",
                        }
                    )
                    with (
                        patch(target, return_value=opened) as opened_read,
                        patch.object(at, "_proxy_get", new=AsyncMock()) as proxied,
                    ):
                        text = await invoke_tool(tool, args)
                    opened_read.assert_called_once()
                    proxied.assert_not_awaited()
                    payload = json.loads(text)
                    if tool == "quote_a_realtime":
                        self.assertEqual(payload["items"][0]["close"], 1.0)
                    else:
                        self.assertEqual(payload["dataset_id"], dataset_id)
                    continue
                with patch.object(
                    at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
                ) as mocked:
                    text = await invoke_tool(tool, args)
                mocked.assert_awaited_once()
                self.assertEqual(mocked.call_args.args[0], expected_path)
                payload = json.loads(text)
                self.assertTrue(payload.get("ok"))

    async def test_undeclared_endpoint_is_not_blocked(self):
        from app.fin_data_param_contract import param_contract_error

        self.assertIsNone(param_contract_error(self.UNDECLARED, {}))
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            text = await invoke_tool("fin_data_query", {"path": self.UNDECLARED})
        mocked.assert_awaited_once()
        self.assertTrue(json.loads(text)["ok"])

    def test_param_contract_exception_degrades_to_pass(self):
        from app import fin_data_param_contract as contract_mod

        with patch.object(
            contract_mod, "endpoint_key_parameters", side_effect=RuntimeError("boom")
        ):
            self.assertIsNone(contract_mod.param_contract_error(self.TOP_LIST, {}))

    def test_param_contract_exception_logs_warning_and_keeps_basic_date_check(self):
        from app import fin_data_param_contract as contract_mod

        with (
            patch.object(
                contract_mod,
                "resolve_declared_name",
                side_effect=RuntimeError("alias-boom"),
            ),
            self.assertLogs(contract_mod.logger, level="WARNING") as captured,
        ):
            error = contract_mod.param_contract_error(
                DAILY_BASIC, {"ts_code": "600519.SH", "trade_date": "yesterday"}
            )
        self.assertIsNotNone(error)
        self.assertIn("yesterday", error["message"])
        self.assertTrue(
            any(
                "fin_data_param_contract" in rec.getMessage()
                and "alias-boom" in rec.getMessage()
                and DAILY_BASIC in rec.getMessage()
                and "trade_date" in rec.getMessage()
                for rec in captured.records
            )
        )

    async def test_direct_handlers_call_shared_precheck(self):
        blocked = {
            "ok": False,
            "error": "fin_data_param_contract",
            "status": 400,
            "message": "本地拦截",
            "hint": "请修正参数，不要原样重试。",
        }
        cases = (
            ("announcements", {"code": "600519"}),
            ("quote_a_realtime", {"symbol": "600519"}),
            ("kline_a_daily", {"symbol": "600519", "period": "1d"}),
            ("factor_screen", {"query": "现金流增速"}),
        )
        for tool, args in cases:
            with self.subTest(tool=tool):
                with (
                    patch.object(
                        at, "_fin_data_param_contract_error", return_value=blocked
                    ),
                    patch.object(at, "_proxy_get", new=AsyncMock()) as mocked,
                ):
                    text = await invoke_tool(tool, args)
                mocked.assert_not_awaited()
                self.assertIn("fin_data_param_contract", text)


if __name__ == "__main__":
    unittest.main()


class TestInternalCallersRespectParamContract(unittest.IsolatedAsyncioTestCase):
    """内部工具自己拼的上游请求，也必须过同一套参数契约预检。

    背景：2026-09-12 给 5 个直连工具接上预检后，factor_screen 把自身的
    limit 参数透传给了 /factor/value（该端点不接受 limit，上游过去默默忽略），
    于是工具被自家预检拦死。此用例锁定内部调用方不得违反契约。
    """

    async def test_factor_screen_upstream_requests_pass_param_contract(self):
        from app.factor_screen_tool import build_factor_screen

        calls: list[tuple[str, dict]] = []

        async def _fetcher(path: str, params: dict):
            calls.append((path, dict(params)))
            if path.endswith("/factor/list"):
                return {"items": [{"factor_name": "earnings_to_price"}]}
            return {
                "source": "TS",
                "as_of": "20260911",
                "count": 3,
                "items": [
                    {
                        "ts_code": "000001.SZ",
                        "factor_name": "earnings_to_price",
                        "trade_date": "20260911",
                        "value": 0.91,
                        "pct_rank": 0.95,
                    },
                    {
                        "ts_code": "600519.SH",
                        "factor_name": "earnings_to_price",
                        "trade_date": "20260911",
                        "value": 0.42,
                        "pct_rank": 0.60,
                    },
                ],
            }

        await build_factor_screen(
            {"query": "earnings_to_price 最高", "trade_date": "20260911", "limit": 5},
            fetcher=_fetcher,
        )

        value_calls = [
            params for path, params in calls if path == "/api/v1/findata/factor/value"
        ]
        self.assertTrue(value_calls, f"factor_screen 未向上游取因子值：{calls}")
        self.assertNotIn(
            "limit", value_calls[0], "上游不接受 limit，截断须在本工具内完成"
        )
        for path, params in calls:
            self.assertIsNone(
                at._fin_data_param_contract_error(path, params),
                f"内部调用违反参数契约：{path} {params}",
            )


class TestFactorValueAnyOfRule(unittest.TestCase):
    """factor/value 的「ts_code / factor_name 至少其一」必须在本地拦下。

    回归背景：模型只往 /factor/value 多传 limit、既不给 ts_code 也不给 factor_name 时，
    2026-09-12 之前会放行到上游吃 400；规则补进本地表后应在本地提示该传什么。
    """

    def test_any_of_rule_declared_for_factor_value(self) -> None:
        from app.fin_data_param_contract import PARAM_CONTRACT_ANY_OF_RULES

        self.assertEqual(
            PARAM_CONTRACT_ANY_OF_RULES.get("/api/v1/findata/factor/value"),
            ("ts_code", "factor_name"),
        )

    def test_only_extra_param_blocks_with_any_of_hint(self) -> None:
        from app.fin_data_param_contract import param_contract_error

        error = param_contract_error(
            "/api/v1/findata/factor/value", {"limit": 30, "trade_date": "20260911"}
        )
        self.assertIsNotNone(error, "缺 ts_code/factor_name 时应在本地拦下")
        self.assertIn("ts_code", json.dumps(error, ensure_ascii=False))

    def test_factor_name_alone_passes(self) -> None:
        from app.fin_data_param_contract import param_contract_error

        self.assertIsNone(
            param_contract_error(
                "/api/v1/findata/factor/value",
                {"factor_name": "earnings_to_price", "trade_date": "20260911", "limit": 30},
            )
        )


class TestBadcaseCatalogContracts(unittest.TestCase):
    def tearDown(self):
        fd_oa._reset_for_tests()

    def test_monthly_macro_requires_any_month_and_keeps_unknown_params(self):
        from app.fin_data_param_contract import param_contract_error

        fd_oa._inject_spec_for_tests(None)
        for endpoint in ("m", "pmi", "sf"):
            path = f"/api/v1/findata/macro/{endpoint}"
            for missing in ({"limit": 3}, {"m": "", "start_m": None, "limit": 3}):
                with self.subTest(path=path, params=missing):
                    error = param_contract_error(path, missing)
                    self.assertIsNotNone(error)
                    self.assertIn("至少提供 m / start_m / end_m 之一", error["message"])
            for name in ("m", "start_m", "end_m"):
                with self.subTest(path=path, name=name):
                    self.assertIsNone(
                        param_contract_error(
                            path,
                            {name: "202604", "limit": 3, "unknown_param": "anything"},
                        )
                    )

    def test_gold_enum_from_catalog_works_with_or_without_openapi(self):
        from app.fin_data_param_contract import param_contract_error

        allowed = (
            "gold_etf_entry",
            "gold_smart_money",
            "gold_crowding",
            "gold_anchoring",
            "gold_sge_premium",
            "gold_gsr",
        )
        for spec in (None, _BOUNDS_SPEC):
            fd_oa._inject_spec_for_tests(spec)
            with self.subTest(openapi_available=spec is not None):
                error = param_contract_error(GOLD_FACTORS, {"factor": "gold_real_rate"})
                self.assertIsNotNone(error)
                for value in allowed:
                    self.assertIn(value, error["message"])
                    self.assertIsNone(
                        param_contract_error(GOLD_FACTORS, {"factor": value})
                    )
                params = {"factor": " GOLD-CROWDING ", "unknown_param": "anything"}
                self.assertIsNone(param_contract_error(GOLD_FACTORS, params))
                self.assertEqual(params["factor"], "gold_crowding")
                self.assertIsNone(param_contract_error(GOLD_FACTORS, {}))

    def test_description_without_explicit_enum_does_not_restrict_values(self):
        from app.fin_data_param_contract import param_contract_error

        fd_oa._inject_spec_for_tests(None)
        with patch(
            "app.fin_data_param_contract.endpoint_key_parameters",
            return_value=[
                {
                    "name": "factor",
                    "description": "仅限 gold_etf_entry",
                    "required": False,
                }
            ],
        ):
            self.assertIsNone(param_contract_error(GOLD_FACTORS, {"factor": "other"}))

    def test_gold_days_still_enforces_openapi_boundary(self):
        from app.fin_data_param_contract import param_contract_error

        fd_oa._inject_spec_for_tests(_BOUNDS_SPEC)
        error = param_contract_error(GOLD_EXTRA, {"metric": "gsr", "days": 1200})
        self.assertIsNotNone(error)
        self.assertIn("≤ 365", error["message"])
        self.assertIsNone(
            param_contract_error(GOLD_EXTRA, {"metric": "gsr", "days": 365})
        )


class TestDateTimeAndNameAliasContract(unittest.IsolatedAsyncioTestCase):
    """CR 三项：datetime 放行、别名先归一、异常限频 warning + 基础校验。"""

    def setUp(self):
        fd_oa._inject_spec_for_tests(_BOUNDS_SPEC)

    def tearDown(self):
        fd_oa._reset_for_tests()

    async def _query(self, path: str, params: dict | None = None) -> dict:
        return json.loads(
            await invoke_tool(
                "fin_data_query",
                {"path": path, "params": params or {}},
            )
        )

    async def test_etf_min_datetime_is_forwarded_unchanged(self):
        start = "2026-09-11 15:00:00"
        end = "2026-09-11T15:00:00"
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True, "count": 2})
        ) as mocked:
            payload = await self._query(
                ETF_MIN,
                {"ts_code": "510330.SH", "start_date": start, "end_date": end},
            )
        mocked.assert_awaited_once()
        sent = mocked.call_args.args[1]
        self.assertEqual(sent["start_date"], start)
        self.assertEqual(sent["end_date"], end)
        self.assertTrue(payload.get("ok"))

    async def test_watchlist_calendar_code_satisfies_required_codes(self):
        """watchlist-calendar?code= 先归一再查必填，不得报缺 codes。"""
        params = {"code": "600519.SH"}
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            payload = await self._query(WATCHLIST, params)
        mocked.assert_awaited_once()
        sent = mocked.call_args.args[1]
        self.assertEqual(sent["codes"], "600519.SH")
        self.assertNotIn("code", sent)
        self.assertTrue(payload.get("ok"))
        self.assertNotIn("ignored_params", payload)

    async def test_aspd_realtime_code_to_codes_writeback(self):
        from app.fin_data_param_contract import ignored_params, param_contract_error

        params = {"code": "600519"}
        self.assertIsNone(param_contract_error(REALTIME, params))
        self.assertEqual(params["codes"], "600519")
        self.assertNotIn("code", params)
        self.assertEqual(ignored_params(REALTIME, {"code": "688981"}), [])

    async def test_gold_crowding_factor_query_is_normalized(self):
        for raw in ("GOLD_CROWDING", "gold-crowding"):
            with self.subTest(raw=raw):
                with patch.object(
                    at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
                ) as mocked:
                    payload = await self._query(GOLD_FACTORS, {"factor": raw})
                mocked.assert_awaited_once()
                self.assertEqual(mocked.call_args.args[1]["factor"], "gold_crowding")
                self.assertTrue(payload.get("ok"))

    async def test_exempt_paths_do_not_merge_code_family(self):
        from app.fin_data_param_contract import apply_param_compat, ignored_params

        cases = (
            (
                FUND_PORTFOLIO,
                {"ts_code": "000001.OF", "code": "600519", "symbol": "600519"},
            ),
            (HSGT_HOLD, {"ts_code": "000001.SZ", "code": "SH"}),
            (STOCK_SIGNALS, {"code": "600519", "ts_code": "600519.SH"}),
        )
        for path, raw in cases:
            with self.subTest(path=path):
                params = dict(raw)
                rewritten = apply_param_compat(params, path=path)
                self.assertEqual(rewritten.get("code"), raw.get("code"))
                self.assertEqual(rewritten.get("ts_code"), raw.get("ts_code"))
                if "symbol" in raw:
                    self.assertEqual(rewritten.get("symbol"), raw["symbol"])
                self.assertNotIn("code->", json.dumps(rewritten, ensure_ascii=False))
                self.assertEqual(params.get("code"), raw.get("code"))
                self.assertEqual(params.get("ts_code"), raw.get("ts_code"))

        only_code = {"code": "600519"}
        apply_param_compat(only_code, path=FUND_PORTFOLIO)
        self.assertEqual(only_code.get("code"), "600519")
        self.assertNotIn("ts_code", only_code)
        self.assertEqual(ignored_params(FUND_PORTFOLIO, {"code": "600519"}), ["code"])

    def test_unique_fuzzy_name_is_rewritten(self):
        from app.fin_data_param_contract import apply_param_compat, param_contract_error

        params = {"ts_code": "600519.SH", "tradeDate": "2026-09-11"}
        self.assertIsNone(param_contract_error(DAILY_BASIC, params))
        self.assertEqual(params["trade_date"], "20260911")
        self.assertNotIn("tradeDate", params)
        rewritten = apply_param_compat({"tradeDate": "2026-09-11"}, path=DAILY_BASIC)
        self.assertEqual(rewritten["trade_date"], "20260911")

    def test_ambiguous_fuzzy_is_left_alone(self):
        from app.fin_data_param_contract import (
            RouteParamSpec,
            resolve_declared_name,
        )

        spec = RouteParamSpec(names={"startd", "start_d"})
        self.assertEqual(resolve_declared_name("StartD", {"StartD"}, spec), "StartD")

    def test_invalid_dates_still_blocked(self):
        from app.fin_data_param_contract import param_contract_error

        for raw in ("2026-9-11", "yesterday"):
            with self.subTest(raw=raw):
                error = param_contract_error(
                    DAILY_BASIC, {"ts_code": "600519.SH", "trade_date": raw}
                )
                self.assertIsNotNone(error)
                self.assertEqual(error["status"], 400)
                self.assertIn("YYYYMMDD", error["message"])

    def test_precheck_exception_rate_limits_warning(self):
        from app import fin_data_param_contract as contract_mod

        contract_mod._warn_last.clear()
        with (
            patch.object(
                contract_mod,
                "_param_contract_error_inner",
                side_effect=RuntimeError("inner-boom"),
            ),
            patch.object(
                contract_mod,
                "_param_contract_error_basic",
                side_effect=RuntimeError("basic-boom"),
            ),
            self.assertLogs(contract_mod.logger, level="WARNING") as captured,
        ):
            self.assertIsNone(
                contract_mod.param_contract_error(DAILY_BASIC, {"ts_code": "x"})
            )
            self.assertIsNone(
                contract_mod.param_contract_error(DAILY_BASIC, {"ts_code": "x"})
            )
        stages = [
            rec.getMessage()
            for rec in captured.records
            if "inner-boom" in rec.getMessage() or "basic-boom" in rec.getMessage()
        ]
        self.assertEqual(len(stages), 2)
        self.assertTrue(any("precheck " in msg for msg in stages))
        self.assertTrue(any("precheck_basic" in msg for msg in stages))
        self.assertTrue(all(DAILY_BASIC in msg for msg in stages))
        self.assertTrue(all("ts_code" in msg for msg in stages))


HK_DOSSIER = "/api/v1/composite/hk-stock-dossier"
KLINE_TOP = "/api/v1/kline/top"
P_GET = "/api/v1/findata/raw/p_get"
TOP_LIST = "/api/v1/findata/flow/top-list"


class TestBadcaseParamOverlays(unittest.IsolatedAsyncioTestCase):
    """生产 screen_badcase 参数簇：可安全归一的改掉，不能改的给出合法值。"""

    def setUp(self):
        fd_oa._inject_spec_for_tests(None)

    def tearDown(self):
        fd_oa._reset_for_tests()

    async def _query(self, path: str, params: dict | None = None) -> dict:
        return json.loads(
            await invoke_tool(
                "fin_data_query",
                {"path": path, "params": params or {}},
            )
        )

    def test_hk_dossier_preset_full_normalizes_to_basic(self):
        from app.fin_data_param_contract import apply_param_compat, param_contract_error

        params = {"code": "06693", "preset": "full"}
        self.assertIsNone(param_contract_error(HK_DOSSIER, params))
        self.assertEqual(params["preset"], "basic")
        self.assertEqual(
            apply_param_compat({"preset": "complete"}, path=HK_DOSSIER)["preset"],
            "basic",
        )

    def test_hk_dossier_unknown_preset_lists_legal_values(self):
        from app.fin_data_param_contract import param_contract_error

        error = param_contract_error(HK_DOSSIER, {"code": "03330", "preset": "rich-plus"})
        self.assertIsNotNone(error)
        self.assertIn("basic", error["message"])
        self.assertIn("minimal", error["message"])

    def test_hk_dossier_include_aliases_and_drops_unknown_when_safe(self):
        from app.fin_data_param_contract import apply_param_compat, param_contract_error

        mixed = {
            "code": "03330",
            "include": "quote,fundamentals,ggt,news",
        }
        self.assertIsNone(param_contract_error(HK_DOSSIER, mixed))
        self.assertEqual(mixed["include"], "quote,fundamentals,ggt")

        financial = apply_param_compat(
            {"include": ["financial", "quote"]}, path=HK_DOSSIER
        )
        self.assertEqual(financial["include"], "fundamentals,quote")

        all_fields = apply_param_compat({"include": "all"}, path=HK_DOSSIER)
        self.assertEqual(
            set(all_fields["include"].split(",")),
            {"fundamentals", "ggt", "quote", "quote_5d"},
        )

    def test_hk_dossier_include_only_unknown_lists_legal_fields(self):
        from app.fin_data_param_contract import param_contract_error

        error = param_contract_error(HK_DOSSIER, {"code": "03330", "include": "news"})
        self.assertIsNotNone(error)
        self.assertIn("fundamentals", error["message"])
        self.assertIn("quote_5d", error["message"])
        self.assertIn("news", error["message"])

    def test_kline_top_date_and_with_volume_normalize(self):
        from app.fin_data_param_contract import apply_param_compat, param_contract_error

        params = {
            "by": "consecutive",
            "date": "20260916",
            "with_volume": True,
            "order_by": "consecutive",
            "count": 30,
        }
        self.assertIsNone(param_contract_error(KLINE_TOP, params))
        self.assertEqual(params["date"], "2026-09-16")
        self.assertEqual(params["with_volume"], 1)
        self.assertEqual(params["by"], "consecutive")
        self.assertEqual(params["limit"], 30)
        self.assertNotIn("order_by", params)
        self.assertNotIn("count", params)
        rewritten = apply_param_compat(
            {"date": "2026-09-16", "with_volume": False}, path=KLINE_TOP
        )
        self.assertEqual(rewritten["date"], "2026-09-16")
        self.assertEqual(rewritten["with_volume"], 0)

    def test_kline_top_with_volume_rejects_uncoercible(self):
        from app.fin_data_param_contract import param_contract_error

        error = param_contract_error(
            KLINE_TOP, {"by": "consecutive", "with_volume": "maybe"}
        )
        self.assertIsNotNone(error)
        self.assertIn("0", error["message"])
        self.assertIn("1", error["message"])

    def test_gold_factors_rejects_invented_or_comma_list(self):
        from app.fin_data_param_contract import param_contract_error

        invented = param_contract_error(GOLD_FACTORS, {"factor": "gold_real_rate"})
        self.assertIsNotNone(invented)
        self.assertIn("gold_etf_entry", invented["message"])

        comma = param_contract_error(
            GOLD_FACTORS,
            {"factor": "gold_etf_entry,gold_smart_money,gold_sge_premium"},
        )
        self.assertIsNotNone(comma)
        self.assertIn("gold_etf_entry", comma["message"])
        self.assertTrue(
            "单个" in comma["message"] or "不在允许范围" in comma["message"]
        )

    def test_required_param_hints_are_actionable(self):
        from app.fin_data_param_contract import param_contract_error

        p_get = param_contract_error(P_GET, {})
        self.assertIsNotNone(p_get)
        self.assertIn("name", p_get["message"])
        self.assertIn("自选组合", p_get["hint"])

        calendar = param_contract_error(WATCHLIST, {"user_id": 1000004})
        self.assertIsNotNone(calendar)
        self.assertIn("codes", calendar["message"])
        self.assertIn(".SH", calendar["hint"])
        self.assertIn("user_id", calendar["hint"])

        top_list = param_contract_error(TOP_LIST, {"ts_code": "600988.SH"})
        self.assertIsNotNone(top_list)
        self.assertIn("trade_date", top_list["message"])
        self.assertIn("YYYYMMDD", top_list["hint"])

    async def test_fin_data_query_forwards_normalized_kline_top(self):
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True, "items": []})
        ) as mocked:
            payload = await self._query(
                KLINE_TOP,
                {
                    "date": "20260916",
                    "with_volume": True,
                    "by": "consecutive",
                    "limit": 8,
                },
            )
        mocked.assert_awaited_once()
        sent = mocked.call_args.args[1]
        self.assertEqual(sent["date"], "2026-09-16")
        self.assertEqual(sent["with_volume"], 1)
        self.assertTrue(payload.get("ok"))

    async def test_fin_data_query_forwards_normalized_hk_dossier(self):
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            payload = await self._query(
                HK_DOSSIER, {"code": "06693", "preset": "full", "include": "all"}
            )
        mocked.assert_awaited_once()
        sent = mocked.call_args.args[1]
        self.assertEqual(sent["preset"], "basic")
        self.assertEqual(
            set(str(sent["include"]).split(",")),
            {"fundamentals", "ggt", "quote", "quote_5d"},
        )
        self.assertTrue(payload.get("ok"))

    def test_fin_data_query_description_lists_legal_examples(self):
        spec = at.TOOL_REGISTRY["fin_data_query"]
        visible = next(
            item["function"]["description"]
            for item in at.openai_tools()
            if item["function"]["name"] == "fin_data_query"
        )
        for text in (spec.description, visible):
            self.assertIn("preset 仅 basic/minimal", text)
            self.assertIn("YYYY-MM-DD", text)
            self.assertIn("with_volume 必须整数 0 或 1", text)
            self.assertIn("gold_etf_entry", text)
            self.assertIn("/api/v1/findata/raw/p_get 必填 name", text)
            self.assertIn("/api/v1/composite/watchlist-calendar 必填 codes", text)
            self.assertIn("/api/v1/findata/flow/top-list 必填 trade_date=YYYYMMDD", text)
            self.assertIn(
                "至少提供 ts_code / trade_date / start_date / end_date 之一",
                text,
            )
            self.assertIn("必须且只能提供 ind / keyword 之一", text)

    def test_model_receives_fin_data_param_contract(self):
        """契约必须出现在 openai_tools() 里，不能只留在服务端预检。"""
        tools = {
            item["function"]["name"]: item["function"] for item in at.openai_tools()
        }
        query = json.dumps(tools["fin_data_query"], ensure_ascii=False)
        self.assertIn("fin_data_param_contract", tools["fin_data_query"]["description"])
        self.assertIn(
            "fin_data_param_contract",
            tools["fin_data_query"]["parameters"]["properties"]["params"]["description"],
        )
        for phrase in (
            "name 必填",
            "codes 必填",
            "trade_date 必填",
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            "必须且只能提供 ind / keyword 之一",
            "m / start_m / end_m 至少提供一个",
            "month,pmi010000,pmi010400,pmi010500",
            "不合并非制造业字段",
            "date / start_date / end_date 至少提供一个",
            "symbols / codes 至少提供一个",
            "ts_code / factor_name 至少提供一个",
        ):
            self.assertIn(phrase, query, phrase)
        self.assertNotIn("pmi010000→pmi020101",query)
        expected = {
            "macro_pmi": "month,pmi010000,pmi010400,pmi010500",
            "rate_shibor": "date / start_date / end_date 至少提供一个",
            "rate_lpr": "date / start_date / end_date 至少提供一个",
            "rate_yc_cb": "ts_code / trade_date / start_date / end_date 至少提供一个",
            "stock_daily_basic": "至少提供一个",
            "flow_trade": "trade_date 必填",
            "hk_ggt": "ts_code / trade_date 至少提供一个",
        }
        for name, phrase in expected.items():
            blob = json.dumps(tools[name], ensure_ascii=False)
            self.assertIn("fin_data_param_contract", blob, name)
            self.assertIn(phrase, blob, name)
        self.assertNotIn(
            "fin_data_param_contract", tools["agim_now"]["description"]
        )

    def test_direct_tool_schemas_match_endpoint_contracts(self):
        daily = at.TOOL_REGISTRY["stock_daily_basic"]
        flow = at.TOOL_REGISTRY["flow_trade"]
        daily_params = daily.schema["parameters"]
        flow_params = flow.schema["parameters"]
        self.assertEqual(daily_params["required"], ["symbol"])
        self.assertIn("至少提供一个", daily.description)
        self.assertIn("symbol", daily.description)
        self.assertNotIn("trade_date", flow_params.get("required") or [])
        self.assertIn("trade_date=YYYYMMDD 必填", flow.description)
        self.assertIn("top-list", flow_params["properties"]["trade_date"]["description"])
        self.assertIn("必填", flow_params["properties"]["trade_date"]["description"])

    def test_tushare_alias_keeps_p1_contract(self):
        from app.fin_data_param_contract import (
            PARAM_CONTRACT_ANY_OF_RULES,
            param_contract_error,
        )

        self.assertEqual(
            PARAM_CONTRACT_ANY_OF_RULES[DAILY_BASIC],
            ("ts_code", "trade_date", "start_date", "end_date"),
        )
        top_list = param_contract_error(
            "/api/v1/tushare/flow/top-list", {"ts_code": "600519.SH"}
        )
        self.assertIsNotNone(top_list)
        self.assertIn("trade_date", top_list["message"])
        daily = param_contract_error("/api/v1/tushare/stock/daily-basic", {})
        self.assertIsNotNone(daily)
        self.assertIn("至少提供", daily["message"])
        self.assertIn("trade_date", daily["message"])
