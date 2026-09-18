"""data_api 路径模板绑定（ADR-0002）：{code} 等模板段由节点 params 绑定，缺失可推断。"""

import json
import unittest
from unittest.mock import patch

import httpx

from app.workflow import fin_policy
from app.workflow_runner import (
    _DATA_API_ALL_FAILED,
    _collect_data_api_materials,
    _safe_fin_path,
    fin_request_policy_error,
)


class PathTemplateBindingTests(unittest.TestCase):
    def test_concrete_paths_bind_to_themselves(self):
        bound = fin_policy.bind_fin_path_template(
            "/api/v1/tushare/stock/daily", {"x": 1}
        )
        self.assertTrue(bound.ok)
        self.assertEqual(bound.path, "/api/v1/tushare/stock/daily")
        self.assertEqual(bound.bound, {})
        self.assertEqual(
            fin_policy.path_template_params("/api/v1/tushare/stock/daily"), ()
        )

    def test_template_segments_bind_from_params_in_order(self):
        bound = fin_policy.bind_fin_path_template(
            "/api/v1/sources/{source_id}/item/{item_id}",
            {"source_id": "tushare_finance", "item_id": 42, "limit": 5},
        )
        self.assertTrue(bound.ok)
        self.assertEqual(bound.path, "/api/v1/sources/tushare_finance/item/42")
        self.assertEqual(bound.bound, {"source_id": "tushare_finance", "item_id": "42"})
        self.assertEqual(
            fin_policy.path_template_params(
                "/api/v1/sources/{source_id}/item/{item_id}"
            ),
            ("source_id", "item_id"),
        )
        self.assertEqual(
            fin_policy.query_params_without_bound(
                {"source_id": "tushare_finance", "item_id": 42, "limit": 5}, bound.bound
            ),
            {"limit": 5},
        )

    def test_fastapi_convertor_syntax_is_a_template_too(self):
        self.assertEqual(
            fin_policy.path_template_params("/flash/{flash_id:int}"), ("flash_id",)
        )
        bound = fin_policy.bind_fin_path_template("/api/v1/x/{id:int}", {"id": 7})
        self.assertEqual(bound.path, "/api/v1/x/7")

    def test_missing_and_invalid_values_are_reported_separately(self):
        bound = fin_policy.bind_fin_path_template(
            "/api/v1/sources/{source_id}/item/{item_id}", {"source_id": "tushare"}
        )
        self.assertFalse(bound.ok)
        self.assertEqual(bound.missing, ("item_id",))
        self.assertEqual(bound.bound, {"source_id": "tushare"})
        for bad in (
            "../admin",
            "a/b",
            "",
            "   ",
            None,
            True,
            ["x"],
            {"k": 1},
            "a b",
            "x?y",
        ):
            with self.subTest(bad=bad):
                bound = fin_policy.bind_fin_path_template(
                    "/api/v1/kline/stock/{code}", {"code": bad}
                )
                self.assertFalse(bound.ok)
                if bad in ("", "   ", None):
                    self.assertEqual(bound.missing, ("code",))
                else:
                    self.assertEqual(bound.invalid, ("code",))

    def test_partial_segment_templates_are_not_bindable(self):
        for path in (
            "/api/v1/x/{a}b",
            "/api/v1/x/{A}",
            "/api/v1/x/{a-b}",
            "/api/v1/x/{}",
        ):
            with self.subTest(path=path):
                self.assertEqual(fin_policy.path_template_params(path), ())
                self.assertEqual(
                    fin_policy.fin_request_runnable_violation(path), "template"
                )
                self.assertEqual(fin_request_policy_error(path), "模板参数未替换")

    def test_runnable_face_treats_bindable_templates_by_probe(self):
        cases = {
            ("GET", "/api/v1/kline/stock/{code}"): None,
            ("GET", "/api/v1/sources/{source_id}/latest"): None,
            ("GET", "/api/v1/decision/score/{stock_code}"): None,
            ("POST", "/api/v1/qieman/tools/{tool_name}"): None,
            ("POST", "/api/v1/paper-trade/positions/{position_id}/close"): "post",
            ("GET", "/flash/{flash_id:int}"): "prefix",
            ("GET", "/api/v1/cron/tasks/{task_id}"): "deny",
            ("GET", "/api/v1/tushare/stock/daily"): None,
            ("GET", "/onepage"): "prefix",
        }
        for (method, path), expected in cases.items():
            with self.subTest(method=method, path=path):
                self.assertEqual(
                    fin_policy.fin_request_runnable_violation(path, method), expected
                )

    def test_violation_codes_and_messages_stay_aligned(self):
        self.assertEqual(set(fin_policy.VIOLATION_MESSAGES), fin_policy.VIOLATION_CODES)
        for code, message in fin_policy.VIOLATION_MESSAGES.items():
            self.assertTrue(message, code)

    def test_safe_fin_path_binds_endpoint_then_legacy(self):
        spec = {"endpoint": "/api/v1/kline/stock/{code}", "params": {"code": "600519"}}
        self.assertEqual(_safe_fin_path(spec), "/api/v1/kline/stock/600519")
        spec = {"endpoint": "/api/v1/kline/stock/{code}", "params": {}}
        self.assertEqual(_safe_fin_path(spec), "")
        spec = {
            "endpoint": "/flash/{flash_id:int}",
            "legacyEndpoint": "/api/v1/sources/{source_id}/latest",
            "params": {"flash_id": 1, "source_id": "ths_flash"},
        }
        self.assertEqual(_safe_fin_path(spec), "/api/v1/sources/ths_flash/latest")
        # 绑定值本身也要过策略：拒绝段不能借模板段混入。
        spec = {
            "endpoint": "/api/v1/sources/{source_id}/latest",
            "params": {"source_id": "admin"},
        }
        self.assertEqual(_safe_fin_path(spec), "")


