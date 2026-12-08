"""Missing-parameter recovery stays local to workflow data API materials."""

import asyncio
import copy
import json
import threading
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx

from app.workflow_runner import (
    _DATA_API_ALL_FAILED,
    _collect_data_api_materials,
    _data_api_missing_params,
)


def validation_error(*names, status=422, location="query", error_type="missing"):
    response = httpx.Response(
        status,
        request=httpx.Request("GET", "http://fin-data/api/v1/quote"),
        json={
            "detail": [
                {"loc": [location, name], "type": error_type, "msg": "Field required"}
                for name in names
            ]
        },
    )
    return httpx.HTTPStatusError(
        "RAW ERROR MUST NOT LEAK", request=response.request, response=response
    )


class DataApiParameterTests(unittest.TestCase):
    def test_bare_prompt_retries_stock_info_with_usable_normalized_data(self):
        client_type = httpx.AsyncClient
        for code, ts_code, name in (
            ("600519", "600519.SH", "贵州茅台"),
            ("000001", "000001.SZ", "平安银行"),
        ):
            for params in ({}, {"ts_code": ""}, {"ts_code": None}):
                requests = []

                def respond(request, requests=requests, name=name, ts_code=ts_code):
                    requests.append(request)
                    supplied = request.url.params.get("ts_code")
                    if not supplied:
                        return validation_error("ts_code").response
                    # Reproduce the upstream's HTTP 200 + empty item for bare codes.
                    item = (
                        {"name": name, "industry": "行业"}
                        if supplied == ts_code
                        else {}
                    )
                    return httpx.Response(200, json={"ts_code": supplied, "item": item})

                def client(**kwargs):
                    return client_type(transport=httpx.MockTransport(respond), **kwargs)

                def open_read(path, query=None, client=None, name=name):
                    supplied = str((query or {}).get("ts_code") or "").strip()
                    if not supplied:
                        return None
                    return {
                        "dataset_id": "stock_basic",
                        "rows": [{"ts_code": supplied, "name": name, "industry": "行业"}],
                        "source": "open:stock_basic",
                    }

                with (
                    self.subTest(code=code, params=params),
                    patch("app.workflow.fin_client.try_read", side_effect=open_read),
                    patch(
                        "app.workflow.fin_client.httpx.AsyncClient", side_effect=client
                    ),
                ):
                    material = _collect_data_api_materials(
                        [
                            {
                                "label": "股票基础信息",
                                "endpoint": "/api/v1/sources/tushare_finance/stock-info",
                                "params": params,
                            }
                        ],
                        f"分析 {code} {name}",
                        cancel_event=None,
                        deadline=float("inf"),
                        tool_timeout_sec=1,
                    )
                self.assertEqual(len(requests), 1)
                self.assertFalse(requests[0].url.params.get("ts_code"))
                self.assertIn(f"参数由运行时推断：ts_code={ts_code}", material)
                self.assertIn(f'"name":"{name}"', material)
                self.assertNotIn('"item":{}', material)

    def test_bare_prompt_preserves_aliases_and_explicit_ts_code_on_retry(self):
        for explicit in ("000001.SZ", "000001"):
            params = {"ts_code": explicit}
            fetch = AsyncMock(
                side_effect=[
                    validation_error("ts_code", "symbol", "code", "stock_code"),
                    {"ok": True},
                ]
            )
            with (
                self.subTest(explicit=explicit),
                patch("app.workflow.fin_client.get_json", fetch),
            ):
                material = self.collect(params, objective="分析 600519 贵州茅台")
            self.assertEqual(fetch.await_count, 2)
            self.assertEqual(
                fetch.call_args.args[1],
                {
                    "ts_code": explicit,
                    "symbol": "600519",
                    "code": "600519",
                    "stock_code": "600519",
                },
            )
            self.assertEqual(params, {"ts_code": explicit})
            self.assertNotIn("ts_code=", material)

    def test_http_validation_response_to_success_for_get_and_post(self):
        client_type = httpx.AsyncClient
        for method in ("GET", "POST"):
            requests = []

            def respond(request, requests=requests):
                requests.append(request)
                if "ts_code" not in request.url.params:
                    return httpx.Response(
                        422,
                        json={
                            "detail": [{"loc": ["query", "ts_code"], "type": "missing"}]
                        },
                    )
                return httpx.Response(200, json={"last": 1688})

            def client(**kwargs):
                return client_type(transport=httpx.MockTransport(respond), **kwargs)

            with (
                self.subTest(method=method),
                patch("app.workflow.fin_client.httpx.AsyncClient", side_effect=client),
            ):
                material = self.collect({"limit": 10}, method=method)
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[1].url.params["ts_code"], "600519.SH")
            if method == "POST":
                self.assertEqual(json.loads(requests[0].content), {"limit": 10})
                self.assertEqual(requests[0].content, requests[1].content)
            self.assertIn('"last":1688', material)
            self.assertIn("参数由运行时推断：ts_code=600519.SH", material)

    def collect(self, params=None, objective="分析 600519.sh 当日行情", **kwargs):
        method = kwargs.pop("method", "GET")
        spec = {
            "label": "行情",
            # POST 只放行查询型白名单端点；GET 为任意 /api/v1/ 数据面路径。
            "endpoint": "/api/v1/macro/query" if method == "POST" else "/api/v1/quote",
            "params": params or {},
            "method": method,
        }
        return _collect_data_api_materials(
            [spec],
            objective,
            cancel_event=kwargs.pop("cancel_event", None),
            deadline=kwargs.pop("deadline", float("inf")),
            tool_timeout_sec=1,
        )

    def test_missing_validation_parser(self):
        for status in (400, 422):
            for error_type in ("missing", "value_error.missing"):
                with self.subTest(status=status, error_type=error_type):
                    self.assertEqual(
                        _data_api_missing_params(
                            validation_error(
                                "ts_code",
                                "trade_date",
                                "ts_code",
                                status=status,
                                error_type=error_type,
                            )
                        ),
                        {"ts_code": "query", "trade_date": "query"},
                    )
        self.assertEqual(
            _data_api_missing_params(validation_error("code", location="path")),
            {"code": "path"},
        )
        for error in (
            validation_error("code", status=500),
            validation_error("code", status=404),
            validation_error("code", location="body"),
            validation_error("code", error_type="string_too_short"),
            TimeoutError(),
        ):
            self.assertEqual(_data_api_missing_params(error), {})

    def test_malformed_detail_is_not_missing(self):
        for payload in (
            [],
            {"detail": "Field required"},
            {"detail": [None, {"loc": ["query"]}]},
        ):
            error = validation_error("code")
            error.response = httpx.Response(422, json=payload)
            self.assertEqual(_data_api_missing_params(error), {})
        error.response = httpx.Response(422, text="not json")
        self.assertEqual(_data_api_missing_params(error), {})

    def test_422_infers_target_retries_and_keeps_note_on_large_payload(self):
        fetch = AsyncMock(
            side_effect=[
                validation_error("ts_code"),
                {"last": 1688, "long": "x" * 3000},
            ]
        )
        with patch("app.workflow.fin_client.get_json", fetch):
            material = self.collect()
        self.assertEqual(fetch.await_count, 2)
        self.assertEqual(fetch.call_args.args[1], {"ts_code": "600519.SH"})
        self.assertIn("参数由运行时推断：ts_code=600519.SH", material)
        self.assertIn('"last":1688', material)
        self.assertLessEqual(len(material), 2000)
        self.assertNotIn(_DATA_API_ALL_FAILED, material)

    def test_aliases_and_shanghai_today_only_fill_missing(self):
        instant = datetime(2026, 9, 14, 16, 1, tzinfo=timezone.utc)
        names = (
            "ts_code",
            "symbol",
            "code",
            "stock_code",
            "date",
            "trade_date",
            "start_date",
            "end_date",
        )
        fetch = AsyncMock(side_effect=[validation_error(*names), {"ok": True}])
        with (
            patch("app.workflow.fin_client.get_json", fetch),
            patch("app.workflow.nodes.data_api.datetime") as clock,
        ):
            clock.now.side_effect = lambda tz: instant.astimezone(tz)
            material = self.collect()
        inferred = fetch.call_args.args[1]
        for name in names[:4]:
            self.assertEqual(inferred[name], "600519.SH")
        for name in names[4:]:
            self.assertEqual(inferred[name], "20260915")
        self.assertNotIn("缺少必填参数", material)

    def test_explicit_values_and_original_params_are_preserved(self):
        params = {
            "ts_code": "000001.SZ",
            "date": "20200101",
            "limit": 0,
            "flag": False,
            "symbol": " ",
            "code": None,
        }
        original = copy.deepcopy(params)
        fetch = AsyncMock(side_effect=[validation_error(*params), {"ok": True}])
        with patch("app.workflow.fin_client.get_json", fetch):
            material = self.collect(params)
        self.assertEqual(params, original)
        self.assertEqual(
            fetch.call_args.args[1],
            {**original, "symbol": "600519.SH", "code": "600519.SH"},
        )
        self.assertNotIn("ts_code=", material)
        self.assertNotIn("date=", material)

    def test_cannot_infer_hands_off_without_retry(self):
        for names, objective in (
            (["ts_code"], "分析市场"),
            (["ts_code"], "分析 贵州茅台（未提供股票代码）"),
            (["sector_id"], "分析 600519.SH"),
        ):
            fetch = AsyncMock(side_effect=validation_error(*names))
            with patch("app.workflow.fin_client.get_json", fetch):
                material = self.collect(objective=objective)
            self.assertEqual(fetch.await_count, 1)
            self.assertIn(
                f"接口 行情（GET /api/v1/quote）缺少必填参数：{names[0]}；本次未注入材料。",
                material,
            )
            self.assertIn(
                "若该数据对结论必要，请在分析阶段自行调用 fin_data_query 获取（参数按任务上下文决定）",
                material,
            )
            self.assertTrue(material.startswith(_DATA_API_ALL_FAILED))
            self.assertNotIn("RAW ERROR", material)
            self.assertNotIn("取数失败", material)

    def test_retry_failure_or_empty_payload_hands_off_once(self):
        for second in (
            validation_error("sector_id"),
            validation_error("ts_code", status=500),
            TimeoutError("secret"),
            None,
        ):
            fetch = AsyncMock(side_effect=[validation_error("ts_code"), second])
            with patch("app.workflow.fin_client.get_json", fetch):
                material = self.collect()
            self.assertEqual(fetch.await_count, 2)
            self.assertIn("fin_data_query", material)
            self.assertNotIn("RAW ERROR", material)
            self.assertNotIn("secret", material)
            self.assertNotIn("参数由运行时推断", material)

    def test_other_failures_keep_original_behavior(self):
        for error, reason in (
            (validation_error("code", status=500), "上游错误"),
            (TimeoutError("slow"), "超时"),
            (httpx.ReadTimeout("slow"), "超时"),
            (validation_error("code", error_type="int_parsing"), "上游错误"),
        ):
            fetch = AsyncMock(side_effect=error)
            with patch("app.workflow.fin_client.get_json", fetch):
                material = self.collect()
            self.assertEqual(fetch.await_count, 1)
            self.assertEqual(
                material, f"{_DATA_API_ALL_FAILED}\n数据接口 行情 取数失败：{reason}"
            )

    def test_post_missing_query_is_sent_in_url_and_body_preserved(self):
        fetch = AsyncMock(
            side_effect=[validation_error("ts_code", status=400), {"ok": True}]
        )
        with patch("app.workflow.fin_client.post_json", fetch):
            material = self.collect({"limit": 10}, method="POST")
        self.assertEqual(fetch.await_count, 2)
        self.assertEqual(fetch.call_args.args[1], {"limit": 10})
        self.assertEqual(
            fetch.call_args.kwargs["query"], {"limit": 10, "ts_code": "600519.SH"}
        )
        self.assertIn("参数由运行时推断", material)

    def test_missing_path_hands_off_without_guessing_path_position(self):
        fetch = AsyncMock(side_effect=validation_error("ts_code", location="path"))
        with patch("app.workflow.fin_client.get_json", fetch):
            material = self.collect()
        self.assertEqual(fetch.await_count, 1)
        self.assertIn("缺少必填参数：ts_code", material)
        self.assertIn("fin_data_query", material)

    def test_no_api_nodes_does_not_infer_or_fetch(self):
        with (
            patch("app.workflow.nodes.data_api.extract_ts_code") as extract,
            patch("app.workflow.nodes.data_api.datetime") as clock,
            patch("app.workflow.fin_client.get_json") as fetch,
        ):
            self.assertIsNone(
                _collect_data_api_materials(
                    [], cancel_event=None, deadline=0, tool_timeout_sec=1
                )
            )
        extract.assert_not_called()
        clock.now.assert_not_called()
        fetch.assert_not_called()

    def test_cancel_or_deadline_prevents_retry(self):
        cancel = threading.Event()

        async def fail(*args, **kwargs):
            cancel.set()
            raise validation_error("ts_code")

        with (
            patch(
                "app.workflow.fin_client.get_json", AsyncMock(side_effect=fail)
            ) as fetch,
            self.assertRaises(asyncio.CancelledError),
        ):
            self.collect(cancel_event=cancel)
        self.assertEqual(fetch.await_count, 1)
        # 首次请求之后墙钟越过 deadline：不再重试，交给分析阶段。
        fetch = AsyncMock(side_effect=validation_error("ts_code"))
        with (
            patch("app.workflow.fin_client.get_json", fetch),
            patch(
                "app.workflow.nodes.data_api.time.monotonic",
                side_effect=lambda: 2 if fetch.await_count else 0,
            ),
        ):
            material = self.collect(deadline=1)
        self.assertEqual(fetch.await_count, 1)
        self.assertIn("fin_data_query", material)

    def test_empty_watchlist_params_do_not_call_upstream(self):
        cases = (
            ("/api/v1/findata/raw/p_get", {}, "name"),
            ("/api/v1/findata/raw/p_get", {"name": "  "}, "name"),
            ("/api/v1/composite/watchlist-calendar", {}, "codes"),
            ("/api/v1/composite/watchlist-calendar", {"codes": ""}, "codes"),
        )
        for endpoint, params, missing_name in cases:
            fetch = AsyncMock(return_value={"ok": True})
            with (
                self.subTest(endpoint=endpoint, params=params),
                patch("app.workflow.fin_client.get_json", fetch),
            ):
                material = _collect_data_api_materials(
                    [
                        {
                            "label": "自选",
                            "endpoint": endpoint,
                            "params": params,
                        }
                    ],
                    "每天 08:30 看一下自选组合和观察池",
                    cancel_event=None,
                    deadline=float("inf"),
                    tool_timeout_sec=1,
                )
            fetch.assert_not_awaited()
            self.assertIn(f"缺少必填参数：{missing_name}", material)
            self.assertIn("本次未注入材料", material)
            self.assertTrue(material.startswith(_DATA_API_ALL_FAILED))

    def test_supplied_watchlist_params_still_call_upstream(self):
        fetch = AsyncMock(return_value={"items": []})
        with patch("app.workflow.fin_client.get_json", fetch):
            material = _collect_data_api_materials(
                [
                    {
                        "label": "自选",
                        "endpoint": "/api/v1/findata/raw/p_get",
                        "params": {"name": "我的组合"},
                    }
                ],
                "每天 08:30 看自选",
                cancel_event=None,
                deadline=float("inf"),
                tool_timeout_sec=1,
            )
        fetch.assert_awaited_once()
        self.assertEqual(fetch.await_args.args[1], {"name": "我的组合"})
        self.assertNotIn("缺少必填参数", material)
