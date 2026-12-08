# -*- coding: utf-8 -*-
"""工作流目录已核对读取：对得上走开放库，对不上留在 fin-data。"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("DB_ENGINE", "sqlite")
os.environ.setdefault("DB_PATH", "/tmp/invstbot-batch5.sqlite")

from app.open_financedb import OpenFinanceDbError
from app.workflow.fin_policy import fin_request_policy_violation
from app.workflow.nodes.data_api import _fetch
from app.workflow.open_reads import workflow_open_payload


class WorkflowOpenReadTests(unittest.TestCase):
    def test_daily_catalog_path_keeps_string_prices(self):
        def fake_daily(symbol, **kwargs):
            self.assertEqual(symbol, "600000.SH")
            self.assertEqual(kwargs["start"], "20260101")
            return [{"ts_code": "600000.SH", "close": "10.50", "open": "10.00"}]

        with patch("app.a_share_open.fetch_daily_rows", fake_daily):
            payload = workflow_open_payload(
                "/v1/datasets/daily/rows",
                {"code": "600000.SH", "start": "20260101"},
            )
        self.assertEqual(payload["items"][0]["close"], "10.50")
        self.assertIsInstance(payload["items"][0]["close"], str)

    def test_index_daily_stays_on_fin_data(self):
        self.assertIsNone(
            workflow_open_payload("/v1/datasets/daily/rows", {"code": "sh000001"})
        )

    def test_auction_and_composite_stay(self):
        self.assertIsNone(
            workflow_open_payload(
                "/api/v1/findata/stock/auction/open", {"ts_code": "600000.SH"}
            )
        )
        self.assertIsNone(
            workflow_open_payload("/api/v1/composite/gold-factors", {"factor": "x"})
        )

    def test_cb_basic_sse_and_limit_exchange_stay(self):
        self.assertIsNone(
            workflow_open_payload("/v1/datasets/cb_basic/rows", {"exchange": "SSE"})
        )
        self.assertIsNone(
            workflow_open_payload(
                "/v1/datasets/limit_list_d/rows", {"exchange": "SSE"}
            )
        )

    def test_margin_uses_open_rows_and_keeps_integer_strings(self):
        with patch(
            "app.open_same_name.fetch_point",
            return_value={"items": [{"rzye": "123"}]},
        ) as fetch:
            payload = workflow_open_payload(
                "/v1/datasets/margin/rows",
                {"start": "20260101", "end": "20260131"},
            )
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs["start"], "20260101")
        self.assertEqual(payload["items"][0]["rzye"], "123")
        self.assertIsInstance(payload["items"][0]["rzye"], str)

    def test_stock_basic_without_code_stays(self):
        self.assertIsNone(
            workflow_open_payload("/v1/datasets/stock_basic/rows", {"limit": 20})
        )

    def test_aligned_daily_does_not_fall_back_when_the_key_is_missing(self):
        def boom(*_args, **_kwargs):
            raise OpenFinanceDbError("missing", error_code="missing_api_key")

        with patch("app.a_share_open.fetch_daily_rows", boom):
            with self.assertRaises(OpenFinanceDbError) as caught:
                workflow_open_payload(
                    "/v1/datasets/daily/rows", {"code": "600000.SH"}
                )
        self.assertEqual(caught.exception.error_code, "missing_api_key")

    def test_fetch_uses_open_payload_before_fin_client(self):
        with patch(
            "app.workflow.nodes.data_api.workflow_open_payload",
            return_value={"items": [{"close": "10.50"}]},
        ), patch("app.workflow.fin_client.get_json") as fin_get:
            payload = _fetch(
                "GET",
                "/v1/datasets/daily/rows",
                {"code": "600000.SH"},
                {"code": "600000.SH"},
                0,
            )
        fin_get.assert_not_called()
        self.assertEqual(payload["items"][0]["close"], "10.50")

    def test_unaligned_fetch_uses_the_legacy_fin_path(self):
        async def fake_get(path, query, timeout=0):
            self.assertEqual(path, "/api/v1/findata/stock/quote/daily")
            self.assertEqual(query["code"], "sh000001")
            return {"items": []}

        with patch("app.workflow.fin_client.get_json", fake_get):
            payload = _fetch(
                "GET",
                "/v1/datasets/daily/rows",
                {"code": "sh000001"},
                {"code": "sh000001"},
                0,
            )
        self.assertEqual(payload, {"items": []})

    def test_policy_allows_checked_open_gets_only(self):
        self.assertIsNone(fin_request_policy_violation("/v1/datasets/daily/rows"))
        self.assertIsNone(fin_request_policy_violation("/v1/realtime/rt_k"))
        self.assertIsNone(fin_request_policy_violation("/v1/datasets/opt_daily/rows"))
        self.assertEqual(
            fin_request_policy_violation("/v1/datasets/not_a_real_dataset/rows"),
            "prefix",
        )
        self.assertEqual(
            fin_request_policy_violation("/v1/datasets/daily/rows", "POST"), "post"
        )


if __name__ == "__main__":
    unittest.main()