class CollectWithPathTemplateTests(unittest.TestCase):
    def collect(self, spec, objective="分析 600519 贵州茅台", respond=None):
        requests = []

        def default_respond(request):
            requests.append(request)
            return httpx.Response(200, json={"ok": True, "path": request.url.path})

        handler = respond or default_respond
        client_type = httpx.AsyncClient

        def client(**kwargs):
            return client_type(transport=httpx.MockTransport(handler), **kwargs)

        with patch("app.workflow.fin_client.httpx.AsyncClient", side_effect=client):
            material = _collect_data_api_materials(
                [spec],
                objective,
                cancel_event=None,
                deadline=float("inf"),
                tool_timeout_sec=1,
            )
        return material, requests

    def test_bound_param_moves_from_query_into_path(self):
        material, requests = self.collect(
            {
                "label": "红K线",
                "endpoint": "/api/v1/kline/stock/{code}",
                "params": {"code": "600519", "limit": 30},
            }
        )
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].url.path, "/api/v1/kline/stock/600519")
        self.assertEqual(dict(requests[0].url.params), {"limit": "30"})
        self.assertIn("数据接口 红K线（/api/v1/kline/stock/600519）", material)
        self.assertNotIn("参数由运行时推断", material)
        self.assertNotIn(_DATA_API_ALL_FAILED, material)

    def test_missing_security_slot_is_inferred_from_objective(self):
        material, requests = self.collect(
            {
                "label": "评分",
                "endpoint": "/api/v1/decision/score/{stock_code}",
                "params": {},
            }
        )
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].url.path, "/api/v1/decision/score/600519")
        self.assertIn("参数由运行时推断：stock_code=600519", material)
        self.assertNotIn(_DATA_API_ALL_FAILED, material)

    def test_ts_code_slot_gets_exchange_suffix(self):
        material, requests = self.collect(
            {"label": "x", "endpoint": "/api/v1/x/{ts_code}/daily", "params": {}}
        )
        self.assertEqual(requests[0].url.path, "/api/v1/x/600519.SH/daily")
        self.assertIn("ts_code=600519.SH", material)

    def test_uninferable_slot_hands_off_without_http(self):
        material, requests = self.collect(
            {
                "label": "最新N条",
                "endpoint": "/api/v1/sources/{source_id}/latest",
                "params": {"limit": 20},
            }
        )
        self.assertEqual(requests, [])
        self.assertTrue(material.startswith(_DATA_API_ALL_FAILED))
        self.assertIn(
            "接口 最新N条（GET /api/v1/sources/{source_id}/latest）缺少必填参数：source_id；",
            material,
        )
        self.assertIn("fin_data_query", material)

    def test_security_slot_without_code_in_objective_hands_off(self):
        material, requests = self.collect(
            {
                "label": "评分",
                "endpoint": "/api/v1/decision/score/{stock_code}",
                "params": {},
            },
            objective="分析大盘",
        )
        self.assertEqual(requests, [])
        self.assertIn("缺少必填参数：stock_code", material)

    def test_invalid_slot_value_is_rejected_locally(self):
        for value in ("../admin", "a/b", "x y"):
            with self.subTest(value=value):
                material, requests = self.collect(
                    {
                        "label": "红K线",
                        "endpoint": "/api/v1/kline/stock/{code}",
                        "params": {"code": value},
                    }
                )
                self.assertEqual(requests, [])
                self.assertEqual(
                    material,
                    f"{_DATA_API_ALL_FAILED}\n数据接口 红K线 取数失败：路径参数值非法：code",
                )

    def test_bound_value_still_faces_the_policy(self):
        material, requests = self.collect(
            {
                "label": "源",
                "endpoint": "/api/v1/sources/{source_id}/latest",
                "params": {"source_id": "admin"},
            }
        )
        self.assertEqual(requests, [])
        self.assertEqual(
            material,
            f"{_DATA_API_ALL_FAILED}\n数据接口 源 取数失败：未指定或非法接口路径",
        )

    def test_post_template_keeps_body_without_bound_name(self):
        seen = []

        def respond(request):
            seen.append(request)
            return httpx.Response(200, json={"result": 1})

        material, _ = self.collect(
            {
                "label": "工具",
                "endpoint": "/api/v1/qieman/tools/{tool_name}",
                "method": "POST",
                "params": {"tool_name": "fund_detail", "fund_code": "000001"},
            },
            respond=respond,
        )
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].method, "POST")
        self.assertEqual(seen[0].url.path, "/api/v1/qieman/tools/fund_detail")
        self.assertEqual(json.loads(seen[0].content), {"fund_code": "000001"})
        self.assertIn('"result":1', material)

    def test_query_missing_after_path_binding_still_retries(self):
        seen = []

        def respond(request):
            seen.append(request)
            if "date" not in request.url.params:
                return httpx.Response(
                    422,
                    json={"detail": [{"loc": ["query", "date"], "type": "missing"}]},
                )
            return httpx.Response(200, json={"score": 88})

        material, _ = self.collect(
            {
                "label": "评分",
                "endpoint": "/api/v1/decision/score/{stock_code}",
                "params": {},
            },
            respond=respond,
        )
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1].url.path, "/api/v1/decision/score/600519")
        self.assertIn("date", seen[1].url.params)
        self.assertNotIn("stock_code", seen[1].url.params)
        self.assertIn("参数由运行时推断：date=", material)
        self.assertIn("stock_code=600519", material)
        self.assertIn('"score":88', material)


if __name__ == "__main__":
    unittest.main()
