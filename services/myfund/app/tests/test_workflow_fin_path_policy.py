"""工作流 data_api 节点对 fin-data 的请求策略：放行数据面，堵住穿越与写操作。"""

import os
import unittest
from unittest.mock import patch

from app.workflow_runner import (
    _FIN_PATH_TRAVERSAL_ERROR,
    _safe_fin_path,
    fin_path_has_traversal,
    fin_request_policy_error,
    parse_workflow,
)

# 与前端目录 apps/myfund-web/src/data/dataInterfaces.js 同形的一批真实只读端点。
_CATALOG_GET_SAMPLES = (
    "/api/v1/aspd/announcements",
    "/api/v1/aspd/eps-forecast",
    "/api/v1/composite/a-share-overview",
    "/api/v1/composite/gold-factors",
    "/api/v1/findata/stock/daily",
    "/api/v1/findata/fund/basic",
    "/api/v1/findata/rate/us-tbr",
    "/api/v1/realtime/quotes",
    "/api/v1/kline/stock/600519.SH",
    "/api/v1/decision/run",
    "/api/v1/us-backtest/run",
    "/api/v1/industry-leaders/by-stock/600519",
    "/api/v1/sentiment/report/download/2026-09-16.pdf",
)


class FinRequestPolicyTests(unittest.TestCase):
    def test_catalog_get_endpoints_pass(self):
        for path in _CATALOG_GET_SAMPLES:
            with self.subTest(path=path):
                self.assertIsNone(fin_request_policy_error(path, "GET"))
                self.assertEqual(_safe_fin_path({"endpoint": path}), path)

    def test_tushare_alias_still_passes_prefix_policy(self):
        alias = "/api/v1/tushare/stock/quote/daily"
        self.assertIsNone(fin_request_policy_error(alias, "GET"))
        self.assertEqual(_safe_fin_path({"endpoint": alias}), alias)

    def test_query_type_post_allowlist(self):
        for path in (
            "/api/v1/screen/execute",
            "/api/v1/macro/query",
            "/api/v1/composite/onepage/interpret",
            "/api/v1/composite/fund-market-ai-pick",
            "/api/v1/qieman/tools/fund_detail",
        ):
            with self.subTest(path=path):
                self.assertIsNone(fin_request_policy_error(path, "POST"))
        for path in (
            "/api/v1/sentiment/refresh",
            "/api/v1/paper-trade/runs/execute",
            "/api/v1/paper-trade/positions/import",
            "/api/v1/findata/raw/p_delete",
            "/api/v1/redk-short-wave/actions/force-close",
            "/api/v1/quote",
        ):
            with self.subTest(path=path):
                self.assertIsNotNone(fin_request_policy_error(path, "POST"))
                self.assertEqual(
                    _safe_fin_path({"endpoint": path, "method": "POST"}), ""
                )

    def test_env_can_extend_post_allowlist(self):
        with patch.dict(
            os.environ, {"MYFUND_WORKFLOW_FIN_POST_ALLOW": "/api/v1/quote, /api/v1/x/y"}
        ):
            self.assertIsNone(fin_request_policy_error("/api/v1/quote", "POST"))
            self.assertIsNone(fin_request_policy_error("/api/v1/x/y", "POST"))
        self.assertIsNotNone(fin_request_policy_error("/api/v1/quote", "POST"))

    def test_traversal_and_normalization_bypass_rejected(self):
        for path in (
            "/api/../api/v1/admin/stats/reset",
            "/api/v1/../cron/tasks/5/run",
            "/api/v1/./composite/a-share-overview",
            "/api/v1//composite/a-share-overview",
            "/api/v1/composite/a-share-overview/",
            "/api/v1/composite/a-share-overview?x=1",
            "/api/v1/composite/a-share-overview#frag",
            "/api/v1/composite/a share",
            "/api/v1/composite/%2e%2e/admin",
            "/api/v1/kline/stock/{code}",
            "/api/data-board/overview",
            "/data-board/overview",
            "/flash/latest",
            "/onepage",
            "https://evil.example/api/v1/x",
            "",
        ):
            with self.subTest(path=path):
                self.assertIsNotNone(fin_request_policy_error(path, "GET"))
                self.assertEqual(_safe_fin_path({"endpoint": path}), "")

    def test_ops_families_rejected_even_for_get(self):
        for path in (
            "/api/v1/cron/tasks",
            "/api/v1/cron/tasks/5/run",
            "/api/v1/admin/stats",
            "/api/v1/jobs/1",
            "/api/v1/mirror/status",
            "/api/v1/quality/report",
        ):
            with self.subTest(path=path):
                self.assertIsNotNone(fin_request_policy_error(path, "GET"))

    def test_legacy_endpoint_fallback_still_policed(self):
        spec = {
            "endpoint": "/flash/latest",
            "legacyEndpoint": "/api/v1/realtime/quotes",
        }
        self.assertEqual(_safe_fin_path(spec), "/api/v1/realtime/quotes")
        spec = {"endpoint": "", "legacyEndpoint": "/api/../api/v1/cron/tasks/5/run"}
        self.assertEqual(_safe_fin_path(spec), "")

    def test_parse_workflow_rejects_traversal_at_save_time(self):
        self.assertTrue(fin_path_has_traversal("/api/../x"))
        self.assertTrue(fin_path_has_traversal("/api/v1//x"))
        self.assertFalse(fin_path_has_traversal("/api/v1/kline/stock/{code}"))
        self.assertFalse(fin_path_has_traversal("/api/v1/findata/stock/daily"))

        def definition(endpoint):
            return {
                "params": {
                    "workflow": {
                        "version": 1,
                        "mode": "workflow",
                        "nodes": [
                            {
                                "id": "api",
                                "type": "data_api",
                                "data": {
                                    "apiKey": "k",
                                    "endpoint": endpoint,
                                    "params": {},
                                },
                            },
                            {"id": "p", "type": "prompt", "data": {"text": "写报告"}},
                            {
                                "id": "o",
                                "type": "output",
                                "data": {"format": "markdown"},
                            },
                        ],
                        "edges": [
                            {"id": "e1", "source": "api", "target": "p"},
                            {"id": "e2", "source": "p", "target": "o"},
                        ],
                    }
                }
            }

        # 目录端点与模板端点保存不受影响（模板在运行期降级，行为与之前一致）。
        for endpoint in ("/api/v1/findata/stock/daily", "/api/v1/kline/stock/{code}"):
            with self.subTest(endpoint=endpoint):
                _prompt, _contract, _factors, apis, _notifies = parse_workflow(
                    definition(endpoint)
                )
                self.assertEqual(apis[0]["endpoint"], endpoint)
        with self.assertRaises(ValueError) as ctx:
            parse_workflow(definition("/api/../api/v1/cron/tasks/5/run"))
        self.assertEqual(str(ctx.exception), _FIN_PATH_TRAVERSAL_ERROR)


if __name__ == "__main__":
    unittest.main()
