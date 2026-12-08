"""proxy.py 单元测试：_proxy_get 超时/降级/错误响应，辅助函数。"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DB_ENGINE", "sqlite")
os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_PROPOSAL_ENABLED", "0")

import httpx
from fastapi import HTTPException

from app.proxy import (
    _map_basic_items,
    _map_etf_items,
    _proxy_get,
    _reset_clients_for_tests,
    _upstream_http_detail,
    _upstream_http_payload,
)


def _detail_text(detail) -> str:
    if isinstance(detail, dict):
        return f"{detail.get('message', '')} {detail.get('detail', '')}"
    return str(detail)


class TestMapBasicItems(unittest.TestCase):
    """_map_basic_items 数据映射。"""

    def test_valid_items(self):
        data = {
            "items": [
                {
                    "ts_code": "600519.SH",
                    "symbol": "600519",
                    "name": "贵州茅台",
                    "market": "主板",
                },
            ]
        }
        result = _map_basic_items(data)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["symbol"], "600519")
        self.assertEqual(result[0]["name"], "贵州茅台")
        self.assertEqual(result[0]["type"], "stock")

    def test_empty_items(self):
        self.assertEqual(_map_basic_items({"items": []}), [])
        self.assertEqual(_map_basic_items({}), [])
        self.assertEqual(_map_basic_items(None), [])

    def test_skips_invalid_rows(self):
        data = {"items": [None, "string", {"ts_code": "", "symbol": ""}]}
        result = _map_basic_items(data)
        self.assertEqual(result, [])

    def test_fallback_symbol_from_ts_code(self):
        data = {"items": [{"ts_code": "300750.SZ", "name": "宁德时代"}]}
        result = _map_basic_items(data)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["symbol"], "300750")


class TestMapEtfItems(unittest.TestCase):
    """_map_etf_items 数据映射。"""

    def test_valid_etf(self):
        data = {
            "items": [
                {
                    "ts_code": "510300.SH",
                    "symbol": "510300",
                    "csname": "沪深300ETF",
                    "exchange": "SSE",
                },
            ]
        }
        result = _map_etf_items(data)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["symbol"], "510300")
        self.assertEqual(result[0]["name"], "沪深300ETF")
        self.assertEqual(result[0]["type"], "etf")
        self.assertEqual(result[0]["market"], "SSE")

    def test_exchange_fallback_from_ts_code(self):
        data = {
            "items": [{"ts_code": "159915.SZ", "symbol": "159915", "name": "创业板ETF"}]
        }
        result = _map_etf_items(data)
        self.assertEqual(result[0]["market"], "SZ")


class TestProxyGet(unittest.TestCase):
    """_proxy_get 网络交互测试。"""

    def setUp(self):
        _reset_clients_for_tests()

    def _make_resp(self, status_code, json_data=None, text="", json_error=False):
        resp = MagicMock()
        resp.status_code = status_code
        resp.text = text
        if json_error:
            resp.json.side_effect = ValueError("bad json")
        else:
            resp.json.return_value = json_data
        return resp

    def test_success(self):
        mock_resp = self._make_resp(200, {"data": "ok"})

        async def run():
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.return_value = mock_resp
                mock_client.return_value = client_inst
                result = await _proxy_get("/api/v1/test", {"a": "1"})
                self.assertEqual(result, {"data": "ok"})

        asyncio.run(run())

    def test_upstream_http_detail_separates_4xx_and_5xx(self):
        reject_400 = _upstream_http_detail(400, "query_is_empty")
        reject_422 = _upstream_http_detail(422, "missing required param")
        fault_503 = _upstream_http_detail(503, "unavailable")
        self.assertIn("业务规则", reject_400)
        self.assertIn("query_is_empty", reject_400)
        self.assertNotIn("参数/路径不合法，请修正后重试，勿原样重复", reject_400)
        self.assertIn("业务规则", reject_422)
        self.assertIn("missing required param", reject_422)
        self.assertIn("上游不可用、可重试", fault_503)
        self.assertIn("HTTP 503", fault_503)
        self.assertNotIn("勿原样重复", fault_503)

    def test_upstream_404_passthrough_original_status(self):
        mock_resp = self._make_resp(404, {"detail": "not found"}, text="not found")

        async def run():
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.return_value = mock_resp
                mock_client.return_value = client_inst
                with self.assertRaises(HTTPException) as ctx:
                    await _proxy_get("/api/v1/test", {})
                self.assertEqual(ctx.exception.status_code, 404)
                blob = ctx.exception.detail
                self.assertIsInstance(blob, dict)
                self.assertEqual(blob["error_code"], "data_not_found")
                self.assertEqual(blob["upstream_status"], 404)
                self.assertFalse(blob["retryable"])
                self.assertIn("数据不存在", _detail_text(blob))
                self.assertIn("not found", _detail_text(blob))
                self.assertNotIn(
                    "参数/路径不合法，请修正后重试，勿原样重复", _detail_text(blob)
                )

        asyncio.run(run())

    def test_upstream_400_and_422_passthrough_original_status(self):
        cases = (
            (400, "query_is_empty"),
            (422, "field required"),
        )

        async def run(status, body):
            mock_resp = self._make_resp(status, {"detail": body}, text=body)
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.return_value = mock_resp
                mock_client.return_value = client_inst
                with self.assertRaises(HTTPException) as ctx:
                    await _proxy_get("/api/v1/test", {})
                self.assertEqual(ctx.exception.status_code, status)
                blob = ctx.exception.detail
                self.assertIsInstance(blob, dict)
                self.assertEqual(blob["error_code"], "invalid_param")
                self.assertEqual(blob["upstream_status"], status)
                self.assertFalse(blob["retryable"])
                self.assertIn("业务规则", _detail_text(blob))
                self.assertIn(body, _detail_text(blob))
                self.assertNotIn(
                    "参数/路径不合法，请修正后重试，勿原样重复", _detail_text(blob)
                )
                self.assertNotIn("上游不可用、可重试", _detail_text(blob))

        for status, body in cases:
            with self.subTest(status=status):
                asyncio.run(run(status, body))

    def test_upstream_401_still_wrapped_as_502(self):
        mock_resp = self._make_resp(
            401, {"detail": "unauthorized"}, text="unauthorized"
        )

        async def run():
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.return_value = mock_resp
                mock_client.return_value = client_inst
                with self.assertRaises(HTTPException) as ctx:
                    await _proxy_get("/api/v1/test", {})
                self.assertEqual(ctx.exception.status_code, 502)
                blob = ctx.exception.detail
                self.assertEqual(blob["upstream_status"], 401)
                self.assertFalse(blob["retryable"])
                self.assertIn("业务规则", _detail_text(blob))
                self.assertNotIn(
                    "参数/路径不合法，请修正后重试，勿原样重复", _detail_text(blob)
                )

        asyncio.run(run())

    def test_upstream_5xx_raises_502(self):
        mock_resp = self._make_resp(
            500, {"detail": "server error"}, text="server error"
        )

        async def run():
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.return_value = mock_resp
                mock_client.return_value = client_inst
                with self.assertRaises(HTTPException) as ctx:
                    await _proxy_get("/api/v1/test", {})
                self.assertEqual(ctx.exception.status_code, 502)
                blob = ctx.exception.detail
                self.assertIsInstance(blob, dict)
                self.assertEqual(blob["upstream_status"], 500)
                self.assertTrue(blob["retryable"])
                self.assertIn("上游不可用、可重试", _detail_text(blob))
                self.assertIn("HTTP 500", _detail_text(blob))
                self.assertNotIn(
                    "参数/路径不合法，请修正后重试，勿原样重复", _detail_text(blob)
                )

        asyncio.run(run())

    def test_network_timeout_raises_504(self):
        async def run():
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.side_effect = httpx.ReadTimeout("timeout")
                mock_client.return_value = client_inst
                with self.assertRaises(HTTPException) as ctx:
                    await _proxy_get("/api/v1/test", {}, timeout=1.0)
                self.assertEqual(ctx.exception.status_code, 504)
                blob = ctx.exception.detail
                self.assertIsInstance(blob, dict)
                self.assertEqual(blob["error_code"], "upstream_timeout")
                self.assertTrue(blob["retryable"])
                self.assertIn("超时", _detail_text(blob))
                self.assertIn("可重试", _detail_text(blob))

        asyncio.run(run())

    def test_connection_error_raises_502(self):
        async def run():
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.side_effect = httpx.ConnectError("refused")
                mock_client.return_value = client_inst
                with self.assertRaises(HTTPException) as ctx:
                    await _proxy_get("/api/v1/test", {})
                self.assertEqual(ctx.exception.status_code, 502)

        asyncio.run(run())

    def test_invalid_json_response_with_4xx(self):
        mock_resp = self._make_resp(400, text="bad response body", json_error=True)

        async def run():
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.return_value = mock_resp
                mock_client.return_value = client_inst
                with self.assertRaises(HTTPException) as ctx:
                    await _proxy_get("/api/v1/test", {})
                self.assertEqual(ctx.exception.status_code, 400)
                blob = ctx.exception.detail
                self.assertIsInstance(blob, dict)
                self.assertFalse(blob["retryable"])
                self.assertIn("bad response body", _detail_text(blob))

        asyncio.run(run())

    def test_nested_detail_mapping_is_unpacked_and_4xx_not_retryable(self):
        payload = _upstream_http_payload(
            400,
            {"detail": {"error": "invalid_parameters", "message": "缺参"}},
        )
        self.assertEqual(payload["error_code"], "invalid_parameters")
        self.assertEqual(payload["upstream_status"], 400)
        self.assertFalse(payload["retryable"])
        self.assertEqual(payload["detail"], "缺参")
        self.assertIn("业务规则", payload["message"])
        self.assertIn("缺参", payload["message"])
        self.assertNotIn(
            "参数/路径不合法，请修正后重试，勿原样重复", payload["message"]
        )

        mock_resp = self._make_resp(
            400,
            {
                "error": "event_factor_market_unsupported",
                "code": "event_factor_market_unsupported",
                "message": "flow_chip_conc 要求 ts_code，无法做全市场查询",
            },
            text="event_factor_market_unsupported",
        )

        async def run():
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.return_value = mock_resp
                mock_client.return_value = client_inst
                with self.assertRaises(HTTPException) as ctx:
                    await _proxy_get("/api/v1/composite/a-share-overview", {})
                blob = ctx.exception.detail
                self.assertEqual(ctx.exception.status_code, 400)
                self.assertEqual(blob["error_code"], "event_factor_market_unsupported")
                self.assertEqual(blob["upstream_status"], 400)
                self.assertFalse(blob["retryable"])
                self.assertIn("无法做全市场查询", blob["detail"])
                self.assertNotIn("稍后重试", blob["detail"])

        asyncio.run(run())

    def test_queue_full_and_timeout_keep_502_and_map_user_text(self):
        queue_full = _upstream_http_payload(
            503,
            {
                "error": "realtime_conditions_busy",
                "error_code": "queue_full",
                "retryable": True,
                "message": "条件选股在途请求已满，请稍后重试",
            },
        )
        self.assertEqual(queue_full["error_code"], "queue_full")
        self.assertEqual(queue_full["upstream_status"], 503)
        self.assertTrue(queue_full["retryable"])
        self.assertEqual(queue_full["message"], "上游服务繁忙，请稍后重试。")
        self.assertNotIn("HTTP 503", queue_full["message"])
        self.assertNotIn("在途", queue_full["message"])

        timeout = _upstream_http_payload(
            504,
            {
                "error": "realtime_upstream_timeout",
                "error_code": "upstream_timeout",
                "retryable": True,
                "message": "条件选股请求总时限已到",
            },
        )
        self.assertEqual(timeout["error_code"], "upstream_timeout")
        self.assertEqual(timeout["upstream_status"], 504)
        self.assertTrue(timeout["retryable"])
        self.assertEqual(timeout["message"], "上游请求超时，请稍后重试。")
        self.assertNotIn("HTTP 504", timeout["message"])

        generic_503 = _upstream_http_detail(503, "unavailable")
        self.assertIn("上游不可用、可重试", generic_503)
        self.assertIn("HTTP 503", generic_503)
        self.assertNotEqual(generic_503, "上游服务暂时故障，请稍后重试。")

        async def run(status, body):
            mock_resp = self._make_resp(status, body, text=str(body.get("message")))
            with patch("app.proxy._client") as mock_client:
                client_inst = AsyncMock()
                client_inst.get.return_value = mock_resp
                mock_client.return_value = client_inst
                with self.assertRaises(HTTPException) as ctx:
                    await _proxy_get("/api/v1/realtime/conditions", {})
                self.assertEqual(ctx.exception.status_code, 502)
                blob = ctx.exception.detail
                self.assertEqual(blob["error_code"], body["error_code"])
                self.assertEqual(blob["upstream_status"], status)
                self.assertTrue(blob["retryable"])

        asyncio.run(
            run(
                503,
                {
                    "error": "realtime_conditions_busy",
                    "error_code": "queue_full",
                    "retryable": True,
                    "message": "条件选股在途请求已满，请稍后重试",
                },
            )
        )
        asyncio.run(
            run(
                504,
                {
                    "error": "realtime_upstream_timeout",
                    "error_code": "upstream_timeout",
                    "retryable": True,
                    "message": "条件选股请求总时限已到",
                },
            )
        )


if __name__ == "__main__":
    unittest.main()
